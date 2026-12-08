"""Network checks. Each call is best-effort and returns a fact dict."""

import os
import re
import socket
import subprocess
import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import jwt

NODE_EXPORTER_PORT = int(os.environ.get("NODE_EXPORTER_PORT", "9100"))
BACKEPR = os.environ.get("BACKEPR_URL", "http://192.168.0.122:8000")
PI = os.environ.get("PI_HEALTH_URL", "http://192.168.0.89:8080/health")
VLLM = os.environ.get("VLLM_URL", "http://192.168.0.160:8000/health")
EATER_PROD = os.environ.get("EATER_PROD_URL", "https://chater.singularis.work/eater_get_today")
EATER_DEV = os.environ.get("EATER_DEV_URL", "https://chater.singularis.work/dev/eater_get_today")
EATER_PROD_HOP = os.environ.get("EATER_PROD_HOP", "http://chater-ui.chater-ui.svc.cluster.local:5000/eater_get_today")
EATER_DEV_HOP = os.environ.get("EATER_DEV_HOP", "http://chater-ui-dev.chater-ui-dev.svc.cluster.local:5000/dev/eater_get_today")
HEALTHZ = os.environ.get("EATER_HEALTHZ", "https://chater.singularis.work/healthz")
SYNTH_EMAIL = "singularis314@gmail.com"
UA = "lcd-synthetic"


_WANT = (
    "node_cpu_seconds_total",
    "node_memory_MemAvailable_bytes",
    "node_memory_MemTotal_bytes",
    "node_filesystem_avail_bytes",
    "node_filesystem_size_bytes",
    "node_hwmon_temp_celsius",
)
_SAMPLE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')
_DISK_FS = {"btrfs", "ext4", "xfs", "vfat"}
_node_cpu = {}


def parse_metrics(text):
    """Prometheus text format. Keeps only the series the node tiles use."""
    out = {}
    for line in text.splitlines():
        if not line.startswith(_WANT):
            continue
        m = _SAMPLE.match(line)
        if not m:
            continue
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        out.setdefault(m.group(1), []).append((dict(_LABEL.findall(m.group(2) or "")), value))
    return out


def scrape(ip, timeout=3):
    """The chart's node-exporter on that node. The cluster has no Prometheus for node metrics."""
    if not ip:
        return {}
    try:
        r = httpx.get(f"http://{ip}:{NODE_EXPORTER_PORT}/metrics", timeout=timeout)
        r.raise_for_status()
        return parse_metrics(r.text)
    except Exception:
        return {}


def _root_fs(series, name):
    for labels, value in series.get(name, []):
        if labels.get("mountpoint") == "/" and labels.get("fstype") != "tmpfs":
            return value
    return None


def node_metrics(node, ip):
    series = scrape(ip)
    cpu = None
    cpu_rows = series.get("node_cpu_seconds_total") or []
    if cpu_rows:
        total = sum(v for _, v in cpu_rows)
        idle = sum(v for labels, v in cpu_rows if labels.get("mode") == "idle")
        cpu = cpu_busy(total, idle, _node_cpu, node)
    avail = next((v for _, v in series.get("node_memory_MemAvailable_bytes", [])), None)
    mem_total = next((v for _, v in series.get("node_memory_MemTotal_bytes", [])), None)
    disk_avail = _root_fs(series, "node_filesystem_avail_bytes")
    disk_size = _root_fs(series, "node_filesystem_size_bytes")
    temps = [
        v for labels, v in series.get("node_hwmon_temp_celsius", [])
        if labels.get("chip", "").startswith("platform_coretemp") and labels.get("sensor") == "temp1"
    ]
    temp = max(temps) if temps else None
    ram_pct = (100 * (1 - avail / mem_total)) if avail and mem_total else None
    disk_pct = (100 * (1 - disk_avail / disk_size)) if disk_avail and disk_size else None
    free_gb = (avail / (1024 ** 3)) if avail else None
    return {"cpu": cpu, "ram_pct": ram_pct, "disk_pct": disk_pct, "temp": temp, "free_gb": free_gb, "ready": True, "disks": node_disks(series)}


def node_disks(series):
    """Real mounts only. Skip container and snap namespaces."""
    free_by = {
        labels.get("mountpoint"): v
        for labels, v in series.get("node_filesystem_avail_bytes", [])
        if labels.get("fstype") in _DISK_FS
    }
    out = []
    for labels, size in series.get("node_filesystem_size_bytes", []):
        if labels.get("fstype") not in _DISK_FS:
            continue
        mp = labels.get("mountpoint") or ""
        if not mp or mp.startswith("/run") or "snapd" in mp or mp.startswith("/var/lib/kubelet"):
            continue
        if size < 500 * 1024 * 1024 and mp != "/boot/efi":
            continue
        free = free_by.get(mp)
        pct = (100 * (1 - free / size)) if free is not None and size else None
        name = "root" if mp == "/" else mp.strip("/").replace("/", "-")
        out.append({"name": name, "pct": pct, "free_gb": (free / (1024 ** 3)) if free else None})
    out.sort(key=lambda d: -(d["free_gb"] or 0))
    return out


