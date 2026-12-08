package main

import (
	"fmt"
	"image"
	"image/color"
	"path/filepath"
	"strings"
	"time"
)

const (
	scrBoot       = "boot"
	scrConnecting = "connecting"
	scrHome       = "home"
	scrDetail     = "detail"
	scrCamera     = "camera"
	scrConfirm    = "confirm"
	scrNight      = "night"
	scrBang       = "bang"
	scrCalib      = "calib"
	scrGrey       = "grey"
	scrSettings   = "settings"
	scrTemp       = "temp"
	scrBlank      = "blank"

	bootGrace   = 2 * time.Minute
	idleBack    = 5 * time.Second
	nightWake   = 60 * time.Second
	calibAbort  = 15 * time.Second
	linkDead    = 5 * time.Minute
	staleAfter  = 90 * time.Second
	camEvery    = 30 * time.Minute
	schemaKnown = 1
)

// imxPresent is the local camera check. It looks at the driver, not the collector.
var imxPresent = func() bool {
	matches, _ := filepath.Glob("/sys/bus/i2c/drivers/imx519/*-001a")
	for _, m := range matches {
		if strings.HasSuffix(filepath.Base(m), "-001a") {
			return true
		}
	}
	return false
}

type App struct {
	F      *faces
	Img    *image.RGBA
	Snap   *Snapshot
	Screen string
	Tile   int
	Page   int
	Night  bool

	Now  time.Time
	Mono time.Duration

	Started    time.Duration
	IdleAt     time.Duration
	Fails      int
	LastOK     time.Duration
	WakeUntil  time.Duration
	Toast      string
	ToastUntil time.Duration
	Flash      int
	Press      image.Point
	Down       bool
	Target     string

	CalSaved bool
	CalStep  int
	CalRaw   [4][2]int
	LastRaw  [2]int
	CalPts   [4][2]int

	Action   *Action
	ArmedAt  time.Duration
	OkHeld   bool
	LocalCam func(mode string) error

	NightFrom, NightTo int
	ThemeNight         bool
	Locked             bool
	RecBase            int
	RecAt              time.Duration
	RecMode            string
	RecLocalUntil      time.Duration
	view               string
	boxes              []inkBox

	ActionURL string
	Post      func(id string)
	FetchSoon bool
	Notes     chan string
	// Hold keeps a GPU tap on screen until the collector agrees, so a slow
	// probe cannot paint the old buttons back over the tap.
	HoldID    string
	HoldFrom  string
	HoldUntil time.Duration
	CamOK     bool
	CamAt     time.Duration
	dirty     bool
	Dim       int // 1 force night, -1 force day, 0 follow the clock
}

func newApp(now time.Time) *App {
	a := &App{
		F:         loadFaces(),
		Img:       image.NewRGBA(image.Rect(0, 0, W, H)),
		Screen:    scrBoot,
		Now:       now,
		NightFrom: 23,
		NightTo:   7,
		Notes:     make(chan string, 4),
	}
	measureControlWords(a.F)
	a.paint()
	return a
}

func (a *App) advance(dt time.Duration) {
	a.Mono += dt
	a.Now = a.Now.Add(dt)
	if a.Screen == scrBoot {
		a.Screen = scrConnecting
		if !a.CalSaved {
			a.Screen = scrCalib
			a.CalStep = 0
		}
		a.Started = a.Mono
		a.IdleAt = a.Mono
	}
	a.drainNotes()
	a.refreshCam()
	if a.Screen == scrConfirm && a.OkHeld && a.Mono >= a.ArmedAt {
		a.sendConfirm()
	}
	a.ThemeNight = a.wantNight() && a.Mono > a.WakeUntil
	if a.ThemeNight && a.Screen == scrHome && !a.Locked {
		a.Screen = scrNight
	}
	if a.Toast != "" && a.Mono > a.ToastUntil {
		a.Toast = ""
	}
	idle := a.Mono - a.IdleAt
	switch a.Screen {
	case scrDetail, scrCamera, scrConfirm, scrGrey, scrSettings, scrTemp:
		if !a.Locked && idle >= idleBack {
			a.goHome()
		}
	case scrCalib:
		if idle >= calibAbort && a.CalSaved {
			a.goHome()
		}
	}
	sig := a.viewSig()
	if sig != a.view {
		a.view = sig
		a.paint()
	}
}

