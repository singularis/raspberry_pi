"""Classify fetched facts. No network in this module."""

import copy

from model import tile, worst


def node_state(ready, cpu, ram_pct, disk_pct, temp, free_gb=None, pressure=False, majfault=False):
    if ready is False:
        return "crit"
    if all(v is None for v in (cpu, ram_pct, disk_pct, temp, free_gb)):
        return "stale"
    states = []
    if disk_pct is not None and disk_pct > 95:
        states.append("crit")
    elif disk_pct is not None and disk_pct > 85:
        states.append("warn")
    if free_gb is not None and free_gb < 0.7:
        states.append("crit")
    elif free_gb is not None and free_gb < 1.0:
        states.append("warn")
    if ram_pct is not None and ram_pct > 90 and free_gb is None:
        states.append("warn")
    if cpu is not None and cpu > 85:
        states.append("warn")
    if temp is not None and temp > 85:
        states.append("warn")
    if pressure or majfault:
        states.append("warn")
    return worst("ok", *states)


def gpu_state(on, should_on, vllm_ready, vllm_late, claw_ok, temp, llm_power=""):
    if not on:
        return "off"
    # Idle sleep is intentional. Do not paint the tile red.
    if llm_power in ("off", "starting"):
        return "ok"
    states = ["ok"]
    if should_on and not vllm_ready and vllm_late:
        states.append("crit")
    if temp is not None and temp > 83:
        states.append("warn")
    if claw_ok is False:
        states.append("warn")
    return worst(*states)


def pi_state(temp, ram_used_pct, sd_pct, throttled_now, throttled_boot):
    if temp is None and ram_used_pct is None and sd_pct is None and not throttled_now and not throttled_boot:
        return "stale"
    states = ["ok"]
    if throttled_now or (sd_pct is not None and sd_pct > 95) or (ram_used_pct is not None and ram_used_pct >= 70):
        states.append("crit")
    if throttled_boot or (temp is not None and temp > 70) or (sd_pct is not None and 85 < (sd_pct or 0) <= 95):
        states.append("warn")
    return worst(*states)


def eater_state(prod_ok, health_ok):
    """Tile color follows prod only. Dev is a row, not a color."""
    if not prod_ok or not health_ok:
        return "crit"
    return "ok"


def backup_state(last_ok, overdue, partial, capacity_bad, smart_bad, running, esp_down=False, archive_only=False, stuck=False):
    if stuck:
        running = False
    if esp_down:
        return "crit"
    if running:
        return "busy"
    if archive_only:
        last_ok = True
        partial = True
    if not last_ok or smart_bad:
        return "crit"
    if overdue or partial or capacity_bad:
        return "warn"
    return "ok"


def net_state(router_up, dns_up, loss, ping_ms, dns_ms, rssi, internet=True):
    if not router_up or not dns_up or not internet:
        return "crit"
    states = ["ok"]
    if (loss is not None and loss > 2) or (ping_ms is not None and ping_ms > 80) or (dns_ms is not None and dns_ms > 200) or (rssi is not None and rssi < -75):
        states.append("warn")
    return worst(*states)


def claw_lines(health, status):
    """Map openclaw health --json and status --json. Never a crit by itself."""
    lines = []
    if not health:
        return ["openclaw: no report"], False
    ok = bool(health.get("ok"))
    plugins = (health.get("plugins") or {}).get("errors") or []
    tg = ((health.get("channels") or {}).get("telegram") or {})
    lines.append("gateway " + ("ok" if ok else "not ok"))
    if plugins:
        lines.append("plugin errors " + str(len(plugins)))
    if tg:
        lines.append("telegram " + ("up" if tg.get("connected") else "down"))
    tasks = (status or {}).get("tasks") or {}
    if tasks:
        lines.append("tasks fail " + str(tasks.get("failures") or 0))
    audit = (status or {}).get("taskAudit") or {}
    if audit.get("errors"):
        lines.append("audit errors " + str(audit.get("errors")))
    good = ok and not plugins and (not tg or tg.get("connected")) and not (tasks.get("failures") or 0) and not audit.get("errors")
    return lines[:4], good


