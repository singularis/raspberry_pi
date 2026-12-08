#!/usr/bin/env python3
"""Pi Zero W + Arducam IMX519. libcamera plus the hardware JPEG encoder.

Picamera2 is not imported. It pulls NumPy, Pillow and FFmpeg into a process
that only needs to move frames. C++ would be smaller still, but the Pi's
libcamera-dev packages do not match the installed libcamera 0.3, so this
stays on the Python binding that is already there.
"""

import bisect
import gc
import json
import os
import queue
import re
import selectors
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

ENC_DEV = "/dev/video11"
ENC_RATE = 25_000_000  # hardware maximum, variable bitrate
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
CLIPS = os.path.join(HERE, "recordings")
LIVE = (1280, 960)
RAW = (2328, 1748)
BOUND = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
HDR = ("Cache-Control", "no-cache, no-store")

_lock = threading.Lock()
_on = False
_mode = None
_nview = 0
_idle = None
_rec_f = None
_rec_path = None
_rec_t0 = None
_rec_timer = None
_rec_err = None
_rec_stopping = False
_rec_kind = None  # "audio" or "av" while a clip is open
_wav_path = None
_rec_lock = threading.Lock()
_cam = None
_KEEP = 64 * 1024 * 1024  # leave room so a full card can still close the clip


def _wait_encoder(timeout=120):
    t0 = time.monotonic()
    while True:
        try:
            os.close(os.open(ENC_DEV, os.O_RDONLY))
        except OSError:
            if time.monotonic() - t0 > timeout:
                return False
            time.sleep(1)
            continue
        waited = int(time.monotonic() - t0)
        if waited:
            print("[cam] waited", waited, "s for", ENC_DEV, flush=True)
        return True


class JpegBuf:
    def __init__(self):
        self.frame = None
        self.ready = threading.Condition()

    def write(self, data):
        with self.ready:
            self.frame = data
            self.ready.notify_all()


def _disk_free():
    try:
        return shutil.disk_usage(CLIPS).free
    except OSError:
        return 0


def _shut(fh):
    """Close even when flush raises ENOSPC. A failed flush leaves the handle open."""
    if fh is None or fh.closed:
        return
    try:
        fh.flush()
    except OSError as exc:
        print("[rec] flush", exc, flush=True)
    if fh.closed:
        return
    raw = getattr(fh, "raw", None)
    if raw is not None and not raw.closed:
        try:
            raw.close()
        except OSError as exc:
            print("[rec] close", exc, flush=True)
    if not fh.closed:
        try:
            fh.close()
        except OSError as exc:
            print("[rec] close", exc, flush=True)


class RecFile:
    def __init__(self, path):
        self.j = open(path, "wb", buffering=64 * 1024)
        self.t = open(path[:-5] + ".ts", "wb", buffering=16 * 1024)
        self.t0 = time.monotonic()
        self.n = 0

    def write(self, data):
        self.j.write(data)
        self.t.write(struct.pack("<I", max(0, int((time.monotonic() - self.t0) * 1000))))
        self.n += 1
        if self.n >= 8:
            self.flush()
            self.n = 0
            if _disk_free() < _KEEP:
                raise OSError(28, "No space left on device")

    def flush(self):
        self.j.flush()
        self.t.flush()

    def close(self):
        _shut(self.j)
        _shut(self.t)


_buf = JpegBuf()


