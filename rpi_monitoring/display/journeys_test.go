package main

import (
	"image/png"
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/image/font"
)

func boot(t *testing.T, now time.Time, snap *Snapshot) *App {
	t.Helper()
	a := newApp(now)
	a.CalSaved = true
	a.advance(time.Second)
	if a.Screen != scrConnecting && a.Screen != scrHome && a.Screen != scrNight {
		t.Fatalf("boot screen %s", a.Screen)
	}
	a.setSnap(snap, nil)
	return a
}

func tap(a *App, id string) {
	// Find a point that hits id by scanning. Tests use known geometry.
	for y := 0; y < H; y += 2 {
		for x := 0; x < W; x += 2 {
			if a.hit(x, y) == id {
				a.pointerDown(x, y)
				a.pointerUp(x, y)
				return
			}
		}
	}
	a.tap(id)
}

func TestGpuButtonsStaySmall(t *testing.T) {
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	a := boot(t, day, baseSnap())
	tap(a, "tile:2")
	if a.Screen != scrDetail {
		t.Fatalf("gpu screen %s", a.Screen)
	}
	if f, err := os.Create("preview/gpu_switch.png"); err == nil {
		_ = png.Encode(f, a.Img)
		f.Close()
	}
	seen := map[string]bool{}
	for _, b := range a.boxes {
		seen[b.S] = true
	}
	for _, word := range []string{"gpu temp", "gpu vram", "/ free", "os", "health", "OFF", "WINDOWS", "LINUX"} {
		if !seen[word] {
			t.Fatalf("missing %q", word)
		}
	}
	btns := pageActionButtons("gpu", 3)
	if a.hit(btns[0].Min.X+4, btns[0].Min.Y+4) != "act:gpu_power" {
		t.Fatal("power")
	}
	if a.hit(btns[1].Min.X+4, btns[1].Min.Y+4) != "act:os_windows" {
		t.Fatal("windows")
	}
	if a.hit(btns[2].Min.X+4, btns[2].Min.Y+4) != "act:os_linux" {
		t.Fatal("linux")
	}
	// Five rows end near y=146. The button row starts at y=172, so the gap stays a miss.
	if a.hit(80, 160) != "" {
		t.Fatalf("above the buttons got %s", a.hit(80, 160))
	}
	// The old lock corner covered this point and stole LINUX. It is the gap now.
	if a.hit(250, 200) != "" {
		t.Fatalf("gap beside linux got %s", a.hit(250, 200))
	}
	if a.hit(W-8, H-8) != "lock" {
		t.Fatal("lock icon")
	}
	lock := gpuLockRect()
	if lock.Dx() != gpuSide || lock.Dy() != gpuSide {
		t.Fatalf("lock %v", lock)
	}
	if btns[1].Dy() != gpuSide || btns[2].Dy() != gpuSide || btns[0].Dx() != gpuSide {
		t.Fatalf("buttons %v", btns)
	}
	// Widths follow the measured word, with at least 8px of padding on each.
	if gpuWordPx.win < 1 || gpuWordPx.lin < 1 {
		t.Fatal("word pixels were not measured")
	}
	if btns[1].Dx() < gpuWordPx.win+8 || btns[2].Dx() < gpuWordPx.lin+8 {
		t.Fatalf("windows %dpx for a %dpx word, linux %dpx for a %dpx word",
			btns[1].Dx(), gpuWordPx.win, btns[2].Dx(), gpuWordPx.lin)
	}
	if btns[1].Dx() <= btns[2].Dx() {
		t.Fatalf("windows %d should be wider than linux %d", btns[1].Dx(), btns[2].Dx())
	}
	if btns[1].Dx()+btns[2].Dx() != gpuOsUsable() {
		t.Fatalf("row %d+%d usable %d", btns[1].Dx(), btns[2].Dx(), gpuOsUsable())
	}
	tap(a, "lock")
	if !a.Locked {
		t.Fatal("gpu lock")
	}
	tap(a, "lock")
	if a.Locked {
		t.Fatal("gpu unlock")
	}
	tap(a, "act:os_windows")
	if a.Screen != scrConfirm {
		t.Fatalf("windows confirm %s", a.Screen)
	}
	// Real taps landed on the bottom edge of the right button and were read as No.
	if a.hit(206, 235) != "ok" || a.hit(216, 236) != "ok" {
		t.Fatal("bottom ok")
	}
	// A tap in the header is not OK, so it leaves the dialog.
	a.pointerDown(20, 10)
	a.pointerUp(20, 10)
	if a.Screen != scrDetail {
		t.Fatalf("confirm escape %s", a.Screen)
	}
	tap(a, "act:os_windows")
	tap(a, "cancel")
	tap(a, "act:os_linux")
	if a.Screen != scrDetail {
		t.Fatalf("current linux should toast, screen %s", a.Screen)
	}
	tap(a, "act:gpu_power")
	if a.Screen != scrConfirm {
		t.Fatalf("power confirm %s", a.Screen)
	}
}