def build(facts):
    n = facts.get("nodes") or {}
    rac = n.get("racoon") or {}
    wrk = n.get("worker") or {}
    gpu = facts.get("gpu") or {}
    pi = facts.get("pi") or {}
    eat = facts.get("eater") or {}
    bak = facts.get("backup") or {}
    net = facts.get("net") or {}
    cam = facts.get("camera") or {}

    tiles = [
        tile(
            "racoon", "RACOON",
            node_state(rac.get("ready", True), rac.get("cpu"), rac.get("ram_pct"), rac.get("disk_pct"), rac.get("temp")),
            big=_pct(rac.get("cpu"), "cpu"),
            cap="cpu",
            l2="ram " + _pct(rac.get("ram_pct"), ""),
            l3=_temp(rac.get("temp")),
            pages=_node_rows(rac, ["root", "other_ssd", "other_hdd"]),
        ),
        tile(
            "worker", "WORKER",
            node_state(wrk.get("ready", True), wrk.get("cpu"), None, wrk.get("disk_pct"), wrk.get("temp"), wrk.get("free_gb"), wrk.get("pressure"), wrk.get("majfault")),
            big=_amt(wrk.get("free_gb")),
            cap="ram free",
            l2="cpu " + _pct(wrk.get("cpu"), ""),
            l3=_temp(wrk.get("temp")),
            spark=wrk.get("spark") or [],
            pages=_node_rows(wrk, ["root"]),
        ),
        _gpu_tile(gpu),
        _pi_tile(pi),
        _eater_tile(eat),
        _backup_tile(bak),
        tile(
            "network", "NETWORK",
            net_state(net.get("router", True), net.get("dns", True), net.get("loss"), net.get("ping_ms"), net.get("dns_ms"), net.get("rssi"), net.get("internet", True)),
            big=_ms(net.get("google_ms")),
            l2="dns " + _ms(net.get("dns_ms")),
            l3=("block " + _pct(net.get("pihole_blocked"), "")) if net.get("pihole") else "pihole off",
            pages=[{"rows": [
                _row("ping", _ms(net.get("google_ms")), _lvl_high(net.get("google_ms"), 80, 200)),
                _row("dns", _ms(net.get("dns_ms")), _lvl_high(net.get("dns_ms"), 80, 200)),
                _row("pihole", "on" if net.get("pihole") else "off", "ok" if net.get("pihole") else "crit"),
                _row("block", _pct(net.get("pihole_blocked"), "") if net.get("pihole") else "--", "ok" if net.get("pihole") else "crit"),
                _row("down", net.get("down") or "--", "ok"),
                _row("up", net.get("up") or "--", "ok"),
            ]}],
        ),
        _camera_tile(cam),
    ]
    return tiles