def k8s_ready():
    token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    if not os.path.exists(token_path):
        return {}
    try:
        token = open(token_path).read()
        r = httpx.get(
            "https://kubernetes.default.svc/api/v1/nodes",
            headers={"Authorization": "Bearer " + token},
            verify="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            timeout=4,
        )
        r.raise_for_status()
        out = {}
        for item in r.json().get("items", []):
            name = item["metadata"]["name"]
            ready = False
            for cond in item.get("status", {}).get("conditions", []):
                if cond.get("type") == "Ready":
                    ready = cond.get("status") == "True"
                if cond.get("type") == "MemoryPressure" and cond.get("status") == "True" and name == "racoon-worker":
                    out.setdefault(name, {})["pressure"] = True
            out.setdefault(name, {})["ready"] = ready
            for addr in item.get("status", {}).get("addresses", []):
                if addr.get("type") == "InternalIP":
                    out[name]["ip"] = addr.get("address")
        return out
    except Exception:
        return {}


def backepr():
    out = {}
    try:
        nodes = httpx.get(BACKEPR + "/api/health/nodes", timeout=4).json()
        for n in nodes:
            out[n.get("name")] = n
    except Exception:
        pass
    dash = {}
    try:
        dash = httpx.get(BACKEPR + "/api/dashboard", timeout=4).json()
    except Exception:
        pass
    state = {}
    try:
        state = httpx.get(BACKEPR + "/api/actions/state", timeout=4).json()
    except Exception:
        pass
    try:
        state["esp"] = httpx.get(BACKEPR + "/api/health/esp", timeout=4).json()
    except Exception:
        state["esp"] = {}
    return out, dash, state


# Pi health is polled off the assemble path. A slow Zero must not stall the snapshot,
# and a few failed GETs must not turn the tile grey.
_pi_mu = threading.Lock()
_pi = {"body": {}, "cpu": None, "ok_at": 0.0, "read_at": 0.0, "running": False}
_PI_OK_FOR = 300
_PI_IDLE_STOP = 180


def pi_health():
    """Cached /health. Empty once the last good sample is older than 5 minutes."""
    now = time.time()
    with _pi_mu:
        _pi["read_at"] = now
        fresh = now - _pi["ok_at"] <= _PI_OK_FOR
        body = dict(_pi["body"]) if fresh else {}
        cpu = _pi["cpu"] if fresh else None
        running = _pi["running"]
        if not running:
            _pi["running"] = True
    if cpu is not None:
        body["cpu"] = cpu
    if not running:
        threading.Thread(target=_pi_loop, daemon=True).start()
    return body


def _pi_loop():
    fail = 0
    notes = {}
    while True:
        with _pi_mu:
            idle = time.time() - _pi["read_at"]
        if idle > _PI_IDLE_STOP:
            with _pi_mu:
                _pi["running"] = False
            return
        body = None
        try:
            r = httpx.get(PI, timeout=10)
            r.raise_for_status()
            got = r.json()
            if isinstance(got, dict) and got:
                body = got
        except Exception:
            body = None
        if body is not None:
            cpu = cpu_busy(body.get("cpu_total"), body.get("cpu_idle"), notes)
            with _pi_mu:
                _pi["body"] = body
                _pi["cpu"] = cpu
                _pi["ok_at"] = time.time()
            fail = 0
            time.sleep(60)
            continue
        fail += 1
        time.sleep(min(120, 5 * (2 ** (fail - 1))))



def llm_power_state():
    """on, off, or starting. Empty when the command ConfigMap cannot be read."""
    token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    if not os.path.exists(token_path):
        return ""
    try:
        token = open(token_path).read()
        r = httpx.get(
            "https://kubernetes.default.svc/api/v1/namespaces/gpu-lifecycle/configmaps/gpu-lifecycle-controller-command",
            headers={"Authorization": "Bearer " + token},
            verify="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            timeout=4,
        )
        r.raise_for_status()
        data = (r.json().get("data") or {})
        phase = (data.get("phase") or data.get("desired") or "").strip().lower()
        if phase in ("off", "starting", "on"):
            return phase
        if (data.get("desired") or "") == "off":
            return "off"
        return ""
    except Exception:
        return ""



def _archive_only(last):
    steps = (last or {}).get("steps") or []
    errors = [s for s in steps if (s.get("status") or "").lower() == "error"]
    if not errors:
        return False
    def is_arch(step):
        text = ((step.get("message") or "") + " " + (step.get("error") or "")).lower()
        return "uuid" in text and "not found" in text
    return all(is_arch(s) for s in errors)


def _backup_stuck(last, state):
    if not (state or {}).get("backup_running"):
        return False
    raw = (last or {}).get("finished_at") or ""
    if not raw:
        return False
    try:
        fin = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if fin.tzinfo is None:
        fin = fin.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - fin).total_seconds() > 2 * 3600


def vllm_up():
    try:
        r = httpx.get(VLLM, timeout=3)
        return r.status_code < 500
    except Exception:
        return False