func (a *App) viewSig() string {
	ts := ""
	if a.Snap != nil {
		ts = a.Snap.TS
	}
	tick := ""
	if a.Screen == scrCamera {
		tick = fmt.Sprint(a.camElapsed())
	}
	stale := "0"
	if a.LastOK > 0 && a.Mono-a.LastOK >= staleAfter {
		stale = "1"
	}
	armed := "1"
	if a.Screen == scrConfirm && a.Mono < a.ArmedAt {
		armed = "0"
	}
	return fmt.Sprintf("%s|%d|%d|%s|%v|%v|%v|%s|%s|%d|%v|%s|%s|%v|%d|%s|%v",
		a.Screen, a.Tile, a.Page, a.Toast, a.Down, a.ThemeNight, a.Locked,
		a.Now.Format("15:04"), ts, a.CalStep, a.Press, tick, stale, a.CamOK, a.Dim, armed, a.OkHeld)
}

func (a *App) drainNotes() {
	for {
		select {
		case s := <-a.Notes:
			a.toast(s)
		default:
			return
		}
	}
}

func (a *App) refreshCam() {
	every := camEvery
	if !a.CamOK {
		every = 5 * time.Second
	}
	if a.CamAt != 0 && a.Mono-a.CamAt < every {
		return
	}
	a.CamOK = imxPresent()
	a.CamAt = a.Mono
	if a.CamAt == 0 {
		a.CamAt = time.Nanosecond
	}
}

func (a *App) linkDown() bool {
	if a.LastOK > 0 {
		return a.Mono-a.LastOK >= linkDead
	}
	if a.Started == 0 {
		return false
	}
	return a.Mono-a.Started >= linkDead
}

func (a *App) wantNight() bool {
	if a.Dim > 0 {
		return true
	}
	if a.Dim < 0 {
		return false
	}
	return a.inNight()
}

func (a *App) inNight() bool {
	h := a.Now.Hour()
	if a.NightFrom > a.NightTo {
		return h >= a.NightFrom || h < a.NightTo
	}
	return h >= a.NightFrom && h < a.NightTo
}

func (a *App) goHome() {
	a.Action = nil
	a.OkHeld = false
	if a.wantNight() && a.Mono > a.WakeUntil {
		a.Screen = scrNight
	} else {
		a.Screen = scrHome
	}
	a.IdleAt = a.Mono
}

func (a *App) setSnap(s *Snapshot, err error) {
	if err != nil || s == nil {
		a.Fails++
		if a.linkDown() && a.Screen != scrCamera && a.Screen != scrCalib {
			a.Screen = scrBang
		}
		a.paint()
		return
	}
	a.Fails = 0
	a.Snap = s
	a.LastOK = a.Mono
	a.keepLocalRec()
	a.keepHold()
	if a.Screen == scrConnecting || a.Screen == scrBang || a.Screen == scrBoot || a.Screen == scrGrey {
		a.goHome()
	}
	a.noteAlerts()
	a.noteRec()
	a.paint()
}

func (a *App) noteRec() {
	if a.Snap == nil {
		return
	}
	for i := range a.Snap.Tiles {
		c := a.Snap.Tiles[i].Camera
		if c != nil && c.Recording {
			if c.Mode == "audio" || c.Mode == "av" {
				a.RecMode = c.Mode
			}
			a.RecBase = c.ElapsedS
			a.RecAt = a.Mono
			return
		}
	}
	a.RecMode = ""
}

// keepLocalRec holds a tap for a few minutes. The collector learns about a
// clip from the Pi's health poll, which can be a minute behind.
func (a *App) keepLocalRec() {
	if a.Snap == nil {
		return
	}
	for i := range a.Snap.Tiles {
		t := &a.Snap.Tiles[i]
		c := t.Camera
		if c == nil {
			continue
		}
		if a.Mono > a.RecLocalUntil {
			if c.Recording && (c.Mode == "audio" || c.Mode == "av") {
				a.RecMode = c.Mode
			}
			return
		}
		if a.RecMode == "" {
			c.Recording = false
			c.Mode = ""
			c.Phase = "idle"
			if t.Big == "REC" || t.Big == "AUD" {
				t.Big = "ready"
			}
			if t.State == "crit" {
				t.State = "idle"
			}
			return
		}
		el := 0
		if a.RecAt > 0 {
			el = int((a.Mono - a.RecAt) / time.Second)
		}
		c.Recording = true
		c.Mode = a.RecMode
		c.Phase = "recording"
		c.ElapsedS = el
		t.State = "crit"
		if a.RecMode == "audio" {
			t.Big = "AUD"
		} else {
			t.Big = "REC"
		}
		return
	}
}