def _gpu_tile(gpu):
    on = bool(gpu.get("on"))
    should = bool(gpu.get("should_on"))
    claw_ok = gpu.get("claw_ok")
    os_name = gpu.get("os") or ("linux" if on else "off")
    phase = gpu.get("os_phase") or ""
    err = gpu.get("os_error") or ""
    # Linux is answering. A leftover power-off flag must not paint the tile off.
    if phase == "poweroff" and (os_name == "linux" or gpu.get("os_metrics")):
        phase = ""
        if os_name == "switching":
            os_name = "linux"
    # A temperature on screen means that OS answered. A leftover "no reply"
    # must not leave the tile gray while the number is live.
    if err == "no reply" and gpu.get("temp") is not None and os_name in ("linux", "windows", "proxmox"):
        err = ""
    show = os_name == "linux" or (os_name == "switching" and gpu.get("os_metrics")) or (not gpu.get("os") and on)
    watts = gpu.get("watts")
    watt_s = "" if watts is None else " " + str(int(round(watts))) + "W"
    power = gpu.get("llm_power") or ""
    if power == "off":
        vllm_bit = "LLM off"
    elif power == "starting":
        vllm_bit = "LLM starting"
    else:
        vllm_bit = "vllm " + ("up" if gpu.get("vllm") else "down")
    if os_name == "windows":
        # The os row already says windows. The tile shows the temperature once.
        big = _temp(gpu.get("temp")) if gpu.get("temp") is not None else "WIN"
        l2 = (str(int(round(gpu.get("watts")))) + "W") if gpu.get("watts") is not None else ""
    elif phase == "poweroff" or os_name == "off":
        big, l2 = "OFF", ""
    elif os_name == "switching" or phase in ("draining", "rebooting", "starting", "retry", "waking"):
        big, l2 = "...", (err or phase or "switching")[:16]
    elif not show:
        big, l2 = "OFF", "since " + (gpu.get("off_since") or "--")
    else:
        big, l2 = _temp(gpu.get("temp")), vllm_bit + watt_s
    if err == "no reply" and gpu.get("temp") is None:
        big, l2 = "OFF", ""
    if show:
        node = {
            "cpu": gpu.get("cpu"),
            "ram_pct": gpu.get("ram_pct"),
            "free_gb": gpu.get("free_gb"),
            "temp": gpu.get("cpu_temp"),
            "k8s": gpu.get("k8s"),
        }
        vram = _vram_row(gpu)
        vram[0] = "gpu vram"
        staging = _disk_row("staging", gpu.get("staging_used_pct"), gpu.get("staging_free_gb")) if gpu.get("staging_mounted") else _row("staging free", "off", "off")
        rest = [
            _cpu_row(node.get("cpu")),
            _ram_row(node),
            _gpu_load_row(gpu.get("load")),
            staging,
            _temp_row("cpu temp", node.get("temp"), 75, 85),
            _k8s_row(node),
        ]
        head = [
            _temp_row("gpu temp", gpu.get("temp"), 83, 90),
            vram,
            _disk_row("root", gpu.get("root_pct"), gpu.get("root_free_gb")),
        ]
        states = [row[2] for row in head + rest if row[2] in ("ok", "warn", "crit")]
        if claw_ok is False:
            states.append("warn")
        if should and not gpu.get("vllm") and gpu.get("vllm_late") and power not in ("off", "starting"):
            states.append("crit")
        health = worst(*states) if states else "ok"
    else:
        rest = _off("cpu", "ram free", "gpu", "staging free", "cpu temp", "k8s")
        if os_name == "windows" and gpu.get("temp") is not None:
            vram = _vram_row(gpu)
            vram[0] = "gpu vram"
            if gpu.get("vram_free_mb") is None:
                vram = _row("gpu vram", "--", "off")
            head = [_temp_row("gpu temp", gpu.get("temp"), 83, 90)]
            if gpu.get("load") is not None:
                head.append(_gpu_load_row(gpu.get("load")))
            head.append(vram)
            states = [row[2] for row in head if row[2] in ("ok", "warn", "crit")]
            health = worst(*states) if states else "off"
        else:
            head = [_row("gpu temp", "--", "off"), _row("gpu vram", "--", "off"), _row("/ free", "--", "off")]
            health = "off"
    mode_text, mode_state = _gpu_mode(os_name, phase, err)
    health_text = {"ok": "ok", "warn": "warn", "crit": "bad", "off": "off"}.get(health, health)
    page1 = head + [_row("os", mode_text, mode_state), _row("health", health_text, health)]
    if health in ("warn", "crit"):
        why = _gpu_warn(head, rest, claw_ok, should, gpu.get("vllm"), gpu.get("vllm_late"), power)
        if why:
            page1.append(_row("warn", why, health))
    pages = [{"rows": page1, "actions": _gpu_actions(os_name, phase, err)}]
    # Linux rows stay off this tile while the box is in Windows.
    if os_name != "windows":
        pages.append({"rows": rest})
        if show and gpu.get("claw_lines"):
            pages.append({"rows": [_row("claw", ln, "warn" if claw_ok is False else "ok") for ln in gpu.get("claw_lines")[:4]]})
    if os_name == "windows":
        l3 = ""
    elif power == "off":
        l3 = "LLM off"
    elif power == "starting":
        l3 = "LLM starting"
    else:
        l3 = "openclaw " + ("ok" if claw_ok else "warn" if claw_ok is False else "--")
    st = health if show or (os_name == "windows" and gpu.get("temp") is not None) else "off"
    if os_name == "switching" and phase != "poweroff":
        st = health if health != "off" else "busy"
    if phase == "poweroff" or os_name == "off" or err == "no reply":
        st = "off"
    # Linux stays green. A healthy Windows tile is blue so the home icon shows the OS.
    # Warn and crit still paint over that.
    if os_name == "windows" and st == "ok":
        st = "busy"
    return tile("gpu", "GPU", st, big, l2=l2, l3=l3, pages=pages, os_name=os_name)