func TestWindowsHomeShowsPower(t *testing.T) {
	on := Tile{ID: "gpu", State: "busy", Big: "74C", L2: "304W"}
	if tileCap(on) != "304W" {
		t.Fatalf("caption %q", tileCap(on))
	}
	switching := Tile{ID: "gpu", State: "busy", Big: "...", L2: "starting"}
	if tileCap(switching) != "busy" {
		t.Fatalf("switch caption %q", tileCap(switching))
	}
}

func TestBackupButtonsMatchGpuRow(t *testing.T) {
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	a := boot(t, day, baseSnap())
	tap(a, "tile:5")
	if a.Screen != scrDetail || a.cur().ID != "backup" {
		t.Fatalf("backup screen %s", a.Screen)
	}
	btns := pageActionButtons("backup", 2)
	lock := gpuLockRect()
	if btns[0].Min.Y != lock.Min.Y || btns[1].Min.Y != lock.Min.Y {
		t.Fatalf("row %v lock %v", btns, lock)
	}
	if btns[0].Dy() != gpuSide || btns[1].Dy() != gpuSide || lock.Dx() != gpuSide {
		t.Fatalf("size wake %v run %v lock %v", btns[0], btns[1], lock)
	}
	if btns[0].Dx() < backupWordPx.wake+8 || btns[1].Dx() < backupWordPx.run+8 {
		t.Fatalf("wake %dpx word %d, run %dpx word %d", btns[0].Dx(), backupWordPx.wake, btns[1].Dx(), backupWordPx.run)
	}
	if btns[1].Min.X != 8 || btns[0].Max.X != lock.Min.X-6 {
		t.Fatalf("position %v", btns)
	}
	if a.hit(btns[0].Min.X+4, btns[0].Min.Y+4) != "act:wake" {
		t.Fatal("wake")
	}
	if a.hit(btns[1].Min.X+4, btns[1].Min.Y+4) != "act:backup" {
		t.Fatal("run")
	}
	if a.hit(lock.Min.X+4, lock.Min.Y+4) != "lock" {
		t.Fatal("lock")
	}
	seen := map[string]bool{}
	for _, b := range a.boxes {
		seen[b.S] = true
	}
	for _, word := range []string{"Run", "backup", "Wake", "GPU"} {
		if !seen[word] {
			t.Fatalf("missing %q", word)
		}
	}
}

func TestEarlyOkSendsWindows(t *testing.T) {
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	a := boot(t, day, baseSnap())
	tap(a, "tile:2")
	tap(a, "act:os_windows")
	if a.Screen != scrConfirm {
		t.Fatalf("confirm %s", a.Screen)
	}
	_, okb := confirmButtons()
	got := make(chan string, 1)
	a.Post = func(id string) { got <- id }
	a.pointerDown(okb.Min.X+8, okb.Min.Y+8)
	a.pointerUp(okb.Min.X+8, okb.Min.Y+8)
	if a.Screen != scrDetail || a.Toast != "sent" {
		t.Fatalf("screen %s toast %s", a.Screen, a.Toast)
	}
	gpu := a.gpuTile()
	if gpu == nil || gpu.Big != "..." || gpu.Pages[0].Actions[1].Enabled {
		t.Fatal("tap did not paint starting")
	}
	// A fetch that left before the collector stamped the cache must not unlock the button.
	a.setSnap(baseSnap(), nil)
	if a.gpuTile().Big != "..." || a.gpuTile().Pages[0].Actions[1].Enabled {
		t.Fatal("stale fetch put the old buttons back")
	}
	landed := baseSnap()
	landed.Tiles[2].Pages[0].Rows[3].Value = "starting"
	landed.Tiles[2].Pages[0].Rows[3].State = "busy"
	a.setSnap(landed, nil)
	if a.HoldID != "" {
		t.Fatal("hold stuck after the collector agreed")
	}
	select {
	case id := <-got:
		if id != "os_windows" {
			t.Fatalf("posted %s", id)
		}
	case <-time.After(time.Second):
		t.Fatal("no post")
	}
}