def _secret(ns, name):
    token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    if not os.path.exists(token_path):
        val = os.environ.get("JWT_SECRET_" + ns.replace("-", "_").upper())
        return val
    try:
        token = open(token_path).read()
        r = httpx.get(
            f"https://kubernetes.default.svc/api/v1/namespaces/{ns}/secrets/{name}",
            headers={"Authorization": "Bearer " + token},
            verify="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            timeout=4,
        )
        r.raise_for_status()
        import base64
        raw = r.json()["data"].get("JWT_SECRET")
        return base64.b64decode(raw).decode().strip() if raw else None
    except Exception:
        return None


def mint(secret):
    now = int(time.time())
    return jwt.encode(
        {"sub": SYNTH_EMAIL, "iat": now, "exp": now + 300, "name": "lcd-synthetic", "picture": ""},
        secret,
        algorithm="HS256",
    )


def _varint(buf, i):
    n = s = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << s
        if not b & 0x80:
            return n, i
        s += 7
    return n, i


def dish_count(buf):
    """Count TodayFood.dishes_today (field 1) from chater's protobuf reply."""
    i = n = 0
    while i < len(buf):
        key, j = _varint(buf, i)
        if j == i:
            break
        i = j
        field, wt = key >> 3, key & 7
        if wt == 0:
            _, i = _varint(buf, i)
        elif wt == 1:
            i += 8
        elif wt == 5:
            i += 4
        elif wt == 2:
            ln, i = _varint(buf, i)
            if field == 1:
                n += 1
            i += ln
        else:
            break
    return n


def _get_eater(url, token):
    t0 = time.monotonic()
    try:
        r = httpx.get(url, headers={"Authorization": "Bearer " + token, "User-Agent": UA}, timeout=15)
    except Exception as exc:
        return False, None, None, type(exc).__name__
    ms = int((time.monotonic() - t0) * 1000)
    dishes = None
    if r.status_code == 200:
        ctype = (r.headers.get("content-type") or "").lower()
        if "protobuf" in ctype or (r.content and r.content[:1] == b"\n"):
            dishes = dish_count(r.content)
        else:
            try:
                body = r.json()
            except Exception:
                body = None
            if isinstance(body, list):
                dishes = len(body)
            elif isinstance(body, dict):
                dishes = body.get("count") or len(body.get("dishes") or body.get("items") or [])
    return r.status_code == 200, ms, dishes, str(r.status_code)


def eater():
    """Prod up/down paints the tile. Dev is only the inner-screen row. Counts are SQL."""
    prod_secret = _secret("chater-ui", "chater-ui")
    dev_secret = _secret("chater-ui-dev", "chater-ui-dev")
    out = {"prod_ok": False, "dev_ok": False, "health_ok": False}
    try:
        hr = httpx.get(HEALTHZ, timeout=4)
        out["health_ok"] = hr.status_code < 500
    except Exception:
        out["health_ok"] = False
    if prod_secret:
        ok, _, _, _code = _get_eater(EATER_PROD, mint(prod_secret))
        out["prod_ok"] = ok
        if not ok:
            ok2, _, _, _code2 = _get_eater(EATER_PROD_HOP, mint(prod_secret))
            out["prod_ok"] = ok2
    if dev_secret:
        ok, _, _, _code = _get_eater(EATER_DEV, mint(dev_secret))
        out["dev_ok"] = ok
        if not ok:
            ok2, _, _, _code2 = _get_eater(EATER_DEV_HOP, mint(dev_secret))
            out["dev_ok"] = ok2
    out.update(eater_counts())
    return out


_EATER_KEYS = (
    "scans_today", "scans_yday", "ascans_today", "ascans_yday", "scans_7d", "scans_prev7",
    "users_today", "users_yday", "anon_today", "anon_yday", "users_7d", "users_prev7",
)