def _gpu_warn(head, rest, claw_ok, should, vllm, vllm_late, power):
    names = [row[0] for row in head + rest if row[2] in ("warn", "crit")]
    if claw_ok is False:
        names.append("claw")
    if should and not vllm and vllm_late and power not in ("off", "starting"):
        names.append("vllm")
    return " ".join(names[:3])


def _gpu_mode(os_name, phase, err):
    if err == "no reply":
        return "no reply", "off"
    if err:
        return err[:16], "crit"
    if phase in ("draining", "rebooting", "starting", "retry", "waking", "poweroff"):
        return phase, "busy"
    if os_name == "switching":
        return "switching", "busy"
    if os_name == "windows":
        return os_name, "busy"
    if os_name in ("linux", "proxmox"):
        return os_name, "ok"
    return "off", "off"


def _gpu_actions(os_name, phase, err=""):
    busy = phase in ("draining", "rebooting", "starting", "retry", "waking", "poweroff") or os_name == "switching"
    no_reply = err == "no reply"
    host_on = os_name in ("linux", "proxmox", "windows", "switching")
    # Power off is a finished screen. Windows and Linux start the box from there.
    boot = os_name == "off" or phase == "poweroff" or no_reply
    if boot:
        busy = False
    why_busy = "busy" if busy else ""

    def one(act_id, label, enabled, why, color, title, body, verb, current=False):
        return {
            "id": act_id,
            "label": label,
            "enabled": enabled,
            "why": why,
            "color": color,
            "current": current,
            "confirm": {"title": title, "body": body, "verb": verb},
        }

    if host_on and phase != "poweroff":
        power = one("gpu_power", "OFF", not busy, why_busy, "red",
                    "Power off GPU?", "Drains the cluster, then shuts the host down.", "Off")
    elif host_on:
        power = one("gpu_power", "OFF", False, "", "grey",
                    "Power off GPU?", "Drains the cluster, then shuts the host down.", "Off")
    else:
        power = one("gpu_power", "ON", not busy, "", "grey",
                    "Power on GPU?", "Wake-on-LAN. Proxmox starts Linux.", "On")
    windows = one(
        "os_windows", "WINDOWS", (not busy) and os_name != "windows",
        why_busy or ("already windows" if os_name == "windows" else ""),
        "blue", "Switch to Windows?", "Drains the cluster and reboots into Windows.", "Windows",
        current=os_name == "windows" and not no_reply,
    )
    linux = one(
        "os_linux", "LINUX", (not busy) and os_name != "linux",
        why_busy or ("already linux" if os_name == "linux" else ""),
        "green", "Switch to Linux?", "Reboots into Proxmox and starts Linux.", "Linux",
        current=os_name == "linux" and not no_reply,
    )
    return [power, windows, linux]


def stamp_gpu(body, phase="starting"):
    """Paint a switch onto the cached screen. The POST returns before any SSH."""
    if not isinstance(body, dict):
        return
    phase = (phase or "starting")[:16]
    tiles = []
    changed = False
    for t in body.get("tiles") or []:
        if t.get("id") != "gpu":
            tiles.append(t)
            continue
        changed = True
        t = copy.deepcopy(t)
        t["state"] = "busy"
        t["big"] = "..."
        t["l2"] = phase
        for page in t.get("pages") or []:
            for row in page.get("rows") or []:
                if not row or row[0] != "os":
                    continue
                row[1] = phase
                if len(row) > 2:
                    row[2] = "busy"
                else:
                    row.append("busy")
            for act in page.get("actions") or []:
                act["enabled"] = False
                act["why"] = "busy"
                act["current"] = False
        tiles.append(t)
    if changed:
        body["tiles"] = tiles