class HwEnc:
    """Hardware MJPEG on /dev/video11. Frames stay in dma-buf; only the JPEG is copied."""

    def __init__(self, on_jpeg):
        self.on_jpeg = on_jpeg
        self._running = False
        self.vd = None

    def start(self, w, h, stride, frame_size):
        import ctypes
        import fcntl
        import mmap
        import queue
        import select
        from v4l2 import (
            VIDEO_MAX_PLANES, V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE,
            V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, V4L2_CID_MPEG_VIDEO_BITRATE,
            V4L2_CID_MPEG_VIDEO_BITRATE_MODE, V4L2_COLORSPACE_DEFAULT,
            V4L2_COLORSPACE_JPEG, V4L2_FIELD_ANY, V4L2_FIELD_NONE,
            V4L2_MEMORY_DMABUF, V4L2_MEMORY_MMAP, V4L2_PIX_FMT_MJPEG,
            V4L2_PIX_FMT_YUV420, VIDIOC_DQBUF, VIDIOC_G_CTRL, VIDIOC_QBUF,
            VIDIOC_QUERYBUF, VIDIOC_REQBUFS, VIDIOC_S_CTRL, VIDIOC_S_FMT,
            VIDIOC_STREAMON, v4l2_buffer, v4l2_buf_type, v4l2_control,
            v4l2_format, v4l2_plane, v4l2_requestbuffers,
        )
        self._c, self._f, self._mm = ctypes, fcntl, mmap
        self._v = sys.modules["v4l2"]
        self.frame_size = frame_size
        self.vd = open(ENC_DEV, "rb+", buffering=0)
        self.buf_available = queue.Queue()
        self.buf_done = queue.Queue()
        self.bufs = {}
        fmt = v4l2_format()
        fmt.type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE
        fmt.fmt.pix_mp.width = w
        fmt.fmt.pix_mp.height = h
        fmt.fmt.pix_mp.pixelformat = V4L2_PIX_FMT_YUV420
        fmt.fmt.pix_mp.plane_fmt[0].bytesperline = stride
        fmt.fmt.pix_mp.field = V4L2_FIELD_ANY
        fmt.fmt.pix_mp.colorspace = V4L2_COLORSPACE_JPEG
        fmt.fmt.pix_mp.num_planes = 1
        fcntl.ioctl(self.vd, VIDIOC_S_FMT, fmt)
        fmt = v4l2_format()
        fmt.type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE
        fmt.fmt.pix_mp.width = w
        fmt.fmt.pix_mp.height = h
        fmt.fmt.pix_mp.pixelformat = V4L2_PIX_FMT_MJPEG
        fmt.fmt.pix_mp.field = V4L2_FIELD_ANY
        fmt.fmt.pix_mp.colorspace = V4L2_COLORSPACE_DEFAULT
        fmt.fmt.pix_mp.num_planes = 1
        fmt.fmt.pix_mp.plane_fmt[0].sizeimage = 1024 * 1024
        fcntl.ioctl(self.vd, VIDIOC_S_FMT, fmt)
        # Variable bitrate. Constant bitrate on this chip did not spend the budget.
        mode = self._ctrl(V4L2_CID_MPEG_VIDEO_BITRATE_MODE, 0)
        rate = self._ctrl(V4L2_CID_MPEG_VIDEO_BITRATE, ENC_RATE)
        print("[cam] encoder mode", mode, "bitrate", rate, flush=True)
        self._reqbufs(6, V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, V4L2_MEMORY_DMABUF, map_it=False)
        self._reqbufs(4, V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, V4L2_MEMORY_MMAP, map_it=True)
        for kind in (V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE):
            fcntl.ioctl(self.vd, VIDIOC_STREAMON, v4l2_buf_type(kind))
        self._running = True
        self.thread = threading.Thread(target=self._poll, daemon=True)
        self.thread.start()

    def _ctrl(self, cid, value):
        ctrl = self._v.v4l2_control()
        ctrl.id = cid
        ctrl.value = value
        self._f.ioctl(self.vd, self._v.VIDIOC_S_CTRL, ctrl)
        ctrl.value = 0
        self._f.ioctl(self.vd, self._v.VIDIOC_G_CTRL, ctrl)
        return ctrl.value

    def _reqbufs(self, count, kind, memory, map_it):
        v = self._v
        req = v.v4l2_requestbuffers()
        req.count = count
        req.type = kind
        req.memory = memory
        self._f.ioctl(self.vd, v.VIDIOC_REQBUFS, req)
        if not map_it:
            for i in range(req.count):
                self.buf_available.put(i)
            return
        for i in range(req.count):
            planes = (v.v4l2_plane * v.VIDEO_MAX_PLANES)()
            buf = v.v4l2_buffer()
            self._c.memset(self._c.byref(buf), 0, self._c.sizeof(buf))
            buf.type = kind
            buf.memory = memory
            buf.index = i
            buf.length = 1
            buf.m.planes = planes
            self._f.ioctl(self.vd, v.VIDIOC_QUERYBUF, buf)
            self.bufs[i] = (
                self._mm.mmap(
                    self.vd.fileno(), buf.m.planes[0].length,
                    self._mm.PROT_READ | self._mm.PROT_WRITE, self._mm.MAP_SHARED,
                    offset=buf.m.planes[0].m.mem_offset,
                ),
                buf.m.planes[0].length,
            )
            self._f.ioctl(self.vd, v.VIDIOC_QBUF, buf)

    def submit(self, fd, done):
        v = self._v
        planes = (v.v4l2_plane * v.VIDEO_MAX_PLANES)()
        buf = v.v4l2_buffer()
        buf.type = v.V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE
        buf.index = self.buf_available.get(timeout=2)
        buf.field = v.V4L2_FIELD_NONE
        buf.memory = v.V4L2_MEMORY_DMABUF
        buf.length = 1
        buf.m.planes = planes
        buf.m.planes[0].m.fd = fd
        buf.m.planes[0].bytesused = self.frame_size
        buf.m.planes[0].length = self.frame_size
        self._f.ioctl(self.vd, v.VIDIOC_QBUF, buf)
        self.buf_done.put(done)

    def _poll(self):
        import select
        v = self._v
        poll = select.poll()
        poll.register(self.vd, select.POLLIN)
        while self._running or not self.buf_done.empty():
            if not poll.poll(400):
                if not self._running:
                    break
                continue
            self._dq(v.V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, v.V4L2_MEMORY_DMABUF, capture=False)
            self._dq(v.V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, v.V4L2_MEMORY_MMAP, capture=True)

    def _dq(self, kind, memory, capture):
        v = self._v
        planes = (v.v4l2_plane * v.VIDEO_MAX_PLANES)()
        buf = v.v4l2_buffer()
        self._c.memset(self._c.byref(buf), 0, self._c.sizeof(buf))
        buf.type = kind
        buf.memory = memory
        buf.length = 1
        buf.m.planes = planes
        try:
            self._f.ioctl(self.vd, v.VIDIOC_DQBUF, buf)
        except OSError:
            return
        if not capture:
            self.buf_available.put(buf.index)
            return
        mm, length = self.bufs[buf.index]
        mm.seek(0)
        data = mm.read(buf.m.planes[0].bytesused)
        planes2 = (v.v4l2_plane * v.VIDEO_MAX_PLANES)()
        buf2 = v.v4l2_buffer()
        buf2.type = kind
        buf2.memory = memory
        buf2.index = buf.index
        buf2.length = 1
        buf2.m.planes = planes2
        buf2.m.planes[0].length = length
        self._f.ioctl(self.vd, v.VIDIOC_QBUF, buf2)
        try:
            self.on_jpeg(data)
        finally:
            done = self.buf_done.get()
            done()

    def stop(self):
        self._running = False
        if getattr(self, "thread", None):
            self.thread.join(timeout=2)
        while self.vd and not self.buf_done.empty():
            self.buf_done.get()()
        if not self.vd:
            return
        v = self._v
        for kind, memory in (
            (v.V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, v.V4L2_MEMORY_DMABUF),
            (v.V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, v.V4L2_MEMORY_MMAP),
        ):
            try:
                self._f.ioctl(self.vd, v.VIDIOC_STREAMOFF, v.v4l2_buf_type(kind))
                req = v.v4l2_requestbuffers()
                req.count = 0
                req.type = kind
                req.memory = memory
                self._f.ioctl(self.vd, v.VIDIOC_REQBUFS, req)
            except OSError as exc:
                print("[cam] encoder stop", exc)
        for mm, _ in self.bufs.values():
            mm.close()
        self.bufs = {}
        self.vd.close()
        self.vd = None