func (a *App) recMode() string {
	if a.Snap != nil {
		for _, t := range a.Snap.Tiles {
			if t.Camera != nil && t.Camera.Recording {
				if t.Camera.Mode == "audio" || t.Camera.Mode == "av" {
					return t.Camera.Mode
				}
				if a.RecMode == "audio" || a.RecMode == "av" {
					return a.RecMode
				}
				return "av"
			}
		}
	}
	if a.Mono <= a.RecLocalUntil {
		return a.RecMode
	}
	return ""
}

func (a *App) camElapsed() int {
	t := a.cur()
	if t == nil || t.Camera == nil || !t.Camera.Recording {
		return 0
	}
	el := t.Camera.ElapsedS
	if a.RecAt > 0 {
		extra := int((a.Mono - a.RecAt) / time.Second)
		if extra > 0 {
			el = a.RecBase + extra
		}
	}
	return el
}

func (a *App) noteAlerts() {
	if a.Snap == nil {
		return
	}
	if a.Snap.Summary.Crit > 0 && a.Screen == scrNight {
		a.WakeUntil = a.Mono + nightWake
		a.Screen = scrHome
		a.Flash = 3
	}
}

func (a *App) pointerDown(x, y int) {
	a.Down = true
	a.Press = image.Pt(x, y)
	a.Target = a.hit(x, y)
	a.paint()
}

func (a *App) pointerUp(x, y int) {
	id := a.hit(x, y)
	down := a.Target
	if a.Target == "lock" && rectDist(lockHit(), x, y) <= 36 {
		id = "lock"
	}
	if len(a.Target) > 4 && a.Target[:4] == "act:" && id != a.Target && a.nearAction(a.Target, x, y) {
		id = a.Target
	}
	fmt.Printf("touch %d,%d down=%s up=%s screen=%s\n", x, y, down, id, a.Screen)
	same := a.Down && id != "" && id == a.Target
	a.Down = false
	a.Target = ""
	if !same {
		a.paint()
		return
	}
	beep()
	a.tap(id)
	a.paint()
}

func (a *App) tap(id string) {
	a.IdleAt = a.Mono
	if id == "lock" {
		a.Locked = !a.Locked
		if a.Locked {
			a.toast("locked")
		} else {
			a.toast("open")
		}
		return
	}
	if a.Screen == scrNight {
		a.WakeUntil = a.Mono + nightWake
		a.ThemeNight = false
		a.Screen = scrHome
		return
	}
	switch a.Screen {
	case scrBang:
		a.Screen = scrGrey
	case scrCalib:
		a.calibTap(id)
	case scrHome, scrGrey:
		a.homeTap(id)
	case scrDetail:
		a.detailTap(id)
	case scrCamera:
		a.cameraTap(id)
	case scrConfirm:
		a.confirmTap(id)
	case scrSettings:
		a.settingsTap(id)
	case scrTemp:
		if id == "back" {
			a.goHome()
		}
	case scrBlank:
		a.WakeUntil = a.Mono + nightWake
		a.ThemeNight = false
		a.Screen = scrHome
	}
}

func (a *App) homeTap(id string) {
	if id == "summary" && a.Snap != nil && a.Snap.Summary.Worst != "" {
		if i := a.tileIndex(a.Snap.Summary.Worst); i >= 0 {
			a.openTile(i)
		}
		return
	}
	if id == "clock" {
		a.Screen = scrSettings
		return
	}
	if id == "temp" {
		a.Screen = scrTemp
		return
	}
	if len(id) > 5 && id[:5] == "tile:" {
		var i int
		for _, c := range id[5:] {
			i = i*10 + int(c-'0')
		}
		a.openTile(i)
	}
}

func (a *App) openTile(i int) {
	if a.Snap == nil || i < 0 || i >= len(a.Snap.Tiles) {
		return
	}
	a.Tile = i
	a.Page = 0
	t := a.Snap.Tiles[i]
	if t.Screen == "camera" || t.Camera != nil && t.ID == "camera" {
		a.Screen = scrCamera
		return
	}
	a.Screen = scrDetail
}

func (a *App) tileIndex(id string) int {
	if a.Snap == nil {
		return -1
	}
	for i, t := range a.Snap.Tiles {
		if t.ID == id {
			return i
		}
	}
	return -1
}

func (a *App) cur() *Tile {
	if a.Snap == nil || a.Tile < 0 || a.Tile >= len(a.Snap.Tiles) {
		return nil
	}
	return &a.Snap.Tiles[a.Tile]
}