def _pi_tile(pi):
    sd = pi.get("sd_pct")
    free_mb = pi.get("ram_free")
    total_mb = pi.get("ram_mb")
    used = (100 * (1 - free_mb / total_mb)) if free_mb is not None and total_mb else None
    soc = pi.get("temp")
    sensor = pi.get("sensor") or {}
    room = sensor.get("temp")
    st = pi_state(soc, used, sd, pi.get("throttled_now"), pi.get("throttled_boot"))
    power = "bad" if pi.get("throttled_now") or pi.get("throttled_boot") else "ok"
    rows = []
    if room is not None:
        rows.append(_temp_row("soc", soc, 70, 80))
    rows.append(_cpu_row(pi.get("cpu")))
    rows.append(_pi_ram_row(used, free_mb))
    rows.append(_disk_row("sd", pi.get("sd_pct"), (pi.get("sd_free_mb") / 1024) if pi.get("sd_free_mb") is not None else None))
    if room is not None:
        rows.append(_hum_row(sensor.get("hum")))
        rows.append(_row("hPa", _n(None if sensor.get("press") is None else int(round(sensor["press"])))))
        if sensor.get("gas") is not None:
            rows.append(_row("gas", _gas_row(sensor.get("gas"))))
        rows.append(_temp_row("temp", room, 34, 40))
    else:
        rows.append(_temp_row("temp", soc, 70, 80))
    rows.append(_row("power", power, "crit" if power == "bad" else "ok"))
    return tile(
        "pi", "PI", st,
        _temp(soc),
        cap="soc" if room is not None else "cpu temp",
        l2="ram " + (str(pi.get("ram_free")) + "M" if pi.get("ram_free") is not None else "--"),
        l3="power " + power,
        pages=[{"rows": rows}],
    )


def _eater_tile(eat):
    st = eater_state(eat.get("prod_ok", True), eat.get("health_ok", True))
    scans = eat.get("scans_today")
    big = _n(scans)
    return tile(
        "eateria", "EATERIA", st, big,
        cap="scans",
        l3="prod ok" if st == "ok" else "down",
        pages=[{"rows": [
            _cmp("scans", eat.get("scans_today"), eat.get("scans_yday")),
            _cmp("users", eat.get("users_today"), eat.get("users_yday")),
            _cmp("anon", eat.get("anon_today"), eat.get("anon_yday")),
            _cmp("ascans", eat.get("ascans_today"), eat.get("ascans_yday")),
            _cmp("7d scans", eat.get("scans_7d"), eat.get("scans_prev7")),
            _cmp("7d users", eat.get("users_7d"), eat.get("users_prev7")),
            _row("dev", "up" if eat.get("dev_ok") else "down", "ok" if eat.get("dev_ok") else "crit"),
        ]}],
    )


def _backup_tile(bak):
    st = backup_state(
        bak.get("last_ok", True), bak.get("overdue"), bak.get("partial"),
        bak.get("capacity_bad"), bak.get("smart_bad"), bak.get("running"),
        esp_down=bool(bak.get("esp_down")),
        archive_only=bool(bak.get("archive_only")),
        stuck=bool(bak.get("stuck")),
    )
    stag = bak.get("staging_free_gb")
    arch = bak.get("archive_free_gb")
    arch_on = bak.get("archive_mounted")
    big = "RUN" if bak.get("running") and not bak.get("stuck") else (_amt(stag) if stag is not None else _ago(bak.get("age_d")))
    gpu_on = bool(bak.get("gpu_on"))
    actions = [
        {
            "id": "wake",
            "label": "Wake GPU",
            "enabled": not gpu_on,
            "why": "" if not gpu_on else "GPU on",
            "confirm": {"title": "Wake GPU host?", "body": "Boots Proxmox and racoon-gpu", "verb": "Wake"},
        },
        {
            "id": "backup",
            "label": "Run backup",
            "enabled": not bak.get("running"),
            "why": "already running" if bak.get("running") else "",
            "confirm": {"title": "Run backup now?", "body": "Starts the staging sync", "verb": "Run"},
        },
    ]
    if bak.get("running"):
        cap = "running"
    elif arch is not None:
        cap = "arc " + _amt(arch)
    else:
        cap = "arc off"
    if gpu_on and bak.get("staging_mounted"):
        staging_row = _disk_row("staging", bak.get("staging_used_pct"), stag)
    else:
        staging_row = _row("staging free", "off", "off")
    if arch_on:
        archive_row = _disk_row("archive", bak.get("archive_used_pct"), arch)
    elif arch is not None and bak.get("archive_is_free"):
        archive_row = _disk_row("archive", bak.get("archive_used_pct"), arch)
        archive_row[2] = "off"
    elif arch is not None:
        archive_row = _row("archive", _amt(arch), "off")
    else:
        archive_row = _row("archive", "--", "off")
    pages = [{"rows": [
        staging_row,
        archive_row,
        _row("ESP", ("down" if bak.get("esp_down") else ("up " + str(bak.get("esp_rssi")) + "dBm" if bak.get("esp_rssi") is not None else "up")), "crit" if bak.get("esp_down") else "ok"),
        _row("last", _ago(bak.get("age_d")), "ok" if bak.get("last_ok", True) or bak.get("archive_only") else "crit"),
    ], "actions": actions}]
    return tile("backup", "BACKUP", st, big, cap=cap, l2=bak.get("next") or "", l3="archive " + (bak.get("archive") or "--"), pages=pages)


