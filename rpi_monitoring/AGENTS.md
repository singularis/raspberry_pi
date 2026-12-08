# rpi_monitoring — memory for future agents

Raspberry Pi Zero W (`dante-pi`). One memory file for this repo. Do not add another `AGENTS.md` or a second README.

## Layout

| Path | What |
|------|------|
| `rpi_camera/` | IMX519 streamer, `web/`, `flask_camera.service`, `preinstall.sh` |
| `rpi_monitoring/` | Go LCD app (`display/`), collector (`collector/`), this file |
| `setting/` | JSON + wifi watchdog scripts and units |

Camera code stays in `rpi_camera/`. Display code stays here. Wifi and tunables stay in `setting/`.

## Host

`setting/pi.json` — SSH `dante@192.168.0.89`. Dev machine is **racoon**, not the Pi. Deploy with `scp`, then restart systemd. Repo on Pi: `/home/dante/raspberry_pi`.

## Display

`setting/display.json` + `rpi_monitoring/display/` (Go, `GOARCH=arm GOARM=6`, `-tags pi`). One static binary. No Pillow, numpy, or RPi.GPIO on the Pi.

- LCDWiki MPI2411, ILI9341 320×240, XPT2046. Wiki: http://www.lcdwiki.com/2.4inch_RPi_Display_For_RPi_3A+
- **Do not** install `goodtft/LCD-show`. It fights camera KMS.
- Boot: `dtparam=spi=on`. Devices: `/dev/spidev0.0` (LCD 16 MHz) + `0.1` (touch 500 kHz)
- BCM: DC=22, RST=27, IRQ=17 (active low). LCD CE0, touch CE1
- Uninit panel is full white. Backlight has no pin; brightness is colour scale (day 7/8 solid fills, night 1/8 black + dim red text)
- Touch IRQ is flaky; use Z pressure (`z_min` 80). 4-point cal is `touch.cal` in `setting/display.json` (hold the clock 3s)
- `rot` 1 = landscape 320×240. Panel MADCTL is `0x28`. A touch cal saved for the previous 180° panel (`rot` 3) is flipped once and stored with `rot: 1`
- Service: `lcd-monitor.service`. One process only (SPI). `hello_lcd.py` is retired
- Pi does no metric checks. It GETs `ui.collector_url` and draws the JSON. On a good fetch it waits `next_in_s` (60). A failed fetch retries after 5s, 10s, 20s, then every 30s
- The one local check is the camera: it looks for `/sys/bus/i2c/drivers/imx519/*-001a`. While that is missing it retries every 5s. Once it is `cam ok` it checks again every 30 min, so a cable pulled while the Pi is up can stay `ok` until that pass
- Home is 4×2: racoon, worker, gpu, pi / eateria, backup, network, camera. Top right is the room temperature from the BME680 (`temp_in`). Tap it for the TEMP screen. `all ok` is green, `N warn` amber, `N bad` red. After 90s without a fresh snapshot the status is grey `old Nm`. Camera opens START/STOP. Wake GPU and Run backup sit on the backup screen's lock row, the same 64px row and measured widths as WINDOWS and LINUX. Run is on the left, Wake is next to the 64px lock. Confirm armed 0.7s. The GPU confirm sends on the tap. OK paints `starting` and locks the three buttons before the POST returns, and a stale fetch cannot put the old buttons back
- Any non-home screen returns home after 5s idle, unless the screen is locked. Night clock 23:00–07:00 Europe/London. Locked: no idle return, and home does not flip to night. A tap in the night theme shows the grid
- Lock is on the 8 inner screens, settings, weather, and the camera page, bottom-right. The hit target is the whole corner. Open lock means idle-return is on. Closed lock is yellow, toast `locked`
- Home tiles are short: short name, one big number, one word. Racoon's word is `cpu`. Inner screens list the rows in larger type (17px when a page has 9 rows). Values are colored ok/warn/crit/off/stale. RAM and disks are free percent plus amount (`70% 43G`, or `M` under 1G). Labels: `ram free`, `/ free`, `ssd free`, `hdd free`, `sd free`, `staging free`, `gpu ram`. Racoon, worker, and GPU end with `k8s` up/down. GPU off paints every row grey `off`
- Camera page has two buttons. AUDIO is the USB mic only (`GET http://127.0.0.1:8080/record?on=1&kind=audio`). RECORDS is mic plus picture (`kind=av`). `on=0` stops either. The live picture stays up for audio-only. Audio+video still pauses the live picture and writes a `.wav` beside the `.mjpg`. Live sound is `GET /audio` (16 kHz wav from `arecord`). A tap pulls GPIO5 low for 60 ms
- USB mic uses no GPIO. It plugs into the data micro-USB next to HDMI, through an OTG adapter. The corner socket is power. Capture volume is set to step 6 (+8.9 dB, about 2.8x) when the camera service starts. The chip boots at 0 dB
- Buzzer: + is pin 1 (3.3V), − is pin 30, I/O is pin 29 (GPIO5). It sounds while the pin is low. The pin is driven high at start so a boot stays quiet
- Confirm OK POSTs `{collector}/api/actions` with `{"id":"wake"}` or `{"id":"backup"}`. Toast is `sent`, `denied`, or `failed`
- Fetch timeout 8s. Full red `no link` only after 5 minutes with no good fetch. Before that, the screen says connecting. Tap shows the last grid in grey for 5s. Recording survives idle, night, bang, and restart