def eater_counts():
    """Today, yesterday, this week, and the week before. One query, read-only."""
    empty = {k: None for k in _EATER_KEYS}
    token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    if not os.path.exists(token_path):
        return empty
    anon = "anon_%@anonymous.local"
    try:
        import base64
        import psycopg2
        token = open(token_path).read()
        r = httpx.get(
            "https://kubernetes.default.svc/api/v1/namespaces/eater/secrets/eater.eater-db.credentials.postgresql.acid.zalan.do",
            headers={"Authorization": "Bearer " + token},
            verify="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            timeout=4,
        )
        r.raise_for_status()
        data = r.json()["data"]
        user = base64.b64decode(data["username"]).decode()
        password = base64.b64decode(data["password"]).decode()
        conn = psycopg2.connect(host="eater-db.eater.svc.cluster.local", dbname="eater", user=user, password=password, connect_timeout=4)
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT
                  (SELECT COUNT(*) FROM dishes_day WHERE date = CURRENT_DATE AND user_email <> 'test@test.com'),
                  (SELECT COUNT(*) FROM dishes_day WHERE date = CURRENT_DATE - 1 AND user_email <> 'test@test.com'),
                  (SELECT COUNT(*) FROM dishes_day WHERE date = CURRENT_DATE AND user_email LIKE %s),
                  (SELECT COUNT(*) FROM dishes_day WHERE date = CURRENT_DATE - 1 AND user_email LIKE %s),
                  (SELECT COUNT(*) FROM dishes_day WHERE date >= CURRENT_DATE - 6 AND user_email <> 'test@test.com'),
                  (SELECT COUNT(*) FROM dishes_day WHERE date >= CURRENT_DATE - 13 AND date < CURRENT_DATE - 6 AND user_email <> 'test@test.com'),
                  (SELECT COUNT(*) FROM public."user" WHERE register_date::date = CURRENT_DATE AND email <> 'test@test.com' AND email NOT LIKE %s),
                  (SELECT COUNT(*) FROM public."user" WHERE register_date::date = CURRENT_DATE - 1 AND email <> 'test@test.com' AND email NOT LIKE %s),
                  (SELECT COUNT(*) FROM public."user" WHERE register_date::date = CURRENT_DATE AND email LIKE %s),
                  (SELECT COUNT(*) FROM public."user" WHERE register_date::date = CURRENT_DATE - 1 AND email LIKE %s),
                  (SELECT COUNT(*) FROM public."user" WHERE register_date::date >= CURRENT_DATE - 6 AND email <> 'test@test.com'),
                  (SELECT COUNT(*) FROM public."user" WHERE register_date::date >= CURRENT_DATE - 13 AND register_date::date < CURRENT_DATE - 6 AND email <> 'test@test.com')
                """,
                (anon, anon, anon, anon, anon, anon),
            )
            row = cur.fetchone()
            return {k: int(row[i]) for i, k in enumerate(_EATER_KEYS)}
        finally:
            conn.close()
    except Exception:
        return empty


def google_times():
    """ICMP ping to google.com and how long a DNS lookup of that name takes."""
    dns_ms = None
    t0 = time.monotonic()
    try:
        socket.getaddrinfo("google.com", 443, type=socket.SOCK_STREAM)
        dns_ms = int((time.monotonic() - t0) * 1000)
    except Exception:
        dns_ms = None
    ping = None
    try:
        import re
        import subprocess
        r = subprocess.run(["ping", "-c", "1", "-W", "2", "google.com"], capture_output=True, text=True, timeout=4)
        m = re.search(r"time[=<]([0-9.]+)", r.stdout or "")
        if m:
            ping = float(m.group(1))
    except Exception:
        ping = None
    return ping, dns_ms


def tcp_ms(host, port, timeout=1):
    """Same reachability test Backepr uses: a short TCP connect, not ICMP."""
    t0 = time.monotonic()
    try:
        socket.create_connection((host, port), timeout).close()
        return int((time.monotonic() - t0) * 1000), True
    except Exception:
        return None, False


def should_gpu_on(now=None):
    now = now or datetime.now(ZoneInfo("Europe/London"))
    return 8 <= now.hour < 23


def throttled_flags(raw):
    try:
        n = int(str(raw), 16) if str(raw).startswith("0x") or any(c in str(raw).lower() for c in "abcdef") else int(str(raw))
    except (TypeError, ValueError):
        return False, False
    # bit 0 undervoltage now, bit 16 undervoltage since boot
    return bool(n & 1), bool(n & (1 << 16))


def assemble():
    ready = k8s_ready()
    rac = node_metrics("racoon", (ready.get("racoon") or {}).get("ip"))
    wrk = node_metrics("racoon-worker", (ready.get("racoon-worker") or {}).get("ip"))
    gpu_m = node_metrics("racoon-gpu", (ready.get("racoon-gpu") or {}).get("ip"))
    nodes, dash, state = backepr()
    for key, src in (("racoon", rac), ("racoon-worker", wrk), ("racoon-gpu", gpu_m)):
        info = ready.get(key) or {}
        if "ready" in info:
            src["k8s"] = bool(info["ready"])
        src["ready"] = info.get("ready", src.get("ready", True))
        if info.get("pressure"):
            src["pressure"] = True
        b = nodes.get(key) or {}
        if b and not b.get("reachable", True):
            src["ready"] = False
    gpu_node = nodes.get("racoon-gpu") or {}
    on = bool(gpu_node.get("reachable")) and bool(gpu_node.get("ssh_reachable", True))
    if not gpu_node:
        on = bool(gpu_m.get("cpu") is not None or vllm_up())
    claw_lines, claw_ok = [], None
    gpu_temp = gpu_m.get("temp") if on else None
    gpu_watts = None
    gpu_load = vram_free = vram_total = None
    if on:
        claw_lines, claw_ok, extra = openclaw_report()
        if extra.get("temp") is not None:
            gpu_temp = extra["temp"]
        gpu_watts = extra.get("watts")
        gpu_load = extra.get("load")
        vram_free = extra.get("vram_free_mb")
        vram_total = extra.get("vram_total_mb")
    cpu_temp = proxmox_cpu_c() if on else None
    notes = _notes()
    spark = list(notes.get("worker") or [])
    if wrk.get("free_gb") is not None:
        spark = (spark + [round(wrk["free_gb"], 2)])[-16:]
        notes["worker"] = spark
    wrk["spark"] = spark
    should = should_gpu_on()
    vllm = vllm_up() if on else False
    since = notes.get("vllm_down_since")
    now_ts = time.time()
    if on and should and not vllm:
        if not since:
            since = now_ts
        notes["vllm_down_since"] = since
        vllm_late = now_ts - float(since) > 900
    else:
        notes["vllm_down_since"] = None
        vllm_late = False
    pi = pi_health()
    now_t, boot_t = throttled_flags(pi.get("throttled"))
    ram_free = pi.get("ram_free_mb")
    sd_pct = None
    if pi.get("sd_mb") and pi.get("sd_free_mb") is not None:
        sd_pct = 100 * (1 - pi["sd_free_mb"] / pi["sd_mb"])
    cam = pi.get("camera") or {}
    last = (dash.get("last_backup") or {})
    age_d = None
    if last.get("finished_at"):
        try:
            fin = datetime.fromisoformat(last["finished_at"])
            if fin.tzinfo is None:
                fin = fin.replace(tzinfo=timezone.utc)
            age_d = (datetime.now(timezone.utc) - fin).total_seconds() / 86400
        except ValueError:
            age_d = None
    storage = dash.get("storage") or {}
    ping, router = tcp_ms("192.168.0.1", 80)
    _, dns_ok = tcp_ms("192.168.0.91", 53)
    google_ms, dns_ms = google_times()
    _, internet = tcp_ms("1.1.1.1", 443)
    # Backepr storage waits on disks that live on the GPU host. Skip it while that host is off.
    staging = storage_body("staging") if on else {}
    archive = storage_body("archive") if on else {}
    arch_on = bool(archive.get("mounted"))
    arch_free = _gib(archive.get("free_bytes")) if arch_on else None
    arch_pct = archive.get("percent_used") if arch_on else None
    # The archive disk is often unmounted. Keep the last size in the lease notes
    # (same store as the worker spark and the speed test) and show that instead of "idle".
    archive_is_free = False
    if arch_free is not None:
        notes["archive_free_gb"] = arch_free
        if arch_pct is not None:
            notes["archive_used_pct"] = arch_pct
        archive_is_free = True
    elif notes.get("archive_free_gb") is not None:
        arch_free = notes.get("archive_free_gb")
        arch_pct = notes.get("archive_used_pct")
        archive_is_free = True
    else:
        arch_free = notes.get("archive_size_gb")
        if arch_free is None:
            arch_free = _last_archive_repo_gb()
        if arch_free is not None:
            notes["archive_size_gb"] = arch_free
        arch_pct = None
    hole = pihole()
    down_mbps, up_mbps = speedtest(notes)
    _save_notes(notes)
    gpu_root = next((d for d in (gpu_m.get("disks") or []) if d.get("name") == "root"), {})
    out = {
        "nodes": {
            "racoon": rac,
            "worker": wrk,
        },
        "gpu": {
            "on": on,
            "should_on": should_gpu_on(),
            "vllm": vllm,
            "vllm_late": vllm_late,
            "llm_power": llm_power_state(),
            "temp": gpu_temp,
            "cpu": gpu_m.get("cpu"),
            "ram_pct": gpu_m.get("ram_pct"),
            "free_gb": gpu_m.get("free_gb"),
            "cpu_temp": cpu_temp,
            "watts": gpu_watts,
            "load": gpu_load,
            "vram_free_mb": vram_free,
            "vram_total_mb": vram_total,
            "root_pct": gpu_root.get("pct"),
            "root_free_gb": gpu_root.get("free_gb"),
            "staging_used_pct": staging.get("percent_used") if staging.get("mounted") else None,
            "staging_free_gb": _gib(staging.get("free_bytes")) if staging.get("mounted") else None,
            "staging_mounted": bool(staging.get("mounted")),
            "k8s": gpu_m.get("k8s"),
            "claw_ok": claw_ok,
            "claw_lines": claw_lines,
            "off_since": None if on else "schedule",
        },
        "pi": {
            "temp": pi.get("temp_c"),
            "sensor": _room(pi.get("sensor")),
            "ram_free": ram_free,
            "sd_pct": sd_pct,
            "throttled_now": now_t,
            "throttled_boot": boot_t,
            "wifi": pi.get("wifi_rssi"),
            "cpu": pi.get("cpu"),
            "ram_mb": pi.get("ram_mb"),
            "sd_free_mb": pi.get("sd_free_mb"),
        },
        "eater": eater(),
        "backup": {
            "last_ok": (last.get("status") == "success") if last else True,
            "overdue": age_d is not None and age_d > 8,
            "partial": last.get("status") not in (None, "success", "running"),
            "capacity_bad": storage.get("capacity_ok") is False,
            "smart_bad": smart_bad(),
            "running": (bool(state.get("backup_running")) and not _backup_stuck(last, state)),
            "stuck": _backup_stuck(last, state),
            "archive_only": _archive_only(last),
            "esp_down": (state.get("esp") or {}).get("reachable") is False,
            "esp_rssi": (state.get("esp") or {}).get("wifi_rssi"),
            "gpu_on": on,
            "age_d": age_d,
            "next": _short(dash.get("tiers")),
            "archive": "ok" if storage.get("capacity_ok", True) else "low",
            "staging_free_gb": _gib(staging.get("free_bytes")) if staging.get("mounted") else None,
            "staging_used_pct": staging.get("percent_used") if staging.get("mounted") else None,
            "staging_mounted": bool(staging.get("mounted")),
            "archive_free_gb": arch_free,
            "archive_used_pct": arch_pct,
            "archive_mounted": arch_on,
            "archive_is_free": archive_is_free,
        },
        "net": {
            "router": router,
            "dns": dns_ok,
            "loss": 0 if router else 100,
            "ping_ms": ping,
            "google_ms": google_ms,
            "dns_ms": dns_ms,
            "rssi": pi.get("wifi_rssi"),
            "pihole": hole.get("up"),
            "pihole_blocked": hole.get("blocked"),
            "down": _mbps(down_mbps),
            "up": _mbps(up_mbps),
            "internet": internet,
        },
        "camera": {
            "recording": bool(cam.get("recording")),
            "elapsed_s": cam.get("elapsed_s") or 0,
            "file": cam.get("file"),
            "mode": cam.get("mode") or "",
            "sd": (str(pi.get("sd_free_mb")) + "M") if pi.get("sd_free_mb") is not None else None,
        },
        "weather": weather(),
    }
    try:
        from os_switch import snapshot
        info = snapshot(on)
        out["gpu"].update(info)
        if info.get("os") == "windows":
            out["gpu"].update(windows_nvidia())
    except Exception as exc:
        print("os snapshot failed", type(exc).__name__)
    return out


def _last_archive_repo_gb():
    """Last restic archive size from Backepr's run log, when the 12 TB disk is off."""
    path = os.environ.get("BACKEPR_RUNS", "/var/lib/backepr/history/runs.jsonl")
    if not os.path.isfile(path):
        return None
    last = None
    try:
        import json
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    last = json.loads(line)
    except (OSError, ValueError):
        return None
    size = (last or {}).get("archive_repo_size")
    if not size:
        return None
    return float(size) / (1024 ** 3)