class Camera:
    def __init__(self):
        self.enc = None
        self._run = False
        self._qlock = threading.Lock()
        self.dur_id = None
        self.dur = (33333, 50000)

    def open(self):
        import libcamera
        from libcamera import CameraManager, Orientation, Request, Size, StreamRole
        self.lc = libcamera
        self.Request = Request
        self.cm = CameraManager.singleton()
        cam = self.cm.cameras[0]
        cam.acquire()
        self.cam = cam
        cfg = cam.generate_configuration([StreamRole.VideoRecording, StreamRole.Raw])
        main, raw = cfg.at(0), cfg.at(1)
        main.size = Size(*LIVE)
        raw.size = Size(*RAW)
        main.buffer_count = raw.buffer_count = 4
        cfg.orientation = Orientation.Rotate180
        cfg.validate()
        cam.configure(cfg)
        self.stream = main.stream
        self.raw = raw.stream
        self.size = (main.size.width, main.size.height)
        self.stride = main.stride
        self.frame_size = main.frame_size
        self.alloc = libcamera.FrameBufferAllocator(cam)
        for stream in (self.stream, self.raw):
            if self.alloc.allocate(stream) < 0:
                raise RuntimeError("buffer allocate failed")
        self.nbuf = len(self.alloc.buffers(self.stream))
        ctrl = {}
        for cid, _info in cam.controls.items():
            if cid.name == "FrameDurationLimits":
                self.dur_id = cid
                ctrl[cid] = self.dur
            elif cid.name == "Sharpness":
                ctrl[cid] = 3.0
            elif cid.name in ("AeEnable", "AwbEnable"):
                ctrl[cid] = True
            elif cid.name == "NoiseReductionMode":
                ctrl[cid] = 2
        cam.start(ctrl)
        self._run = True
        self.loop = threading.Thread(target=self._listen, daemon=True)
        self.loop.start()
        for i in range(self.nbuf):
            req = cam.create_request()
            for stream in (self.stream, self.raw):
                req.add_buffer(stream, self.alloc.buffers(stream)[i])
            cam.queue_request(req)
        print("[cam] open", self.size[0], "x", self.size[1], "bufs", self.nbuf, flush=True)

    def _listen(self):
        sel = selectors.DefaultSelector()
        sel.register(self.cm.event_fd, selectors.EVENT_READ)
        while self._run:
            if not sel.select(0.2):
                continue
            try:
                ready = self.cm.get_ready_requests()
            except RuntimeError:
                break
            for req in ready:
                if req.status != self.Request.Status.Complete or self.enc is None:
                    self._requeue(req)
                    continue
                try:
                    fb = req.buffers[self.stream]
                    self.enc.submit(fb.planes[0].fd, lambda req=req: self._requeue(req))
                except Exception as exc:
                    print("[cam] submit", exc)
                    self._requeue(req)
        sel.unregister(self.cm.event_fd)
        sel.close()

    def _requeue(self, req):
        try:
            if self.dur_id is not None:
                req.set_control(self.dur_id, self.dur)
        except Exception:
            self.dur_id = None
        req.reuse()
        with self._qlock:
            if self._run and self.cam is not None:
                self.cam.queue_request(req)

    def start_enc(self, on_jpeg):
        if self.enc:
            self.enc.stop()
        self.enc = HwEnc(on_jpeg)
        self.enc.start(self.size[0], self.size[1], self.stride, self.frame_size)

    def close(self):
        self._run = False
        if getattr(self, "loop", None):
            self.loop.join(timeout=2)
        if self.enc:
            self.enc.stop()
            self.enc = None
        with self._qlock:
            if getattr(self, "cam", None):
                try:
                    self.cam.stop()
                except Exception as exc:
                    print("[cam] stop", exc)
                self.cam.release()
                self.cam = None
        self.alloc = None
        time.sleep(0.25)
        gc.collect()


def _rec():
    return _rec_f is not None


def _idle_off():
    global _idle
    if _idle:
        _idle.cancel()
        _idle = None


def _ask_stop():
    """Encoder thread must not call rec_off. rec_off joins that thread."""
    global _rec_stopping
    if _rec_stopping or not _recording():
        return
    _rec_stopping = True
    threading.Thread(target=rec_off, daemon=True).start()


def _on_jpeg(data):
    global _rec_err
    if _mode == "record" and _rec_f is not None:
        try:
            _rec_f.write(data)
        except OSError as exc:
            print("[rec] write", exc, flush=True)
            if getattr(exc, "errno", None) == 28:
                _rec_err = "disk full"
            _ask_stop()
    else:
        _buf.write(data)


def cam_start(mode):
    global _cam, _on, _mode
    with _lock:
        if mode == "live" and _rec():
            return
        if _on and _mode == mode:
            return
        _idle_off()
        _mode = mode
        cam = _cam
        if cam is None:
            cam = Camera()
            try:
                cam.open()
            except Exception:
                cam.close()
                _mode = None
                raise
            _cam = cam
            _on = True
        lo, hi = (50000, 80000) if mode == "record" else (33333, 50000)
        cam.dur = (lo, hi)
        cam.start_enc(_on_jpeg)
        print("[cam]", mode, LIVE[0], "x", LIVE[1], flush=True)


def _end_file():
    global _rec_f, _rec_path, _rec_t0, _rec_timer
    if _rec_timer:
        _rec_timer.cancel()
        _rec_timer = None
    path = _rec_path
    rec = _rec_f
    _rec_f = _rec_path = _rec_t0 = None
    if rec:
        rec.close()
    if not path:
        return
    try:
        if os.path.getsize(path) == 0:
            os.unlink(path)
            ts = path[:-5] + ".ts"
            if os.path.isfile(ts):
                os.unlink(ts)
            print("[rec] removed empty", path)
            return
    except OSError:
        pass
    print("[rec] stopped", path)


def cam_stop(force=False):
    global _cam, _on, _mode, _rec_kind, _rec_t0, _rec_timer
    with _lock:
        if not force and _rec():
            return
        cam, _cam, _on, _mode = _cam, None, False, None
    if cam:
        cam.close()
    with _lock:
        if force:
            _end_file()
            _wav_close()
            _rec_kind = None
            _rec_t0 = None
            if _rec_timer:
                _rec_timer.cancel()
                _rec_timer = None
        _idle_off()
    if force:
        _mic.idle()
    _buf.frame = None
    print("[cam] stop", flush=True)