## Collector

`rpi_monitoring/collector/` — FastAPI. GitHub Actions (`.github/workflows/lcd-collector.yaml`) builds on `ubuntu-latest` and pushes `ghcr.io/singularis/lcd-collector:<short-sha>` plus `:latest` with `GITHUB_TOKEN`. After the package is public it pins `chart/values.yaml` to that image with `[skip ci]`. Argo Application `rpi_monitoring/collector/argo/application.yaml` syncs `rpi_monitoring/collector/chart` (not a template inside the chart). Do not `kubectl apply` the chart by hand.

Namespace `lcd-monitor`, LoadBalancer `192.168.0.124:8000` (pod listens on 8010, host network, same pattern as Backepr, so LAN checks leave from the node IP). `externalTrafficPolicy: Local`, 2 replicas, Lease `lcd-collector`. A pod is Ready once it has a snapshot; only the leader collects. Repo is public, so Argo uses `https://github.com/singularis/raspberry_pi.git` with no deploy key.

- `GET /` is the LAN page (`web/index.html`, `web/style.css`), same data as the Pi. `GET /api/display` is view-model schema 1. `POST /api/actions` from the Pi, racoon, or any `192.168.*` address (`wake`, `backup`), fire-and-forget so WoL does not block the caller
- Node metrics come from the chart's `node-exporter` DaemonSet (hostNetwork `:9100`, only the cpu, meminfo, filesystem and hwmon collectors). The collector takes each node's InternalIP from the node API and scrapes it directly; there is no Prometheus. CPU is the busy share since the previous poll, so the first snapshot after a start or leader change has no CPU. Ready/pressure from the node API. Backup and wake via Backepr `http://192.168.0.122:8000`
- Pi health is `GET http://192.168.0.89:8080/health` on the camera streamer, in a background thread: every 60s, 10s timeout, then 5/10/20/40/80/120s after failures. The last good sample is kept for 5 minutes, then the Pi tile goes grey. CPU percent is a delta inside that thread, not from a cached body. Files only. It must not touch Picamera2. `/health` asks `systemctl is-active` once for all four units. `sensor` on that body is the BME680 (temp, humidity, pressure, gas resistance in ohms). `GET /sensor` is the same four readings. Gas is shown as `1.9M` ohms, with no air-quality grade. `temp_c` stays the SoC
- BME680 on I2C `0x77` (SDA GPIO2 pin 3, SCL GPIO3 pin 5, VCC 3.3V). Boot: `dtparam=i2c_arm=on` and `dtoverlay=i2c-sensor,bme680,addr=0x77`. The kernel IIO driver (`/sys/bus/iio/devices/iio:device*/name` = `bme680`) is the reader. Do not install Adafruit Blinka or NumPy for it. Chip id `0xD0` = `0x61`
- Eateria synthetic user is `singularis314@gmail.com`. JWT from secrets `chater-ui/chater-ui` and `chater-ui-dev/chater-ui-dev` (`JWT_SECRET`), 5 min, never logged, never sent to the Pi. GET only, `User-Agent: lcd-synthetic`. Public fail retries in-cluster `chater-ui.chater-ui:5000` or `chater-ui-dev.chater-ui-dev:5000`. Prod paints the tile. Dev only fills the `dev` row
- OpenClaw (GPU on only): `openclaw health --json` and `openclaw status --json` over SSH. Warn, never crit. GPU powered off is `off`, never red. No `status --all` in the 1-min loop. Map: `ok`, `plugins.errors`, `channels.telegram.connected`, `tasks.failures`, `taskAudit.errors`
- SSH key: Vault Agent file `/vault/secrets/ssh_key` (kv `homelab/data/ssh/dante`) and pinned `/vault/secrets/known_hosts`. If those files are absent, the collector still falls back to `backepr/backepr-secrets`. `POST /api/actions` also accepts `os_windows`, `os_linux`, `gpu_power`. The switch runs on Proxmox as `systemd-run --unit=os-switch`, one retry after 10 minutes, no retry on a quorum abort. Windows is `singu@192.168.0.12` (same IP as Proxmox; host key alias `windows.gpu`). While mode is windows the collector reads `nvidia-smi` and sets node annotation `racoon/os-mode=windows`. Return to Linux is `C:\ops\switch_to_linux.ps1`. Windows itself shuts down at 22:00 Europe/London via the scheduled task `GPU nightly poweroff`. The monitor web page (not the Pi screen) has Cancel today's shutdown: it stores the London date on the lease, aborts a pending Windows shutdown, and tells Proxmox to skip that night's power-off. The collector does not send another Windows power-off while that date is today. The manual OFF button still shuts the box down
- Network up/down is a Cloudflare speed test (4MB down, 1MB up) in a background thread every 5 min, cached on the lease. Do not run it inside `assemble()` or the Pi GETs time out
- Eateria tile color is prod only: red when the public and in-cluster GET both fail, or healthz fails, otherwise green. Dev is one inner row (`up`/`down`) and does not change the tile. Latency and Argo health are ignored. The big number is scans today. Inner rows are today vs yesterday, plus 7 days vs the 7 days before: scans, users, anon, ascans, 7d scans, 7d users (new accounts, anon included). 1 or more is green, 0 is grey. Counts are one SQL query on the eater DB. Today reply is protobuf. Do not use admin `/api/stats`
- Backepr storage (`/api/dashboard/storage/staging` and `archive`) is fetched only while the GPU host is on. While it is off those calls take about 13s and the backup row shows staging `off`. The archive row keeps the last free size in the lease notes (`archive_free_gb`) instead of the word `idle`. Grey means that size is remembered, not a live reading. The LAN page lists GPU Power, Windows, Linux, Wake, backup, and cancel-today in one Actions section at the bottom, with the confirm text beside each button. The Pi screen still draws the buttons on the tiles. A remembered Windows mode older than 90 seconds with nothing answering is off, so a dead "starting" phase does not keep the Windows button locked. A boot at or after 22:00 London stays up for the rest of that day: the collector does not send the power-off unless Windows reports the boot was earlier, and the Windows task and Proxmox cron do the same check
- GPU tile has `os` (`linux`, `windows`, `off`, `switching`). Page 1 rows are gpu temp, gpu vram, / free, os, health. health is the worst of the GPU checks (green ok, yellow warn, red bad, grey off). A live temperature keeps that health color, except a healthy Windows tile is blue (`busy`) so the home icon is not the Linux green. The caption stays the watts (`304W`), not the word busy. Warn and crit still win. The os row is blue on Windows and green on Linux. Grey is when the host is off, or the OS did not reply and there is no temperature. Page 2 is cpu, ram free, gpu load, staging free, cpu temp, k8s. OpenClaw is page 3 and only when the host is on Linux. In Windows the tile is only the Windows readings (gpu temp, gpu load, gpu vram, os, health). Linux rows are not included. Page 1 buttons on the 320×240 panel: power, WINDOWS, LINUX, and the lock are 64px on the short side. Power is the right column from under the page number down to the lock, red OFF when the host is on, grey ON when it is off. WINDOWS is blue and LINUX is green. Their widths are the measured 22px word plus equal leftover padding (at least 8px each), not a 7:5 letter guess. Hit targets are the drawn buttons. Wake GPU stays on the backup screen. `POST /api/actions` for those three buttons calls `start()` and `stamp_gpu` before the response, so the next GET already says `starting`. The SSH probe is not on that path
- London temperature is Open-Meteo `temperature_2m` for 51.51,-0.13, cached 15 min, field `temp_out`. `weather_code` sets `weather_alert` to `severe` (thunderstorm, heavy rain, heavy snow) or `warn`. The clock time stays white. The room temperature at the top right, the one you tap for the TEMP screen, turns red when `weather_alert` is `severe`. `weather_level` is the outdoor temperature band. The TEMP screen left side lists the BME680 and the outdoor forecast as matching rows (temp, humid, hPa), so the room can be compared with the forecast. Gas stays on the sensor only. The TEMP screen colors every room and forecast number: green in band, amber at the edge, red outside it. Humidity warn is under 30% or over 65%, red under 15% or over 80%. Pressure warn is under 1000 hPa or over 1030, red under 980 or over 1045. Gas warn is under 50 kΩ, red under 20 kΩ. The right column is the device chips. The Pi tile big number is the SoC (`soc` row, first on the Pi page). The BME680 temperature is the `temp` row under humidity, pressure, and gas. The SoC still colors the tile. Missing sensor falls back to the SoC and cap `cpu temp`
- Argo: chart path `rpi_monitoring/collector/chart`. Application manifest is `rpi_monitoring/collector/argo/application.yaml` (not inside the chart). Public repo, HTTPS, no deploy key