def _cam_actions(rec, mode):
    audio_on = rec and mode == "audio"
    av_on = rec and mode == "av"
    return [
        {
            "id": "cam_audio",
            "label": "Stop audio" if audio_on else "Audio",
            "enabled": True,
            "color": "red" if audio_on else "green",
            "hint": "Stops the clip." if audio_on else "Mic only. The picture stays on.",
        },
        {
            "id": "cam_records",
            "label": "Stop records" if av_on else "Records",
            "enabled": True,
            "color": "red" if av_on else "green",
            "hint": "Stops the clip." if av_on else "Mic and picture. The live picture pauses.",
        },
    ]


def _camera_tile(cam):
    rec = bool(cam.get("recording"))
    mode = cam.get("mode") or ""
    big = "ready"
    if rec and mode == "audio":
        big = "AUD"
    elif rec:
        big = "REC"
    return tile(
        "camera", "CAMERA",
        "crit" if rec else "idle",
        big,
        cap=("elapsed " + str(cam.get("elapsed_s") or 0) + "s") if rec else "SD " + (cam.get("sd") or "--"),
        l2=cam.get("file") or "",
        l3="",
        screen="camera",
        pages=[{"rows": [], "actions": _cam_actions(rec, mode)}],
        camera={
            "recording": rec,
            "elapsed_s": cam.get("elapsed_s") or 0,
            "max_s": 1800,
            "phase": "recording" if rec else "idle",
            "mode": mode,
        },
    )


def stamp_camera(body, status):
    """Patch the cached view after a record button, before the next health poll."""
    if not body or not isinstance(status, dict):
        return
    rec = bool(status.get("recording"))
    mode = status.get("mode") or ""
    elapsed = status.get("elapsed_s") or 0
    for t in body.get("tiles") or []:
        if t.get("id") != "camera":
            continue
        t["camera"] = {
            "recording": rec,
            "elapsed_s": elapsed,
            "max_s": 1800,
            "phase": "recording" if rec else "idle",
            "mode": mode,
        }
        t["state"] = "crit" if rec else "idle"
        t["big"] = "AUD" if rec and mode == "audio" else ("REC" if rec else "ready")
        t["l2"] = status.get("file") or ""
        if rec:
            t["cap"] = "elapsed " + str(elapsed) + "s"
        pages = t.get("pages") or [{}]
        pages[0]["actions"] = _cam_actions(rec, mode)
        t["pages"] = pages
        return


def _lvl_high(v, warn, crit):
    if v is None:
        return "stale"
    if v >= crit:
        return "crit"
    if v >= warn:
        return "warn"
    return "ok"


def _lvl_low(v, warn, crit):
    if v is None:
        return "stale"
    if v <= crit:
        return "crit"
    if v <= warn:
        return "warn"
    return "ok"


def _row(label, value, state="ok"):
    return [label, value, state]


def _off(*labels):
    return [_row(label, "off", "off") for label in labels]


def _cpu_row(pct):
    return _row("cpu", _pct(pct, ""), _lvl_high(pct, 75, 90))


def _ram_row(node):
    used = node.get("ram_pct")
    free_pct = (100 - used) if used is not None else None
    free_gb = node.get("free_gb")
    if free_pct is None and free_gb is None:
        text, st = "--", "stale"
    else:
        text = _free_text(free_pct, free_gb)
        st = _lvl_low(free_gb, 1.0, 0.7) if free_gb is not None and free_gb < 2 else _lvl_low(free_pct, 20, 10)
    return _row("ram free", text, st)


def _pi_ram_row(used_pct, free_mb):
    free_gb = (free_mb / 1024) if free_mb is not None else None
    free_pct = (100 - used_pct) if used_pct is not None else None
    if free_pct is None and free_gb is None:
        return _row("ram free", "--", "stale")
    st = "crit" if used_pct is not None and used_pct >= 70 else "ok"
    return _row("ram free", _free_text(free_pct, free_gb), st)