def storage_body(kind):
    try:
        return httpx.get(BACKEPR + "/api/dashboard/storage/" + kind, timeout=8).json()
    except Exception:
        return {}


def pihole():
    try:
        r = httpx.get("http://192.168.0.92/api/stats/summary", timeout=3)
        if r.status_code != 200:
            return {"up": False, "blocked": None}
        q = (r.json().get("queries") or {})
        return {"up": True, "blocked": q.get("percent_blocked")}
    except Exception:
        return {"up": False, "blocked": None}


_speed_mu = threading.Lock()
_speed = {"down": None, "up": None, "at": 0.0, "loaded": False, "running": False}


def speedtest(notes):
    """Return the last speed-test result. A new test runs in the background every 5 minutes."""
    _speed_load(notes)
    _speed_kick()
    with _speed_mu:
        down, up, at = _speed["down"], _speed["up"], _speed["at"]
    if down is not None:
        notes["speed_down"] = down
        notes["speed_up"] = up
        notes["speed_at"] = at
    return down, up


def _speed_load(notes):
    with _speed_mu:
        if _speed["loaded"]:
            return
        _speed["loaded"] = True
        if notes.get("speed_down") is None:
            return
        _speed["down"] = notes.get("speed_down")
        _speed["up"] = notes.get("speed_up")
        try:
            _speed["at"] = float(notes.get("speed_at") or 0)
        except (TypeError, ValueError):
            _speed["at"] = 0.0