func TestClockTapBelowTheBar(t *testing.T) {
	a := boot(t, time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC), baseSnap())
	if a.hit(30, 40) != "clock" {
		t.Fatalf("below the time got %s", a.hit(30, 40))
	}
	a.pointerDown(30, 40)
	a.pointerUp(36, 48)
	if a.Screen != scrSettings {
		t.Fatalf("time tap stayed on %s", a.Screen)
	}
}

func TestLockHoldsSettingsAndWeather(t *testing.T) {
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	a := boot(t, day, baseSnap())
	tap(a, "clock")
	if a.hit(W-8, H-8) != "lock" {
		t.Fatal("settings has no lock")
	}
	tap(a, "lock")
	if !a.Locked || a.Screen != scrSettings {
		t.Fatalf("settings lock screen %s locked %v", a.Screen, a.Locked)
	}
	a.advance(idleBack + time.Second)
	if a.Screen != scrSettings {
		t.Fatalf("locked settings left to %s", a.Screen)
	}
	tap(a, "back")
	tap(a, "temp")
	if a.hit(W-8, H-8) != "lock" {
		t.Fatal("weather has no lock")
	}
	a.Locked = false
	tap(a, "lock")
	a.advance(idleBack + time.Second)
	if !a.Locked || a.Screen != scrTemp {
		t.Fatalf("locked weather screen %s locked %v", a.Screen, a.Locked)
	}
}

func TestRoomSensorColumn(t *testing.T) {
	a := boot(t, time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC), baseSnap())
	lines := a.sensorLines()
	if len(lines) != 4 || lines[0] != [2]string{"temp", "27°C"} || lines[1][0] != "humid" || lines[2][0] != "hPa" || lines[3] != [2]string{"gas", "1.9 MΩ"} {
		t.Fatalf("%v", lines)
	}
	if a.Snap.TempIn != "27°C" || a.Snap.TempOut != "16°C" {
		t.Fatalf("in %s out %s", a.Snap.TempIn, a.Snap.TempOut)
	}
	tap(a, "temp")
	if a.Screen != scrTemp {
		t.Fatalf("temp screen %s", a.Screen)
	}
}

func TestDimOnTapShowsHome(t *testing.T) {
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	a := boot(t, day, baseSnap())
	a.Screen = scrSettings
	a.tap("dim")
	a.tap("back")
	if a.Screen != scrNight {
		t.Fatalf("dim on showed %s", a.Screen)
	}
	a.tap("night")
	if a.Screen != scrHome {
		t.Fatalf("tap after dim on stayed %s", a.Screen)
	}
}