## Camera

`setting/camera.json` + `rpi_camera/stream_video.py`.

- IMX519, `dtoverlay=imx519`, `gpu_mem=64`, KMS `cma-128`. 16 MB is too small for the hardware JPEG encoder (`/dev/video11`)
- Live 1280×960, raw 2328×1748, YUV420, 4 buffers, hflip+vflip (180°, ISP). Live frame time 33–50 ms (the 2-buffer pipeline stalled near 10 fps). Page CSS is rotate(90deg) and shows the full frame, no crop. The ISP drops a 90° transpose. Do not JPEG-rotate (about 250 ms a frame)
- JPEG bitrate is the hardware cap, 25 Mbit/s. Sharpness 2.0 and high-quality denoise are ISP controls
- The streamer is Python stdlib HTTP plus libcamera. Do not import Picamera2 or Flask. Those pulled NumPy, Pillow and FFmpeg and sat at ~73 MB with the camera off. This path is about 15 MB idle and about 20 MB while streaming. C++ would be a bit smaller, but libcamera-dev on this Pi does not match libcamera 0.3. Go and Rust have no armv6 libcamera binding here
- Rec: **same session**, swap encoder only. Never 1080p/4K reopen (OOM on ~364 MB)
- RecFile must be `io.BufferedIOBase`. Do not use `cam.encoder`
- MJPEG must be the hardware encoder (`/dev/video11`). The script waits for the device before importing Picamera2 and exits if Picamera2 picked the software one. `_close` stops the encoder before `close()`
- Clips: `rpi_camera/recordings/` (gitignored). Clips page stops camera. Rec survives refresh
- Service WorkingDirectory `rpi_camera/`, ExecStart `rpi_camera/stream_video.py`
- http://192.168.0.89:8080/ — no AF motor on this module. Live page Save downloads one JPEG from `/snap.jpg`. Clips page Save downloads the `.mjpg` from `/download/<name>`. Clips page Upload starts a copy of that clip and its `.ts` to `dante@192.168.1.5:/backup/main/pi_camera` (`~/.ssh/id_ed25519_staging`, key limited to `from="192.168.0.89"`) and returns at once. The page polls `GET /stage`. The Pi deletes the clip only after the sizes match. Staging must be mounted. A failed upload leaves the clip on the Pi. Do not hold the POST open for the copy: a long clip leaves that socket idle and the phone drops it, which looked like a failed upload after the file had already moved