def _wav_hdr(nbytes):
    rate, ch, bits = 16000, 1, 16
    block = ch * bits // 8
    fmt = struct.pack("<HHIIHH", 1, ch, rate, rate * block, block, bits)
    return b"RIFF" + struct.pack("<I", 36 + nbytes) + b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", nbytes)


class WavOut:
    def __init__(self, path):
        self.path = path
        self.f = open(path, "wb", buffering=0)
        self.n = 0
        self.lock = threading.Lock()
        self.f.write(_wav_hdr(0))

    def write(self, data):
        with self.lock:
            if self.f is None:
                return
            self.f.write(data)
            self.n += len(data)
            if self.n // 32000 != (self.n - len(data)) // 32000:
                self._patch(self.f)

    def _patch(self, fh):
        fh.flush()
        here = fh.tell()
        fh.seek(4)
        fh.write(struct.pack("<I", 36 + self.n))
        fh.seek(40)
        fh.write(struct.pack("<I", self.n))
        fh.seek(here)

    def close(self):
        with self.lock:
            fh = self.f
            self.f = None
            n = self.n
            if fh is None:
                return
            try:
                self._patch(fh)
            except OSError:
                pass
            _shut(fh)
        if n == 0:
            try:
                os.unlink(self.path)
            except OSError:
                pass