def _speed_kick():
    with _speed_mu:
        if _speed["running"]:
            return
        if _speed["down"] is not None and time.time() - _speed["at"] < 300:
            return
        _speed["running"] = True
    threading.Thread(target=_speed_worker, daemon=True).start()


def _speed_worker():
    down, up = _measure_down(), _measure_up()
    with _speed_mu:
        if down is not None:
            _speed["down"] = down
        if up is not None:
            _speed["up"] = up
        if down is not None or up is not None:
            _speed["at"] = time.time()
        _speed["running"] = False


def _measure_down():
    n = 4_000_000
    try:
        t0 = time.monotonic()
        r = httpx.get(f"https://speed.cloudflare.com/__down?bytes={n}", timeout=12)
        r.raise_for_status()
        dt = time.monotonic() - t0
        if dt <= 0:
            return None
        return (len(r.content) * 8) / dt / 1_000_000
    except Exception:
        return None


def _measure_up():
    payload = b"0" * 1_000_000
    try:
        t0 = time.monotonic()
        r = httpx.post("https://speed.cloudflare.com/__up", content=payload, timeout=12)
        r.raise_for_status()
        dt = time.monotonic() - t0
        if dt <= 0:
            return None
        return (len(payload) * 8) / dt / 1_000_000
    except Exception:
        return None


