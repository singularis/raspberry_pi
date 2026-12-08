"""LCD collector. The Pi only GETs /api/display."""

import os
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from checks import build, stamp_gpu
from fetch import assemble, fire
from model import snap

app = FastAPI()
_lock = threading.Lock()
_cache = {"snap": None, "leader": True}
ALLOW = {"192.168.0.89", "192.168.0.10", "127.0.0.1"}
WEB = os.path.join(os.path.dirname(__file__), "web")


def _windows_night(facts):
    """After 22:00 London, power the box off if it is still in Windows.

    A failed attempt must not count as done. The next refresh tries again
    while the tile still says Windows. start() does nothing if a job is already running.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from os_switch import Ops, apply_cancel, nightly_due, shutdown_skipped, start
    now = datetime.now(ZoneInfo("Europe/London"))
    os_name = ((facts or {}).get("gpu") or {}).get("os") or ""
    skipped = ""
    if shutdown_skipped(now):
        skipped = now.date().isoformat()
    if not nightly_due(now, os_name, skipped):
        return
    # A start after 22:00 is intentional. Leave it up for the rest of the night.
    # Unknown boot time is not proof it has been on since evening, so do not shut it down.
    verdict = Ops().boot_verdict()
    if verdict != "before":
        if verdict == "after":
            apply_cancel(Ops(), now)
        return
    start("gpu_power")


def leader():
    return bool(_cache.get("leader", True))


def refresh():
    if not leader():
        return
    facts = None
    try:
        facts = assemble()
        built = snap(build(facts), weather=facts.get("weather"), sensor=(facts.get("pi") or {}).get("sensor"))
    except Exception as exc:
        built = _cache.get("snap")
        print("refresh failed", type(exc).__name__)
    with _lock:
        if built is not None:
            _cache["snap"] = built
    if built is not None and leader():
        try:
            from lease import publish
            publish(built)
        except Exception as exc:
            print("publish failed", type(exc).__name__)
    if facts is not None and leader():
        _windows_night(facts)


def _remember(body):
    if body is None:
        return
    with _lock:
        _cache["snap"] = body


def _loop():
    while True:
        try:
            from lease import hold, load
            _cache["leader"] = hold()
            if not _cache["leader"]:
                _remember(load())
        except Exception:
            _cache["leader"] = True
        if _cache["leader"]:
            refresh()
        time.sleep(int(os.environ.get("REFRESH_S", "60")))


@app.on_event("startup")
def startup():
    if os.environ.get("COLLECTOR_LOOP", "1") == "1":
        threading.Thread(target=_loop, daemon=True).start()


@app.get("/ready")
def ready():
    with _lock:
        ok = _cache.get("snap") is not None
    if not ok:
        try:
            from lease import load
            _remember(load())
        except Exception:
            pass
        with _lock:
            ok = _cache.get("snap") is not None
    if not ok:
        return JSONResponse({"ready": False}, status_code=503)
    return {"ready": True, "leader": leader()}


def _kick(action):
    if action == "cancel_shutdown":
        from os_switch import Ops, apply_cancel
        apply_cancel(Ops())
        return
    if action in ("os_windows", "os_linux", "gpu_power"):
        from os_switch import start
        start(action)
        return
    fire(action)


def _lan(host):
    parts = (host or "").split(".")
    return len(parts) == 4 and parts[0] == "192" and parts[1] == "168" and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


@app.get("/")
def index():
    return FileResponse(os.path.join(WEB, "index.html"))


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/api/display")
def display():
    with _lock:
        body = _cache.get("snap")
    if body is None:
        try:
            from lease import load
            _remember(load())
        except Exception:
            pass
        with _lock:
            body = _cache.get("snap")
    if body is None and leader():
        refresh()
        with _lock:
            body = _cache.get("snap")
    if body is None:
        return JSONResponse({"schema": 1, "tiles": [], "summary": {"warn": 0, "crit": 0, "worst": ""}}, status_code=503)
    shown = dict(body)
    try:
        from os_switch import shutdown_skipped
        shown["shutdown_skipped"] = shutdown_skipped()
    except Exception:
        shown["shutdown_skipped"] = False
    return shown


@app.post("/api/actions")
async def actions(request: Request):
    host = request.client.host if request.client else ""
    if host not in ALLOW and not _lan(host):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    body = await request.json()
    action = body.get("id")
    if action in ("cam_audio", "cam_records"):
        from fetch import pi_record
        from checks import stamp_camera
        with _lock:
            snap = _cache.get("snap")
        try:
            status = pi_record(action, snap)
        except Exception as exc:
            return JSONResponse({"error": "camera", "detail": type(exc).__name__}, status_code=502)
        with _lock:
            stamp_camera(_cache.get("snap"), status)
        return JSONResponse({"ok": True, "id": action, "camera": status})
    if action not in ("wake", "backup", "os_windows", "os_linux", "gpu_power", "cancel_shutdown"):
        return JSONResponse({"error": "unknown"}, status_code=400)
    # The GPU buttons must not wait on SSH. start() only marks the job and
    # returns; the screen cache is updated before this response goes out.
    if action in ("os_windows", "os_linux", "gpu_power"):
        from os_switch import start
        start(action)
        with _lock:
            stamp_gpu(_cache.get("snap"), "starting")
        return JSONResponse({"ok": True, "id": action}, status_code=200)
    threading.Thread(target=_kick, args=(action,), daemon=True).start()
    return JSONResponse({"ok": True, "id": action}, status_code=200)