func (a *App) detailTap(id string) {
	t := a.cur()
	if t == nil {
		a.goHome()
		return
	}
	switch id {
	case "back":
		a.goHome()
	case "page":
		if len(t.Pages) > 1 {
			a.Page = (a.Page + 1) % len(t.Pages)
		}
	default:
		if len(id) > 4 && id[:4] == "act:" {
			a.startAction(id[4:])
		}
	}
}

func (a *App) startAction(id string) {
	t := a.cur()
	if t == nil || a.Page >= len(t.Pages) {
		return
	}
	for i := range t.Pages[a.Page].Actions {
		act := &t.Pages[a.Page].Actions[i]
		if act.ID != id {
			continue
		}
		if !act.Enabled {
			if act.Why != "" {
				a.toast(act.Why)
			}
			return
		}
		if act.ID == "wake" {
			a.sendWake()
			return
		}
		if act.Confirm != nil {
			cp := *act
			a.Action = &cp
			a.Screen = scrConfirm
			// GPU taps send on the finger-up. The 0.7s arm stays on backup and wake,
			// where a brush of the screen used to start a job.
			wait := 700 * time.Millisecond
			if act.ID == "os_windows" || act.ID == "os_linux" || act.ID == "gpu_power" {
				wait = 0
			}
			a.ArmedAt = a.Mono + wait
			return
		}
		a.toast("Sending...")
	}
}

func (a *App) sendWake() {
	// After 23:00 goHome() is the night clock, and that screen draws no message.
	a.WakeUntil = a.Mono + 8*time.Second
	a.ThemeNight = false
	a.Screen = scrHome
	a.Action = nil
	a.IdleAt = a.Mono
	a.toast("magic packet sent")
	a.ToastUntil = a.Mono + 5*time.Second
	if a.Post != nil {
		go a.Post("wake")
	}
}

func (a *App) nearAction(id string, x, y int) bool {
	t := a.cur()
	if t == nil || a.Page >= len(t.Pages) {
		return false
	}
	acts := t.Pages[a.Page].Actions
	btns := pageActionButtons(t.ID, len(acts))
	for i, act := range acts {
		if i >= len(btns) || act.ID != id[4:] {
			continue
		}
		return rectDist(actionHitRect(btns[i]), x, y) <= 40
	}
	return false
}

func (a *App) confirmTap(id string) {
	switch id {
	case "cancel":
		a.OkHeld = false
		a.Action = nil
		a.Screen = scrDetail
	case "ok":
		if a.Mono < a.ArmedAt {
			a.OkHeld = true
			return
		}
		a.sendConfirm()
	}
}

func (a *App) sendConfirm() {
	a.OkHeld = false
	id := ""
	if a.Action != nil {
		id = a.Action.ID
	}
	fmt.Printf("confirm send %s\n", id)
	a.holdGPU(id)
	a.toast("sent")
	a.Action = nil
	a.Screen = scrDetail
	a.FetchSoon = true
	if id != "" && a.Post != nil {
		go a.Post(id)
	}
}

func (a *App) gpuTile() *Tile {
	if a.Snap == nil {
		return nil
	}
	for i := range a.Snap.Tiles {
		if a.Snap.Tiles[i].ID == "gpu" {
			return &a.Snap.Tiles[i]
		}
	}
	return nil
}

func gpuOS(t *Tile) string {
	if t == nil {
		return ""
	}
	for _, p := range t.Pages {
		for _, row := range p.Rows {
			if row.Label == "os" && row.Value != "" {
				return row.Value
			}
		}
	}
	return t.OS
}

func gpuPhase(v string) bool {
	switch v {
	case "starting", "draining", "rebooting", "waking", "poweroff", "retry", "switching":
		return true
	}
	return false
}

func (a *App) holdGPU(id string) {
	switch id {
	case "os_windows", "os_linux", "gpu_power":
	default:
		return
	}
	t := a.gpuTile()
	if t == nil {
		return
	}
	a.HoldID = id
	a.HoldFrom = gpuOS(t)
	a.HoldUntil = a.Mono + 20*time.Second
	paintGPUHold(t)
}

func (a *App) keepHold() {
	if a.HoldID == "" {
		return
	}
	if a.Mono >= a.HoldUntil || a.holdLanded() {
		a.HoldID = ""
		return
	}
	if t := a.gpuTile(); t != nil {
		paintGPUHold(t)
	}
}