## WiFi watchdog

`setting/wifi.json` + `setting/wifi_watchdog.sh` + timer/service. Ping router, bounce `wlan0`, reboot after repeated fails. Install: `./setting/install_wifi_watchdog.sh`. ExecStart must stay `/bin/bash setting/wifi_watchdog.sh`, so a copy without the exec bit still runs.

## Scheduled reboot

`setting/pi-reboot.timer` + `pi-reboot.service` + `pi_reboot.sh`. Once a day at 07:00 Europe/London. The watchdog handles drops; this only clears the slow stall where router pings still pass. Not `Persistent`. Skips if the Pi has been up under 10 min, waits up to 31 min for a recording, then logs uptime, free RAM and the WiFi `-110` count (`journalctl -t pi-reboot`). It replaced root's cron `0 4 * * * /sbin/shutdown -r now`. Install: `./setting/install_pi_reboot.sh`.

- Motor hours (`~/motor_hours_service.py`, not in this repo) saves every 10 min while the drive is on and not at shutdown, so a reboot can drop up to 10 min of drive time

## Learnings

- The Pi draws. Thresholds and colors live in the collector, except the Pi screen's `cam` row, which is a local file check. A wrong color on any other row is a collector bug.
- Pod CIDR cannot reach the router or the Pi. The collector uses hostNetwork, like Backepr. Readiness is "has a snapshot", not "is leader", or a rolling update never finishes. Host port 8010 cannot surge (`maxSurge: 0`).
- Lease renew timestamps need fractional seconds (`.000000Z`). A bare `Z` is HTTP 400 and both replicas stay unready.
- `lens-metrics` (Prometheus + node-exporter) was deleted in an Oct 2026 pod-cap cleanup, and every node row went `--`. The `monitoring` Prometheus only scrapes the gphoto and chater exporters. racoon runs near its 110-pod cap and racoon-worker near its memory limit, so the collector scrapes node-exporter itself. CPU temp is coretemp `temp1`, not the hottest NVMe.
- A speed test on the collector NIC fills the link. Two missed Pi fetches then became "no link". The test is background. The screen now waits 5 minutes with no good fetch before `no link`, and failed fetches back off to 30s.
- The Pi RAM row was always red because it used the worker's free-GB thresholds, and 219M is always under 0.7G. The Pi is red only when 70% or more of its RAM is used.
- Backepr storage takes about 13s while the GPU host is off. Do not call it on that path.
- On a successful fetch the display waits `next_in_s` (60), not the `-refresh 5s` flag.
- A cached `/health` body breaks the Pi CPU delta, because both samples are the same jiffies. Compute the percent in the poller, from two different replies.
- This repo has no Docker Hub secrets, and Chater's runners are not shared. `GITHUB_TOKEN` pushes `ghcr.io/singularis/lcd-collector`. GitHub's package API returns 404 if you try to set visibility. The public repo's package is anonymously pullable, which is what the cluster needs.
- Eateria "today" is protobuf, not JSON. A JSON parse error looked like the site was down. Admin `/api/stats` has totals only. Today counts are SQL.
- Touch: the IRQ lies, so use Z. The chip is portrait and the panel is landscape, so calibration has to see which raw axis is X. A press stays down until the finger lifts, so the loop must edge-detect. The lock only works if the corner is the hit target, not the icon pixels.
- One SPI process. Full-frame blit every 20ms was ~20% CPU. Skip unchanged frames. Idle poll is 40ms. The fetch does not run on that loop.
- Touch went dead for a whole fetch. `fetchSnap` ran on the draw loop, so a slow GET (up to 8s) ate taps and the screen answered again only after it returned. The fetch is a goroutine. A redraw samples touch between SPI chunks. The XPT2046 stays powered for the burst (`0xB1` / `0xD1` / `0x91`): the first conversion after power-down is junk and was dropping real taps.
- One Picamera2. Recording is an encoder swap at 1280×960. Reopening 1080p/4K OOM'd the Zero. `RecFile` must be a buffered file.
- A full SD card makes Stop look broken. `flush` raises ENOSPC and used to skip clearing `_rec_f`, so the page stayed on recording after the encoder had already died. Close the raw fd anyway, and stop a clip while 64 MB is still free.
- From at least Oct 3 the WiFi watchdog never ran. `wifi_watchdog.sh` was `-rw-r--r--` on the Pi (git had it 100644), and every start failed with `203/EXEC`. Units now run scripts through `/bin/bash`.
- When association times out, NetworkManager marks `wlan0` failed with `no-secrets` and stops trying. After the 04:00 reboot on Oct 5 that happened at 04:07, and again at 09:02. Both times the Pi stayed off until a power cycle. A reboot alone does not clear it; the watchdog's `nmcli device connect wlan0` does.
- Picamera2 probes `/dev/video11` once at import and silently falls back to FFmpeg software MJPEG (8 threads). At boot udev gave the `video` group access at ~85 s, after the import had finished. That cost 100% CPU, 4 fps, ~125 MB RSS. The hardware path is ~60% CPU, 8 fps, ~74 MB. Native C++ `rpicam-vid` is ~13 MB but only a few points less CPU, because libcamera and the WiFi send dominate.

## Rules

- Pi Zero: RAM first. No OpenCV/NumPy on the streamer. LCD app is the Go binary, not Python
- One Picamera2; rec = encoder swap
- SPI on for LCD; CSI overlay stays for camera
- Commit / push only when asked
