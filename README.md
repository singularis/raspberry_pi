# Raspberry Pi Zero W Camera Streamer (IMX519 16MP)

Ultra-lean MJPEG camera streamer built for the **Raspberry Pi Zero W** (single-core ARMv6, 427 MB RAM) paired with the **Arducam IMX519 16MP** camera.

**Repo layout:** `rpi_camera/` streamer · `rpi_monitoring/` LCD + `AGENTS.md` · `setting/` config and wifi watchdog.

## 2.4" SPI display

LCDWiki MPI2411 (ILI9341 + XPT2046). Enable `dtparam=spi=on`. Do **not** install LCD-show.

```bash
python3 rpi_monitoring/hello_lcd.py
```

Pins and rotation: `setting/display.json`.

## Design

Every byte and CPU cycle matters on Pi Zero. This streamer is built around three key principles:

1. **Zero OpenCV / NumPy** — JPEG encoding is handled entirely by Picamera2's built-in `MJPEGEncoder` (backed by libjpeg-turbo), eliminating ~80 MB of library overhead.
2. **YUV420 pixel format** — 1.5 bytes/pixel instead of 3 (BGR888), halving frame-buffer memory. The MJPEG encoder accepts YUV natively with no conversion.
3. **ISP-offloaded rotation** — 90° rotation via `libcamera.Transform`, zero CPU cost.

Additional optimisations:
- Single shared encode → broadcast to N viewers (no per-client encoding)
- 2 capture buffers (minimum for smooth pipeline)
- All ISP post-processing disabled (noise reduction, sharpening)
- Camera auto-starts on first viewer, auto-stops after last viewer leaves

### Measured Performance (640×480 @ 15 fps target)

| Metric | Value |
|--------|-------|
| RSS (idle) | ~70 MB |
| RSS (streaming) | ~72 MB |
| CPU (idle) | 0% |
| CPU (streaming) | ~31% |
| Threads (idle) | 3 |
| Actual FPS | ~37 fps |

## Setup

### 1. Install Dependencies

```bash
chmod +x rpi_camera/preinstall.sh
sudo ./rpi_camera/preinstall.sh
```

### 2. Hardware Configuration

Edit `/boot/firmware/config.txt` and ensure:

```text
dtoverlay=vc4-kms-v3d,cma-128
dtoverlay=imx519
gpu_mem=64
```

Reboot after changes.

### 3. Deploy as a Systemd Service

```bash
sudo cp rpi_camera/flask_camera.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable flask_camera.service
sudo systemctl start flask_camera.service
```

Check status:

```bash
sudo systemctl status flask_camera.service
journalctl -u flask_camera.service -f
```

## Endpoints

| Endpoint | Description |
|----------|-------------|
| `http://<pi-ip>:8080/` | HTML page with embedded live stream |
| `http://<pi-ip>:8080/video_feed` | Raw MJPEG stream (for Home Assistant, etc.) |

## WiFi watchdog

Keeps the Pi on the LAN when WiFi drops (common on Pi Zero W).

Every **2 minutes** it pings the router. If unreachable it logs whether the SSID is visible and the Pi's throttled flags, then escalates:

1. Fail 1: log only
2. Fail 2: bounce `wlan0` (`nmcli` disconnect/connect)
3. Fail 3: restart NetworkManager
4. Fail 4: reload WiFi driver (`brcmfmac`)
5. Fail 5+: reboot (30 min cooldown)

Events are also appended to `/var/lib/wifi-watchdog/events.log`.

```bash
./setting/install_wifi_watchdog.sh
journalctl -t wifi-watchdog -f
```

## Scheduled reboot

Reboots once a day at 07:00. Skips a Pi that booted in the last 10 minutes and lets a recording finish first.

```bash
./setting/install_pi_reboot.sh
journalctl -t pi-reboot
```