func TestJourneys(t *testing.T) {
	dir := filepath.Join(os.TempDir(), "lcd_journeys")
	if v := os.Getenv("LCD_PREVIEW"); v != "" {
		dir = v
	}
	_ = os.MkdirAll(dir, 0o755)
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	night := time.Date(2026, 9, 26, 23, 10, 0, 0, time.UTC)
	snap := baseSnap()

	save := func(name string, a *App) {
		f, err := os.Create(filepath.Join(dir, name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, a.Img); err != nil {
			t.Fatal(err)
		}
	}

	// J1 boot to home
	a := boot(t, day, snap)
	if a.Screen != scrHome {
		t.Fatalf("J1 %s", a.Screen)
	}
	save("J1_home", a)

	// J2 open and back each tile
	for i := 0; i < 8; i++ {
		tap(a, "tile:"+itoa(i))
		want := scrDetail
		if snap.Tiles[i].ID == "camera" {
			want = scrCamera
		}
		if a.Screen != want {
			t.Fatalf("J2 tile %d screen %s", i, a.Screen)
		}
		save("J2_tile"+itoa(i), a)
		tap(a, "back")
		if a.Screen != scrHome {
			t.Fatalf("J2 back %s", a.Screen)
		}
	}

	// J3 pages
	tap(a, "tile:0")
	tap(a, "page")
	if a.Page != 1 {
		t.Fatalf("J3 page %d", a.Page)
	}
	save("J3_page2", a)
	tap(a, "page")
	if a.Page != 0 {
		t.Fatalf("J3 back page %d", a.Page)
	}
	tap(a, "back")

	// J4 idle 5s
	tap(a, "tile:1")
	a.advance(6 * time.Second)
	if a.Screen != scrHome {
		t.Fatalf("J4 %s", a.Screen)
	}

	// J5 slide off. The top of the first tile is the clock target, so press the middle.
	r0 := tileRect(0)
	a.pointerDown(r0.Min.X+r0.Dx()/2, r0.Min.Y+r0.Dy()/2)
	a.pointerUp(0, 0)
	if a.Screen != scrHome {
		t.Fatalf("J5 %s", a.Screen)
	}

	// J7 one tap on Wake sends and writes the message on the home screen
	tap(a, "tile:5")
	tap(a, "act:wake")
	if a.Screen != scrHome || a.Toast != "magic packet sent" {
		t.Fatalf("J7 home %s toast %q", a.Screen, a.Toast)
	}
	save("J7_toast", a)

	// J8 cancel backup confirm
	a.Toast = ""
	tap(a, "tile:5")
	tap(a, "act:backup")
	if a.Screen != scrConfirm {
		t.Fatalf("J8 confirm %s", a.Screen)
	}
	tap(a, "cancel")
	if a.Screen != scrDetail {
		t.Fatalf("J8 %s", a.Screen)
	}

	// J10 disabled
	a.Snap.Tiles[5].Pages[0].Actions[0].Enabled = false
	a.Snap.Tiles[5].Pages[0].Actions[0].Why = "GPU is on"
	tap(a, "act:wake")
	if a.Screen == scrConfirm {
		t.Fatal("J10 should not confirm")
	}
	if a.Toast == "" {
		t.Fatal("J10 why")
	}
	tap(a, "back")

	// J12 backup confirm
	tap(a, "tile:5")
	tap(a, "act:backup")
	if a.Screen != scrConfirm {
		t.Fatalf("J12 %s", a.Screen)
	}
	tap(a, "cancel")
	tap(a, "back")

	// J14 camera audio / records
	tap(a, "tile:7")
	tap(a, "records")
	if a.Snap.Tiles[7].Camera == nil || !a.Snap.Tiles[7].Camera.Recording || a.Snap.Tiles[7].Camera.Mode != "av" {
		t.Fatal("J14 not recording")
	}
	save("J14_rec", a)
	tap(a, "back")
	if a.recWord() != "REC" {
		t.Fatal("J14 pill")
	}
	tap(a, "tile:7")
	tap(a, "stop")
	if a.Snap.Tiles[7].Camera.Recording {
		t.Fatal("J14 still recording")
	}
	tap(a, "audio")
	if a.Snap.Tiles[7].Camera.Mode != "audio" || a.recWord() != "AUD" {
		t.Fatal("J14 audio")
	}
	tap(a, "stop")

	// J18 summary opens worst
	a = boot(t, day, mockSet()["home_mixed"])
	tap(a, "summary")
	if a.Screen != scrDetail || a.cur().ID != "worker" {
		t.Fatalf("J18 %s %v", a.Screen, a.cur())
	}
	save("J18_worker", a)

	// J21 no good fetch for 5 minutes -> bang
	a = boot(t, day, snap)
	a.Mono += linkDead + time.Second
	a.setSnap(nil, errDown{})
	if a.Screen != scrBang {
		t.Fatalf("J21 %s fails=%d", a.Screen, a.Fails)
	}
	save("J21_bang", a)
	tap(a, "bang")
	if a.Screen != scrGrey {
		t.Fatalf("J21 grey %s", a.Screen)
	}
	a.setSnap(snap, nil)
	if a.Screen != scrHome {
		t.Fatalf("J21 recover %s", a.Screen)
	}

	// J22 night
	a = boot(t, night, snap)
	if a.Screen != scrNight {
		t.Fatalf("J22 %s", a.Screen)
	}
	save("J22_night", a)
	tap(a, "night")
	if a.Screen != scrHome {
		t.Fatalf("J22 wake %s", a.Screen)
	}
	save("J22_grid", a)

	// J23 calib first run
	a = newApp(day)
	a.advance(time.Second)
	if a.Screen != scrCalib {
		t.Fatalf("J23 %s", a.Screen)
	}
	save("J23_calib", a)
	for i := 0; i < 5; i++ {
		tap(a, "cross")
	}
	if !a.CalSaved || a.Screen == scrCalib {
		t.Fatalf("J23 done saved=%v screen=%s", a.CalSaved, a.Screen)
	}

	// J27 boot grace stays connecting
	a = newApp(day)
	a.CalSaved = true
	a.advance(time.Second)
	a.Started = a.Mono
	a.setSnap(nil, errDown{})
	if a.Screen == scrBang {
		t.Fatal("J27 bang during grace")
	}
	save("J27_connecting", a)

	// J25 / J26 are collector states; the display only paints them.
	a = boot(t, day, mockSet()["eateria_crit"])
	if a.Snap.Tiles[4].State != "crit" {
		t.Fatal("J25")
	}
	save("J25_eateria", a)
	a = boot(t, day, mockSet()["gpu_claw"])
	save("J26_claw", a)

	// J4 confirm idle
	a = boot(t, day, snap)
	tap(a, "tile:5")
	tap(a, "act:backup")
	a.advance(6 * time.Second)
	if a.Screen != scrHome {
		t.Fatalf("confirm idle %s", a.Screen)
	}
}

type errDown struct{}

func (errDown) Error() string { return "down" }

func itoa(i int) string {
	return string(rune('0' + i))
}

func TestTextBoxes(t *testing.T) {
	day := time.Date(2026, 9, 26, 15, 43, 0, 0, time.UTC)
	night := time.Date(2026, 9, 26, 23, 10, 0, 0, time.UTC)
	snap := baseSnap()
	snap.Tiles[2].L2 = "since 23:00 on schedule"
	snap.Tiles[6].L3 = "wifi -58dBm loss 3%"
	screens := []struct {
		name string
		a    *App
	}{
		{"home", boot(t, day, snap)},
		{"settings", func() *App { a := boot(t, day, snap); tap(a, "clock"); return a }()},
		{"temp", func() *App { a := boot(t, day, snap); tap(a, "temp"); return a }()},
		{"detail", func() *App { a := boot(t, day, snap); tap(a, "tile:0"); return a }()},
		{"confirm", func() *App { a := boot(t, day, snap); tap(a, "tile:5"); tap(a, "act:backup"); return a }()},
		{"backup", func() *App { a := boot(t, day, snap); tap(a, "tile:5"); return a }()},
		{"gpu", func() *App { a := boot(t, day, snap); tap(a, "tile:2"); return a }()},
		{"eateria", func() *App { a := boot(t, day, snap); tap(a, "tile:4"); return a }()},
		{"pi", func() *App { a := boot(t, day, snap); tap(a, "tile:3"); return a }()},
		{"home_rec", func() *App {
			a := boot(t, day, snap)
			a.Snap.Tiles[7].Camera.Recording = true
			a.paint()
			return a
		}()},
		{"camera", func() *App { a := boot(t, day, snap); tap(a, "tile:7"); return a }()},
		{"night", boot(t, night, snap)},
		{"bang", func() *App {
			a := boot(t, day, snap)
			a.Mono += linkDead + time.Second
			a.setSnap(nil, errDown{})
			return a
		}()},
	}
	for _, sc := range screens {
		assertBoxes(t, sc.name, sc.a.boxes)
	}
}

func assertBoxes(t *testing.T, name string, boxes []inkBox) {
	t.Helper()
	if len(boxes) == 0 {
		t.Fatalf("%s drew no text", name)
	}
	for i, b := range boxes {
		if b.R.Dx() < 1 || b.R.Dy() < 1 {
			t.Fatalf("%s empty box %q", name, b.S)
		}
		if w := font.MeasureString(b.F, b.S).Ceil(); w > b.R.Dx() {
			t.Fatalf("%s %q is %dpx in a %dpx box", name, b.S, w, b.R.Dx())
		}
		if b.R.Min.X < 0 || b.R.Min.Y < 0 || b.R.Max.X > W || b.R.Max.Y > H {
			t.Fatalf("%s %q outside screen %v", name, b.S, b.R)
		}
		for j := i + 1; j < len(boxes); j++ {
			if !b.R.Intersect(boxes[j].R).Empty() {
				t.Fatalf("%s %q %v hits %q %v", name, b.S, b.R, boxes[j].S, boxes[j].R)
			}
		}
	}
}