def _mic_dev():
    try:
        out = subprocess.check_output(["arecord", "-l"], text=True, timeout=3, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    found = []
    for line in out.splitlines():
        m = re.match(r"card (\d+): .*\[([^\]]+)\], device (\d+):", line)
        if m:
            found.append((m.group(1), m.group(2), m.group(3)))
    if not found:
        return None
    usb = [c for c in found if "bcm" not in c[1].lower() and "hdmi" not in c[1].lower()]
    card, _name, dev = (usb or found)[0]
    _mic_boost(card)
    return "plughw:%s,%s" % (card, dev)


def _mic_boost(card):
    """Capture step 6 is +8.9 dB, about 2.8x. Step 0 is 0 dB and is where the USB mic boots."""
    subprocess.run(
        ["amixer", "-c", str(card), "cset", "numid=3", "6"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
    )


class Mic:
    """One arecord. Live listeners and the wav file share it."""

    def __init__(self):
        self.proc = None
        self.run = False
        self.wav = None
        self.clients = []
        self.lock = threading.Lock()

    def ensure(self):
        with self.lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            dev = _mic_dev()
            if not dev:
                raise OSError("no mic")
            try:
                self.proc = subprocess.Popen(
                    ["arecord", "-D", dev, "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-q"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise OSError("no mic") from exc
            self.run = True
            threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        try:
            while self.run and proc.stdout:
                chunk = proc.stdout.read(3200)
                if not chunk:
                    break
                self._fan(chunk)
        finally:
            self.run = False
            if _recording():
                _ask_stop()

    def _fan(self, chunk):
        with self.lock:
            wav = self.wav
            clients = list(self.clients)
        if wav is not None:
            try:
                wav.write(chunk)
            except OSError as exc:
                print("[rec] wav", exc, flush=True)
                if getattr(exc, "errno", None) == 28:
                    global _rec_err
                    _rec_err = "disk full"
                _ask_stop()
                return
        for q in clients:
            try:
                q.put_nowait(chunk)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(chunk)
                except queue.Full:
                    pass

    def add(self, q):
        with self.lock:
            self.clients.append(q)

    def drop(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def idle(self):
        with self.lock:
            if self.wav is not None or self.clients:
                return
            proc = self.proc
            self.proc = None
            self.run = False
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()


_mic = Mic()


def _recording():
    return _rec_f is not None or _wav_path is not None


def _wav_open(path):
    global _wav_path
    wav = WavOut(path)
    with _mic.lock:
        _mic.wav = wav
    _wav_path = path


def _wav_close():
    global _wav_path
    with _mic.lock:
        wav = _mic.wav
        _mic.wav = None
    _wav_path = None
    if wav is not None:
        wav.close()


def rec_start(kind):
    global _rec_kind, _rec_t0, _rec_timer, _rec_err
    if kind not in ("audio", "av"):
        kind = "av"
    if _recording():
        rec_off()
    os.makedirs(CLIPS, exist_ok=True)
    if _disk_free() < _KEEP:
        _rec_err = "disk full"
        raise OSError(28, "No space left on device")
    _rec_err = None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if kind == "av":
        rec_begin(stamp)
        try:
            cam_start("record")
        except Exception:
            _end_file()
            raise
    else:
        _rec_t0 = time.time()
        _arm_cap()
    try:
        _wav_open(os.path.join(CLIPS, "clip_%s.wav" % stamp))
        _mic.ensure()
        time.sleep(0.2)
        proc = _mic.proc
        if proc is None or proc.poll() is not None:
            raise OSError("no mic")
    except Exception:
        _wav_close()
        _mic.idle()
        if _rec() or _mode == "record":
            rec_off()
        else:
            if _rec_timer:
                _rec_timer.cancel()
                _rec_timer = None
            _rec_t0 = None
        _rec_err = "no mic"
        raise
    _rec_kind = kind
    print("[rec]", kind, "clip_%s" % stamp, flush=True)


def _arm_cap():
    global _rec_timer
    if _rec_timer:
        _rec_timer.cancel()

    def cap():
        rec_off()
        print("[rec] 30 min", flush=True)

    _idle_off()
    _rec_timer = threading.Timer(1800, cap)
    _rec_timer.daemon = True
    _rec_timer.start()


def rec_begin(stamp=None):
    global _rec_f, _rec_path, _rec_t0, _rec_err
    os.makedirs(CLIPS, exist_ok=True)
    if _disk_free() < _KEEP:
        _rec_err = "disk full"
        raise OSError(28, "No space left on device")
    _rec_err = None
    if not stamp:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(CLIPS, "clip_%s.mjpg" % stamp)
    _rec_f, _rec_path, _rec_t0 = RecFile(path), path, time.time()
    _arm_cap()
    print("[rec]", path)


def rec_off():
    global _rec_stopping, _rec_kind, _rec_t0, _rec_timer
    with _rec_lock:
        _rec_stopping = True
        try:
            _wav_close()
            video = _rec() or _mode == "record"
            _rec_kind = None
            if not video:
                if _rec_timer:
                    _rec_timer.cancel()
                    _rec_timer = None
                _rec_t0 = None
                return
            enc = None
            if _cam and _cam.enc:
                enc = _cam.enc
                _cam.enc = None
            with _lock:
                _end_file()
            if enc:
                enc.stop()
            try:
                cam_start("live")
            except Exception as exc:
                print("[cam] live after rec", exc, flush=True)
            _later_stop()
        finally:
            _rec_stopping = False
    _mic.idle()


def _wait_jpeg(wait_s):
    deadline = time.monotonic() + wait_s
    while True:
        with _buf.ready:
            fr = _buf.frame
            if fr:
                return bytes(fr)
            remain = deadline - time.monotonic()
            if remain <= 0:
                return None
            _buf.ready.wait(timeout=min(0.4, remain))


def _tail_jpeg(path, tail=512 * 1024):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - tail))
            data = f.read()
    except OSError:
        return None
    end = data.rfind(b"\xff\xd9")
    if end < 0:
        return None
    start = data.rfind(b"\xff\xd8", 0, end)
    if start < 0:
        return None
    return data[start:end + 2]


def _grab_jpeg():
    if _rec() or _mode == "record":
        return _tail_jpeg(_rec_path) if _rec_path else None
    own = not _on
    if own:
        try:
            cam_start("live")
        except Exception as exc:
            print("[cam] snap failed", exc, flush=True)
            return None
    fr = _wait_jpeg(3.0)
    if own:
        _later_stop()
    return fr


def _later_stop():
    global _idle
    if _rec() or _mode == "record":
        return
    _idle_off()

    def go():
        with _lock:
            if _nview or _rec() or _mode == "record":
                return
        cam_stop()

    _idle = threading.Timer(5, go)
    _idle.daemon = True
    _idle.start()


def _status():
    on = _recording()
    path = _rec_path or _wav_path
    return {
        "recording": on,
        "mode": _rec_kind if on else "",
        "elapsed_s": int(time.time() - _rec_t0) if on and _rec_t0 else 0,
        "max_s": 1800,
        "size": f"{LIVE[0]}x{LIVE[1]}" if _rec() else None,
        "file": os.path.basename(path) if path else None,
        "error": _rec_err,
    }


def _clip(name):
    if not name or "/" in name or "\\" in name:
        return None
    if not (name.endswith(".mjpg") or name.endswith(".wav")):
        return None
    p = os.path.realpath(os.path.join(CLIPS, name))
    return p if p.startswith(os.path.realpath(CLIPS) + os.sep) and os.path.isfile(p) else None


def _open_stem(path):
    return os.path.splitext(os.path.realpath(path))[0]


def _clip_busy(path):
    stem = _open_stem(path)
    for open_path in (_rec_path, _wav_path):
        if open_path and _open_stem(open_path) == stem:
            return True
    return False


def _unlink_clip(path):
    os.unlink(path)
    stem, ext = os.path.splitext(path)
    if ext != ".mjpg":
        return
    for extra in (stem + ".ts", stem + ".idx", stem + ".wav"):
        if os.path.isfile(extra):
            os.unlink(extra)


def _stage_target():
    host = "dante@192.168.1.5"
    dest = "/backup/main/pi_camera"
    key = "/home/dante/.ssh/id_ed25519_staging"
    cfg = os.path.join(os.path.dirname(HERE), "setting", "camera.json")
    try:
        with open(cfg, encoding="utf-8") as fh:
            st = json.load(fh).get("staging") or {}
        host = st.get("ssh") or host
        dest = (st.get("dir") or dest).rstrip("/")
        if st.get("key"):
            key = os.path.expanduser(st["key"])
    except (OSError, ValueError, TypeError):
        pass
    return host, dest, key


def _ssh_argv():
    host, _dest, key = _stage_target()
    if not os.path.isfile(key):
        raise OSError("no staging key")
    return [
        "ssh", "-i", key, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8", host,
    ]


def _stage_put(path):
    """Stream the clip to GPU staging in one SSH. Local files stay until sizes match."""
    _host, dest, _key = _stage_target()
    files = [path]
    stem, ext = os.path.splitext(path)
    if ext == ".mjpg":
        for extra in (stem + ".ts", stem + ".idx", stem + ".wav"):
            if os.path.isfile(extra):
                files.append(extra)
    inc = dest + "/.incoming-" + str(os.getpid()) + "-" + os.path.basename(path)
    checks, moves = [], []
    for local in files:
        name = os.path.basename(local)
        src = shlex.quote(inc + "/" + name)
        checks.append('[ "$(stat -c %s ' + src + ')" = "' + str(os.path.getsize(local)) + '" ]')
        moves.append("mv -f " + src + " " + shlex.quote(dest + "/" + name))
    cmd = "\n".join([
        "inc=" + shlex.quote(inc),
        "dest=" + shlex.quote(dest),
        'cleanup() { rm -rf "$inc"; }',
        "trap cleanup EXIT",
        "mountpoint -q /backup/main || exit 2",
        'mkdir -p "$dest" "$inc"',
        'tar -C "$inc" -xf -',
        " && ".join(checks) + " || exit 3",
        " && ".join(moves),
        'rmdir "$inc"',
        "trap - EXIT",
        "echo ok",
    ])
    r_fd, w_fd = os.pipe()
    proc = None
    try:
        proc = subprocess.Popen(
            _ssh_argv() + [cmd], stdin=r_fd,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        os.close(r_fd)
        r_fd = None
        with os.fdopen(w_fd, "wb") as sink:
            w_fd = None
            with tarfile.open(fileobj=sink, mode="w|") as tar:
                for local in files:
                    tar.add(local, arcname=os.path.basename(local))
        out, err_b = proc.communicate(timeout=7200)
    except subprocess.TimeoutExpired:
        if proc and proc.poll() is None:
            proc.kill()
            proc.communicate()
        return "staging timed out"
    except Exception as exc:
        if proc and proc.poll() is None:
            proc.kill()
            proc.communicate()
        print("[stage] ssh", exc, flush=True)
        return "upload failed"
    finally:
        if r_fd is not None:
            os.close(r_fd)
        if w_fd is not None:
            os.close(w_fd)
    if proc.returncode == 0 and (out or b"").strip() == b"ok":
        return None
    note = (err_b or b"").decode("utf-8", "replace").strip()
    if note:
        print("[stage] ssh", proc.returncode, note[-300:], flush=True)
    if proc.returncode == 2:
        return "staging not mounted"
    if proc.returncode == 255:
        return "staging unreachable"
    return "upload failed"


def _stage_worker(name, path):
    try:
        err = _stage_put(path)
    except subprocess.TimeoutExpired:
        err = "staging timed out"
    except OSError as exc:
        print("[stage]", name, exc, flush=True)
        err = "staging unreachable"
    if not err and _rec_path and os.path.realpath(_rec_path) == os.path.realpath(path):
        err = "uploaded, still recording"
    if err:
        print("[stage]", name, err, flush=True)
        with _stage_lock:
            _stage_jobs[name] = {"state": "error", "error": err}
        return
    _unlink_clip(path)
    print("[stage]", name, "ok", flush=True)
    with _stage_lock:
        _stage_jobs[name] = {"state": "ok", "error": None}


def _jpegs(path, start=0):
    buf = b""
    with open(path, "rb") as f:
        if start:
            f.seek(start)
        while True:
            chunk = f.read(65536)
            if not chunk:
                return
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                if a < 0:
                    buf = buf[-1:] if buf else b""
                    break
                b = buf.find(b"\xff\xd9", a + 2)
                if b < 0:
                    buf = buf[a:]
                    break
                yield buf[a:b + 2]
                buf = buf[b + 2:]


def _times(path):
    try:
        data = open(path[:-5] + ".ts", "rb").read()
    except OSError:
        return []
    n = len(data) // 4
    return [struct.unpack_from("<I", data, i * 4)[0] / 1000.0 for i in range(n)]


def _clip_seconds(path):
    times = _times(path)
    return times[-1] if times else None


_idx_lock = threading.Lock()
_stage_lock = threading.Lock()
_stage_jobs = {}


def _scan_offsets(path):
    offsets = []
    with open(path, "rb") as f:
        buf = b""
        base = 0
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                if a < 0:
                    if len(buf) > 1:
                        base += len(buf) - 1
                        buf = buf[-1:]
                    break
                end = buf.find(b"\xff\xd9", a + 2)
                if end < 0:
                    base += a
                    buf = buf[a:]
                    break
                offsets.append(base + a)
                end += 2
                base += end
                buf = buf[end:]
    return offsets


def _offsets(path):
    idx = path[:-5] + ".idx"
    with _idx_lock:
        try:
            st = os.stat(path)
            ist = os.stat(idx)
            if ist.st_mtime >= st.st_mtime and ist.st_size >= 8 and ist.st_size % 8 == 0:
                data = open(idx, "rb").read()
                return [struct.unpack_from("<Q", data, i * 8)[0] for i in range(len(data) // 8)]
        except OSError:
            pass
        offsets = _scan_offsets(path)
        tmp = idx + ".tmp"
        with open(tmp, "wb") as f:
            for off in offsets:
                f.write(struct.pack("<Q", off))
        os.replace(tmp, idx)
        return offsets


def _seek_at(path, start_s):
    times = _times(path)
    if start_s <= 0:
        return 0, 0, times
    if times:
        i = bisect.bisect_left(times, start_s)
        if i >= len(times):
            i = len(times) - 1
    else:
        i = int(start_s / 0.15)
    if i <= 0:
        return 0, 0, times
    offsets = _offsets(path)
    if not offsets:
        return 0, 0, times
    if i >= len(offsets):
        i = len(offsets) - 1
    return i, offsets[i], times


def _when(text):
    try:
        t = float(text)
    except (TypeError, ValueError):
        return 0.0
    if t != t or t < 0:
        return 0.0
    return t


def _frame_at(path, start_s):
    _i, off, _times_v = _seek_at(path, start_s)
    buf = b""
    with open(path, "rb") as f:
        if off:
            f.seek(off)
        while len(buf) < 2 * 1024 * 1024:
            chunk = f.read(65536)
            if not chunk:
                break
            buf += chunk
            a = buf.find(b"\xff\xd8")
            if a < 0:
                buf = buf[-1:]
                continue
            end = buf.find(b"\xff\xd9", a + 2)
            if end >= 0:
                return buf[a:end + 2]
            buf = buf[a:]
    return None


def _play(path, wfile, start_s=0.0):
    start_i, start_off, times = _seek_at(path, start_s)
    if times and start_i < len(times):
        base = times[start_i]
    else:
        base = start_i * 0.15
    t0 = time.monotonic() - base
    for i, fr in enumerate(_jpegs(path, start_off), start_i):
        if times and i < len(times):
            w = times[i] - (time.monotonic() - t0)
            if w > 0:
                time.sleep(min(w, 2))
        else:
            time.sleep(0.15)
        wfile.write(BOUND + fr + b"\r\n")
        wfile.flush()


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def _mem():
    total = free = None
    text = _read("/proc/meminfo") or ""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[0] == "MemTotal:":
            total = int(parts[1]) // 1024
        elif parts[0] == "MemAvailable:":
            free = int(parts[1]) // 1024
    return total, free


def _disk():
    try:
        st = os.statvfs("/")
    except OSError:
        return None, None
    return (
        st.f_blocks * st.f_frsize // (1024 * 1024),
        st.f_bavail * st.f_frsize // (1024 * 1024),
    )


def _cpu_jiff(which):
    text = _read("/proc/stat") or ""
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        nums = []
        for p in line.split()[1:]:
            try:
                nums.append(int(p))
            except ValueError:
                return None
        if len(nums) < 4:
            return None
        return nums[3] if which == "idle" else sum(nums)
    return None


_rssi_mono = 0.0
_rssi_val = None


def _rssi():
    global _rssi_mono, _rssi_val
    now = time.monotonic()
    if _rssi_mono and now - _rssi_mono < 600:
        return _rssi_val
    _rssi_mono = now
    text = _read("/proc/net/wireless") or ""
    val = None
    for line in text.splitlines():
        if "wlan" not in line:
            continue
        parts = line.replace(".", " ").split()
        if len(parts) >= 4:
            try:
                val = int(float(parts[3]))
            except ValueError:
                val = None
            break
    _rssi_val = val
    return val


def _units(names):
    lines = []
    try:
        import subprocess
        r = subprocess.run(
            ["systemctl", "is-active", *names],
            capture_output=True, text=True, timeout=2,
        )
        lines = (r.stdout or "").splitlines()
    except Exception:
        lines = []
    out = {}
    for i, name in enumerate(names):
        key = name.replace(".service", "").replace(".timer", "").replace("-", "_")
        state = lines[i].strip() if i < len(lines) else ""
        out[key] = state or "unknown"
    return out


def _clips_stat():
    n = size = 0
    if not os.path.isdir(CLIPS):
        return n, size
    for name in os.listdir(CLIPS):
        if not name.endswith(".mjpg"):
            continue
        n += 1
        try:
            size += os.path.getsize(os.path.join(CLIPS, name))
        except OSError:
            pass
    return n, size


def _iio_float(path):
    raw = _read(path)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _bme680():
    """Bosch BME680 via the kernel IIO driver. No userspace sensor library.

    Kernel 6.6 sysfs units: temperature millidegree C, humidity percent,
    pressure kilopascal. A value that is already in the human unit is kept.
    """
    root = "/sys/bus/iio/devices"
    try:
        names = os.listdir(root)
    except OSError:
        return None
    base = None
    for name in names:
        path = os.path.join(root, name)
        if _read(os.path.join(path, "name")) == "bme680":
            base = path
            break
    if not base:
        return None
    temp = _iio_float(os.path.join(base, "in_temp_input"))
    hum = _iio_float(os.path.join(base, "in_humidityrelative_input"))
    press = _iio_float(os.path.join(base, "in_pressure_input"))
    gas = _iio_float(os.path.join(base, "in_resistance_input"))
    if temp is None and hum is None and press is None and gas is None:
        return None
    if temp is not None and abs(temp) > 200:
        temp /= 1000.0
    if hum is not None and abs(hum) > 200:
        hum /= 1000.0
    if press is not None:
        if press < 200:
            press *= 10.0
        elif press > 20000:
            press /= 100.0
    out = {}
    if temp is not None:
        out["temp_c"] = round(temp, 1)
    if hum is not None:
        out["humidity"] = round(hum, 1)
    if press is not None:
        out["pressure_hpa"] = round(press, 1)
    if gas is not None and gas > 0:
        out["gas_ohm"] = int(round(gas))
    return out or None


def _health():
    temp_raw = _read("/sys/class/thermal/thermal_zone0/temp")
    temp = int(temp_raw) / 1000 if temp_raw and temp_raw.isdigit() else None
    total, free = _mem()
    disk_total, disk_free = _disk()
    clips_n, clips_b = _clips_stat()
    return {
        "temp_c": temp,
        "sensor": _bme680(),
        "ram_mb": total,
        "ram_free_mb": free,
        "sd_mb": disk_total,
        "sd_free_mb": disk_free,
        "throttled": _read("/sys/devices/platform/soc/soc:firmware/get_throttled"),
        "wifi_rssi": _rssi(),
        "cpu_total": _cpu_jiff("total"),
        "cpu_idle": _cpu_jiff("idle"),
        "clips": clips_n,
        "clips_bytes": clips_b,
        "camera": _status(),
        "units": _units([
            "flask_camera.service",
            "wifi-watchdog.timer",
            "motor-hours.service",
            "lcd-monitor.service",
        ]),
    }


_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if self.path.startswith("/health"):
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, content_type, extra=()):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(*HDR)
        for item in extra:
            self.send_header(*item)
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj), "application/json")

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/delete":
            self._delete(parse_qs(u.query).get("f", [None])[0])
            return
        if u.path == "/stage":
            self._stage(parse_qs(u.query).get("f", [None])[0])
            return
        self._send(404, b"not found", "text/plain")

    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        if path == "/health":
            self._json(_health())
            return
        if path == "/sensor":
            body = _bme680()
            if not body:
                self._json({"temp_c": None, "humidity": None, "pressure_hpa": None}, 503)
                return
            self._json(body)
            return
        if path == "/snap.jpg":
            self._snap()
            return
        if path == "/record":
            q = parse_qs(u.query)
            self._record(q.get("on", [None])[0], q.get("kind", [None])[0])
            return
        if path == "/audio":
            self._audio()
            return
        if path == "/video_feed":
            self._feed()
            return
        if path == "/":
            self._file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
            return
        if path == "/clips":
            self._clips()
            return
        if path == "/stage":
            self._stage_status(parse_qs(u.query).get("f", [None])[0])
            return
        if path.startswith("/download/"):
            self._clip_download(path[10:])
            return
        if path.startswith("/clip/"):
            self._clip_play(path[6:], u.query)
            return
        if path.startswith("/web/"):
            name = path[5:]
            if name in ("style.css", "live.js"):
                self._file(os.path.join(WEB, name), _MIME.get(os.path.splitext(name)[1], "application/octet-stream"))
                return
        self._send(404, b"not found", "text/plain")

    def _file(self, path, content_type):
        try:
            data = open(path, "rb").read()
        except OSError:
            self._send(404, b"not found", "text/plain")
            return
        self._send(200, data, content_type)

    def _record(self, on, kind):
        global _rec_err
        if on in ("1", "true", "on"):
            if kind not in ("audio", "av"):
                kind = "av"
            try:
                if not (_recording() and _rec_kind == kind):
                    rec_start(kind)
            except Exception as exc:
                print("[rec] start failed", exc, flush=True)
                if not _rec_err:
                    _rec_err = "no mic"
            if not _recording():
                self._json(_status(), 503)
                return
        elif on in ("0", "false", "off"):
            rec_off()
        self._json(_status())

    def _audio(self):
        try:
            _mic.ensure()
        except OSError:
            self._send(503, b"no mic", "text/plain")
            return
        q = queue.Queue(maxsize=8)
        _mic.add(q)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header(*HDR)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(_wav_hdr(0x7FFFF000))
            while True:
                try:
                    chunk = q.get(timeout=2)
                except queue.Empty:
                    proc = _mic.proc
                    if proc is None or proc.poll() is not None:
                        return
                    continue
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            _mic.drop(q)
            _mic.idle()

    def _feed(self):
        global _nview
        if _rec() or _mode == "record":
            self._send(204, b"", "text/plain")
            return
        if not _on:
            try:
                cam_start("live")
            except Exception as exc:
                print("[cam] live failed", exc)
                self._send(503, b"camera off", "text/plain")
                return
        if not _on:
            self._send(503, b"camera off", "text/plain")
            return
        with _lock:
            _nview += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header(*HDR)
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                if _mode == "record":
                    return
                with _buf.ready:
                    if not _on:
                        return
                    if not _buf.ready.wait(timeout=1):
                        continue
                    fr = _buf.frame
                if fr:
                    self.wfile.write(BOUND + fr + b"\r\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            with _lock:
                _nview = max(0, _nview - 1)
                if _nview == 0 and not _rec():
                    _later_stop()

    def _clips(self):
        cam_stop(True)
        rows = []
        if os.path.isdir(CLIPS):
            names = set(os.listdir(CLIPS))
            for name in sorted(names, reverse=True):
                if name.endswith(".wav") and (name[:-4] + ".mjpg") in names:
                    continue
                if name.endswith(".mjpg") or name.endswith(".wav"):
                    clip_path = os.path.join(CLIPS, name)
                    st = os.stat(clip_path)
                    if name.endswith(".wav"):
                        dur = max(0, st.st_size - 44) / 32000
                    else:
                        dur = _clip_seconds(clip_path)
                    dur_attr = f' data-d="{dur:.3f}"' if dur else ""
                    with _stage_lock:
                        busy = (_stage_jobs.get(name) or {}).get("state") == "uploading"
                    up = ' disabled>...' if busy else '>Upload'
                    rows.append(
                        f'<div class="row"><button type="button" data-f="{name}"{dur_attr}>{name}'
                        f'<span>{datetime.fromtimestamp(st.st_mtime).strftime("%d %b %H:%M")} · {st.st_size/1048576:.1f} MB</span></button>'
                        f'<a class="btn" href="/download/{name}">Save</a>'
                        f'<button type="button" class="stage" data-f="{name}"{up}</button>'
                        f'<button type="button" class="del" data-f="{name}">Delete</button></div>'
                    )
        html = open(os.path.join(WEB, "clips.html"), encoding="utf-8").read()
        html = html.replace("__LIST__", "".join(rows) or '<p class="empty">No clips yet</p>')
        self._send(200, html, "text/html; charset=utf-8")

    def _delete(self, name):
        path = _clip(name)
        if not path:
            self._send(404, b"not found", "text/plain")
            return
        if _clip_busy(path):
            self._send(409, b"recording", "text/plain")
            return
        _unlink_clip(path)
        self._json({"ok": True, "file": os.path.basename(path)})

    def _stage_status(self, name):
        with _stage_lock:
            job = dict(_stage_jobs.get(name) or {})
        if not job:
            self._json({"state": "idle" if _clip(name) else "missing"})
            return
        self._json({"state": job["state"], "error": job.get("error")})

    def _stage(self, name):
        path = _clip(name)
        if not path:
            with _stage_lock:
                done = (_stage_jobs.get(name) or {}).get("state") == "ok"
            self._json({"state": "ok" if done else "missing"}, 200 if done else 404)
            return
        if _clip_busy(path):
            self._json({"state": "error", "error": "recording"}, 409)
            return
        with _stage_lock:
            job = _stage_jobs.get(name)
            if job and job["state"] == "uploading":
                self._json({"state": "uploading"}, 202)
                return
            _stage_jobs[name] = {"state": "uploading", "error": None}
        threading.Thread(
            target=_stage_worker, args=(os.path.basename(path), path), daemon=True,
        ).start()
        self._json({"state": "uploading"}, 202)

    def _snap(self):
        fr = _grab_jpeg()
        if not fr:
            self._send(503, b"no frame", "text/plain")
            return
        name = "pi-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".jpg"
        self._send(200, fr, "image/jpeg", extra=(
            ("Content-Disposition", 'attachment; filename="%s"' % name),
        ))

    def _clip_download(self, name):
        path = _clip(name)
        if not path:
            self._send(404, b"not found", "text/plain")
            return
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError:
            self._send(404, b"not found", "text/plain")
            return
        self.send_response(200)
        kind = "audio/wav" if path.endswith(".wav") else "video/x-motion-jpeg"
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
        self.send_header(*HDR)
        self.end_headers()
        try:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            fh.close()

    def _clip_play(self, name, query):
        path = _clip(name)
        if not path:
            self._send(404, b"not found", "text/plain")
            return
        qs = parse_qs(query)
        start = _when(qs.get("t", ["0"])[0])
        if qs.get("still", ["0"])[0] in ("1", "true"):
            fr = _frame_at(path, start)
            if not fr:
                self._send(404, b"no frame", "text/plain")
                return
            self._send(200, fr, "image/jpeg")
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header(*HDR)
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            _play(path, self.wfile, start)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass


def main():
    _mic_dev()
    if not _wait_encoder():
        sys.exit(f"[cam] {ENC_DEV} not usable")
    httpd = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    httpd.daemon_threads = True
    print("[cam] http://0.0.0.0:8080", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