def _mbps(v):
    if v is None:
        return "--"
    if v >= 10:
        return f"{v:.0f} Mb/s"
    return f"{v:.1f} Mb/s"


def cpu_busy(total, idle, notes, key="pi_cpu"):
    if total is None or idle is None:
        return None
    prev = notes.get(key)
    notes[key] = [total, idle]
    if not prev or len(prev) != 2:
        return None
    dt = total - prev[0]
    di = idle - prev[1]
    if dt <= 0:
        return None
    return 100 * (1 - di / dt)


def _gib(n):
    if not n:
        return None
    return n / (1024 ** 3)


def _short(tiers):
    if not tiers:
        return ""
    for t in tiers:
        if t.get("name") == "staging" and t.get("next_run"):
            return "next " + t["next_run"][5:16].replace("T", " ")
    return ""


def proxmox_cpu_c():
    """Package temperature of the Proxmox host. The GPU VM has no coretemp sensor."""
    key = _gpu_key()
    if not key:
        return None
    script = (
        "import os\n"
        "base='/sys/class/hwmon'\n"
        "for name in os.listdir(base):\n"
        " p=os.path.join(base, name)\n"
        " try:\n"
        "  if open(os.path.join(p,'name')).read().strip()!='coretemp':\n"
        "   continue\n"
        "  print(int(open(os.path.join(p,'temp1_input')).read())/1000)\n"
        "  break\n"
        " except Exception:\n"
        "  pass\n"
    )
    import subprocess
    try:
        r = subprocess.run(
            ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
             "-o", "UserKnownHostsFile=/tmp/known_hosts", "-o", "ConnectTimeout=5",
             "root@192.168.0.12", "python3", "-"],
            input=script, capture_output=True, text=True, timeout=8,
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None
    try:
        return float((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


_wx_mu = threading.Lock()
_wx = {"data": None, "at": 0.0}


def _room(raw):
    """BME680 sample from the Pi /health body. None when the chip is absent."""
    if not isinstance(raw, dict) or raw.get("temp_c") is None:
        return None
    out = {"temp": raw.get("temp_c"), "hum": raw.get("humidity"), "press": raw.get("pressure_hpa")}
    if raw.get("gas_ohm") is not None:
        out["gas"] = raw.get("gas_ohm")
    return out


def weather():
    """London temperature, humidity, and pressure. Cached 15 minutes."""
    now = time.time()
    with _wx_mu:
        if _wx["data"] and now - _wx["at"] < 900:
            return _wx["data"]
    try:
        r = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": 51.5072,
                "longitude": -0.1276,
                "current": "temperature_2m,relative_humidity_2m,surface_pressure,weather_code",
                "timezone": "Europe/London",
            },
            timeout=8,
        )
        r.raise_for_status()
        cur = r.json()["current"]
        data = {
            "temp": float(cur["temperature_2m"]),
            "hum": float(cur["relative_humidity_2m"]),
            "press": float(cur["surface_pressure"]),
            "code": cur.get("weather_code"),
        }
    except Exception:
        with _wx_mu:
            return _wx["data"]
    with _wx_mu:
        _wx["data"] = data
        _wx["at"] = now
    return data


def smart_bad():
    try:
        rows = httpx.get(BACKEPR + "/api/health/smart", timeout=8).json()
    except Exception:
        return False
    if not isinstance(rows, list):
        return False
    return any(isinstance(row, dict) and row.get("healthy") is False for row in rows)


def _notes():
    try:
        from lease import load_notes
        return load_notes()
    except Exception:
        return {}


def _save_notes(data):
    try:
        from lease import save_notes
        save_notes(data)
    except Exception:
        pass


def _known_hosts():
    vault = "/vault/secrets/known_hosts"
    if os.path.isfile(vault) and os.path.getsize(vault) > 0:
        return vault, "yes"
    return "/tmp/known_hosts", "no"


def _host_alias(target, known_path):
    """Proxmox and Windows share 192.168.0.12. The alias picks the right host key."""
    if not target or not known_path or not os.path.isfile(known_path):
        return None
    if target.startswith("singu@"):
        name = "windows.gpu"
    elif "192.168.0.12" in target:
        name = "proxmox.gpu"
    else:
        return None
    try:
        text = open(known_path, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    if name not in text:
        return None
    return name


def ssh_run(target, cmd, timeout=20):
    """One SSH command. Vault known_hosts turns strict checking on. Missing key returns None."""
    key = _gpu_key()
    if not key or not target:
        return None
    known, strict = _known_hosts()
    argv = ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=" + strict,
            "-o", "UserKnownHostsFile=" + known, "-o", "ConnectTimeout=5"]
    alias = _host_alias(target, known)
    if alias:
        argv.extend(["-o", "HostKeyAlias=" + alias])
    argv.extend([target, cmd])
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None