def _gpu_load_row(pct):
    return _row("gpu", _pct(pct, ""), "ok" if pct is not None else "stale")


def _vram_row(gpu):
    free = gpu.get("vram_free_mb")
    total = gpu.get("vram_total_mb")
    if free is None:
        return _row("gpu ram", "--", "stale")
    free_gb = free / 1024
    pct = (100 * free / total) if total else None
    return _row("gpu ram", _free_text(pct, free_gb), "ok")


def _k8s_row(node):
    v = node.get("k8s")
    if v is True:
        return _row("k8s", "up", "ok")
    if v is False:
        return _row("k8s", "down", "crit")
    return _row("k8s", "--", "stale")


def _count_state(v):
    if v is None:
        return "stale"
    if v >= 1:
        return "ok"
    return "stale"


def _cmp(label, today, prev):
    return [label, _n(today), _count_state(today), _n(prev), _count_state(prev)]


def _temp_row(label, celsius, warn, crit):
    return _row(label, _temp(celsius), _lvl_high(celsius, warn, crit))


def _gas_row(ohms):
    n = float(ohms)
    if n >= 1_000_000:
        text = f"{n / 1_000_000:.1f} M"
    elif n >= 1000:
        text = str(int(round(n / 1000))) + " k"
    else:
        text = str(int(round(n))) + " "
    return text + "\u03a9"


def _hum_row(v):
    if v is None:
        return _row("humid", "--", "stale")
    st = "ok"
    if v < 30 or v > 65:
        st = "warn"
    if v < 15 or v > 80:
        st = "crit"
    return _row("humid", str(int(round(v))) + "%", st)


def _disk_label(name):
    return {
        "root": "/ free",
        "other_ssd": "ssd free",
        "other_hdd": "hdd free",
        "sd": "sd free",
        "staging": "staging free",
        "archive": "archive",
    }.get(name, name)


def _disk_row(name, pct_used, free_gb):
    free_pct = max(0, 100 - pct_used) if pct_used is not None else None
    text = _free_text(free_pct, free_gb)
    if text == "--" and free_gb is None and pct_used is None:
        return _row(_disk_label(name), "--", "stale")
    return _row(_disk_label(name), text, _lvl_high(pct_used, 85, 95) if pct_used is not None else "stale")


def _pick_disks(disks, names):
    by = {d.get("name"): d for d in disks or []}
    return [by[n] for n in names if n in by]


def _node_rows(node, disk_names, gpu_temp=None):
    rows = [_cpu_row(node.get("cpu")), _ram_row(node)]
    for d in _pick_disks(node.get("disks"), disk_names):
        rows.append(_disk_row(d.get("name") or "disk", d.get("pct"), d.get("free_gb")))
    rows.append(_temp_row("temp", node.get("temp"), 75, 85))
    if gpu_temp is not None or node.get("gpu_temp") is not None:
        rows.append(_temp_row("gpu temp", node.get("gpu_temp", gpu_temp), 83, 90))
    rows.append(_k8s_row(node))
    pages = []
    for i in range(0, len(rows), 9):
        pages.append({"rows": rows[i:i + 9]})
    return pages


def _n(v):
    return "--" if v is None else str(v)


def _pct(v, suffix):
    if v is None:
        return "--"
    s = str(int(round(v))) + "%"
    return s + suffix if suffix and suffix not in s else s


def _temp(v):
    if v is None:
        return "--"
    return str(int(round(v))) + "C"


def _free_text(free_pct, free_gb):
    amt = _amt(free_gb)
    pct = _pct(free_pct, "")
    if pct == "--" and amt == "--":
        return "--"
    if pct == "--":
        return amt
    if amt == "--":
        return pct
    return pct + " " + amt


def _amt(gb):
    if gb is None:
        return "--"
    if gb < 1:
        return str(int(round(gb * 1024))) + "M"
    if gb >= 1024:
        return f"{gb / 1024:.1f}T"
    if gb >= 10:
        return str(int(round(gb))) + "G"
    return f"{gb:.1f}G"


def _ms(v):
    if v is None:
        return "--"
    return str(int(round(v))) + "ms"


def _ago(days):
    if days is None:
        return "--"
    return str(int(days)) + "d"