func (a *App) holdLanded() bool {
	t := a.gpuTile()
	if t == nil {
		return false
	}
	osVal := gpuOS(t)
	if gpuPhase(osVal) {
		return true
	}
	for _, p := range t.Pages {
		for _, act := range p.Actions {
			if act.Why == "busy" {
				return true
			}
		}
	}
	switch a.HoldID {
	case "os_windows":
		return osVal == "windows" || t.OS == "windows"
	case "os_linux":
		return osVal == "linux" || t.OS == "linux"
	case "gpu_power":
		if a.HoldFrom == "off" {
			return osVal != "off" && osVal != "" && t.Big != "OFF"
		}
		return t.State == "off" || t.Big == "OFF" || osVal == "off"
	}
	return false
}

func paintGPUHold(t *Tile) {
	t.State = "busy"
	t.Big = "..."
	t.L2 = "starting"
	for pi := range t.Pages {
		for ri := range t.Pages[pi].Rows {
			if t.Pages[pi].Rows[ri].Label != "os" {
				continue
			}
			t.Pages[pi].Rows[ri].Value = "starting"
			t.Pages[pi].Rows[ri].State = "busy"
		}
		for ai := range t.Pages[pi].Actions {
			t.Pages[pi].Actions[ai].Enabled = false
			t.Pages[pi].Actions[ai].Why = "busy"
			t.Pages[pi].Actions[ai].Current = false
		}
	}
}

func (a *App) cameraTap(id string) {
	cam := a.cur()
	switch id {
	case "back":
		a.goHome()
	case "audio", "records":
		mode := "av"
		if id == "audio" {
			mode = "audio"
		}
		if a.LocalCam != nil {
			if err := a.LocalCam(mode); err != nil {
				a.toast(err.Error())
				return
			}
		}
		a.markRec(cam, mode)
		if mode == "audio" {
			a.toast("audio")
		} else {
			a.toast("records")
		}
	case "stop":
		if a.LocalCam != nil {
			_ = a.LocalCam("")
		}
		a.RecMode = ""
		a.RecLocalUntil = a.Mono + 3*time.Minute
		if cam != nil && cam.Camera != nil {
			cam.Camera.Recording = false
			cam.Camera.Mode = ""
			cam.Camera.Phase = "saved"
			cam.State = "idle"
			cam.Big = "ready"
		}
		a.toast("saved")
	}
}

func (a *App) markRec(cam *Tile, mode string) {
	a.RecMode = mode
	a.RecLocalUntil = a.Mono + 3*time.Minute
	a.RecBase = 0
	a.RecAt = a.Mono
	if cam == nil || cam.Camera == nil {
		return
	}
	cam.Camera.Recording = true
	cam.Camera.Mode = mode
	cam.Camera.Phase = "recording"
	cam.Camera.ElapsedS = 0
	cam.State = "crit"
	if mode == "audio" {
		cam.Big = "AUD"
	} else {
		cam.Big = "REC"
	}
}

func (a *App) calibTap(id string) {
	if id != "cross" {
		return
	}
	if a.CalStep < 4 {
		a.CalRaw[a.CalStep] = a.LastRaw
		a.CalStep++
		if a.CalStep == 4 && a.LastRaw != [2]int{} {
			hwCal = calFromPoints(a.CalRaw)
		}
		a.IdleAt = a.Mono
		return
	}
	x, y := mapCal(a.LastRaw[0], a.LastRaw[1], hwCal)
	if a.LastRaw != [2]int{} && (absInt(x-W/2) > 60 || absInt(y-H/2) > 60) {
		a.CalStep = 0
		a.toast("again")
		return
	}
	a.CalSaved = true
	saveCal(a)
	a.goHome()
}

func (a *App) toast(s string) {
	if s == "" {
		s = "ok"
	}
	a.Toast = s
	a.ToastUntil = a.Mono + 3*time.Second
}

func (a *App) holdClock(d time.Duration) {
	if a.Screen == scrHome && d >= 3*time.Second {
		a.Screen = scrCalib
		a.CalStep = 0
		a.IdleAt = a.Mono
		a.paint()
	}
}

func (a *App) ink() color.RGBA {
	if a.nightLook() {
		return nightInk()
	}
	return color.RGBA{255, 255, 255, 255}
}

func (a *App) settingsTap(id string) {
	switch id {
	case "back":
		a.goHome()
	case "dim":
		if a.wantNight() {
			a.Dim = -1
		} else {
			a.Dim = 1
		}
		a.WakeUntil = 0
	case "blank":
		a.Screen = scrBlank
	}
}

func (a *App) nightLook() bool {
	switch a.Screen {
	case scrBang, scrConnecting, scrBoot, scrCalib, scrBlank:
		return false
	}
	return a.wantNight()
}

func (a *App) bg() color.RGBA {
	if a.Screen == scrBang {
		return dayFill("crit")
	}
	return color.RGBA{0, 0, 0, 255}
}