def windows_nvidia():
    """GPU temp and VRAM from Windows. Empty when that host is not configured or down."""
    target = os.environ.get("GPU_WINDOWS_SSH", "")
    if not target:
        return {}
    result = ssh_run(
        target,
        "nvidia-smi --query-gpu=temperature.gpu,utilization.gpu,power.draw,memory.free,memory.total --format=csv,noheader,nounits",
        timeout=15,
    )
    if result is None or result.returncode != 0:
        return {}
    bits = [part.strip() for part in (result.stdout or "").split(",") if part.strip()]

    def num(index):
        try:
            return float(bits[index])
        except (IndexError, ValueError):
            return None

    temp = num(0)
    load = num(1)
    watts = num(2)
    free_mb = num(3)
    total_mb = num(4)
    out = {}
    if temp is not None:
        out["temp"] = temp
    if load is not None:
        out["load"] = load
    if watts is not None:
        out["watts"] = watts
    if free_mb is not None:
        out["vram_free_mb"] = free_mb
    if total_mb is not None:
        out["vram_total_mb"] = total_mb
    return out


def _gpu_key():
    vault = "/vault/secrets/ssh_key"
    if os.path.isfile(vault) and os.path.getsize(vault) > 0:
        return vault
    path = os.environ.get("GPU_SSH_KEY", "/tmp/gpu_ssh_key")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    if not os.path.exists(token_path):
        return None
    try:
        import base64
        token = open(token_path).read()
        r = httpx.get(
            "https://kubernetes.default.svc/api/v1/namespaces/backepr/secrets/backepr-secrets",
            headers={"Authorization": "Bearer " + token},
            verify="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            timeout=4,
        )
        r.raise_for_status()
        raw = r.json()["data"].get("SSH_PRIVATE_KEY")
        if not raw:
            return None
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(base64.b64decode(raw))
        os.chmod(path, 0o600)
        return path
    except Exception:
        return None


def openclaw_report():
    """SSH with Backepr's key. OpenClaw is a warning. nvidia-smi supplies GPU temp and watts."""
    from checks import claw_lines
    key = _gpu_key()
    if not key:
        return ["openclaw: no ssh key"], False, {}
    r = ssh_run(
        "dante@192.168.1.5",
        "openclaw health --json; echo '---SPLIT---'; openclaw status --json; echo '---SPLIT---'; nvidia-smi --query-gpu=temperature.gpu,power.draw,utilization.gpu,memory.free,memory.total --format=csv,noheader,nounits",
        timeout=20,
    )
    if r is None:
        return ["openclaw: ssh failed"], False, {}
    if r.returncode != 0:
        return ["openclaw: ssh failed"], False, {}
    import json
    parts = (r.stdout or "").split("---SPLIT---")
    health = status = None
    try:
        health = json.loads(parts[0])
    except Exception:
        health = None
    if len(parts) > 1:
        try:
            status = json.loads(parts[1])
        except Exception:
            status = None
    extra = {}
    if len(parts) > 2:
        bits = [b.strip().split()[0] for b in parts[2].strip().split(",") if b.strip()]

        def _num(i):
            try:
                return float(bits[i])
            except (IndexError, ValueError):
                return None

        extra["temp"] = _num(0)
        extra["watts"] = _num(1)
        extra["load"] = _num(2)
        extra["vram_free_mb"] = _num(3)
        extra["vram_total_mb"] = _num(4)
    lines, ok = claw_lines(health, status)
    return lines, ok, extra


PI_RECORD = os.environ.get("PI_RECORD_URL", "http://192.168.0.89:8080/record")


def remember_pi_camera(status):
    if not isinstance(status, dict):
        return
    with _pi_mu:
        body = _pi.get("body")
        if not body:
            return
        body = dict(body)
        cam = dict(body.get("camera") or {})
        cam.update({
            "recording": bool(status.get("recording")),
            "elapsed_s": status.get("elapsed_s") or 0,
            "mode": status.get("mode") or "",
            "file": status.get("file"),
            "error": status.get("error"),
        })
        body["camera"] = cam
        _pi["body"] = body


def pi_record(action, snap):
    """Audio is mic only. Records is mic plus the picture. The same button stops it."""
    mode = ""
    for t in (snap or {}).get("tiles") or []:
        if t.get("id") != "camera":
            continue
        cam = t.get("camera") or {}
        if cam.get("recording"):
            mode = cam.get("mode") or "av"
    if action == "cam_audio":
        on, kind = ("0", "") if mode == "audio" else ("1", "audio")
    elif action == "cam_records":
        on, kind = ("0", "") if mode == "av" else ("1", "av")
    else:
        return None
    url = PI_RECORD + "?on=" + on
    if kind:
        url += "&kind=" + kind
    r = httpx.get(url, timeout=12)
    r.raise_for_status()
    status = r.json()
    remember_pi_camera(status)
    return status


def fire(action):
    path = {"wake": "/api/actions/wol", "backup": "/api/actions/sync"}.get(action)
    if not path:
        return False
    # WoL blocks inside Backepr until the host boots. The caller already runs this in a thread.
    timeout = 600 if action == "wake" else 30
    try:
        httpx.post(BACKEPR + path, timeout=timeout)
        return True
    except Exception:
        return True
