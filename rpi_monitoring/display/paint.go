package main

import (
	"fmt"
	"image"
	"image/color"
	"strings"
	"time"

	"golang.org/x/image/font"
	"golang.org/x/image/math/fixed"
)

func (a *App) put(face font.Face, s string, r image.Rectangle, c color.Color, center bool) {
	if face == nil || s == "" || r.Dx() < 2 || r.Dy() < 2 {
		return
	}
	shown := fitPx(face, s, r.Dx())
	if shown == "" {
		return
	}
	a.boxes = append(a.boxes, inkBox{R: r, S: shown, F: face})
	sub, ok := a.Img.SubImage(r).(*image.RGBA)
	if !ok {
		return
	}
	m := face.Metrics()
	w := font.MeasureString(face, shown).Ceil()
	x := r.Min.X
	if center {
		x = r.Min.X + (r.Dx()-w)/2
	}
	if x < r.Min.X {
		x = r.Min.X
	}
	lineH := m.Ascent.Ceil() + m.Descent.Ceil()
	y := r.Min.Y + m.Ascent.Ceil()
	if r.Dy() > lineH {
		y = r.Min.Y + (r.Dy()-lineH)/2 + m.Ascent.Ceil()
	}
	d := font.Drawer{Dst: sub, Src: &image.Uniform{c}, Face: face, Dot: fixed.P(x, y)}
	d.DrawString(shown)
}

func (a *App) fitFace(s string, maxW int, faces ...font.Face) font.Face {
	for _, f := range faces {
		if f != nil && font.MeasureString(f, s).Ceil() <= maxW {
			return f
		}
	}
	return faces[len(faces)-1]
}

func (a *App) paint() {
	a.dirty = true
	a.boxes = nil
	fill(a.Img, a.Img.Bounds(), a.bg())
	ink := a.ink()
	switch a.Screen {
	case scrBoot:
		a.stackCenter(ink, 70, []stackLine{{a.F.sans22, "lcd-monitor"}, {a.F.sans14, "dante-pi"}})
	case scrConnecting:
		grey := color.RGBA{120, 120, 120, 255}
		a.stackCenter(grey, 80, []stackLine{{a.F.sans22, "link"}})
	case scrBang:
		white := color.RGBA{255, 255, 255, 255}
		lines := []stackLine{{a.F.mono48, "!"}, {a.F.sans22, "no link"}}
		a.stackCenter(white, 36, lines)
	case scrBlank:
	case scrNight:
		a.put(a.F.mono48, a.Now.Format("15:04"), image.Rect(8, 70, W-8, 170), nightInk(), true)
		if a.recording() {
			a.put(a.F.sans11, "REC", image.Rect(W-52, 8, W-8, 8+faceH(a.F.sans11)), nightInk(), true)
		}
	case scrCalib:
		a.paintCalib(ink)
	case scrHome, scrGrey:
		a.paintHome(ink)
	case scrDetail:
		a.paintDetail(ink, false)
	case scrConfirm:
		a.paintDetail(ink, true)
		a.paintConfirm()
	case scrCamera:
		a.paintCamera(ink)
	case scrSettings:
		a.paintSettings(ink)
	case scrTemp:
		a.paintTemp(ink)
	}
	if a.Toast != "" && a.Screen != scrBang && a.Screen != scrNight && a.Screen != scrBlank {
		a.paintToast()
	}
}

type stackLine struct {
	face font.Face
	text string
}

func (a *App) stackCenter(c color.Color, y int, lines []stackLine) {
	for _, ln := range lines {
		h := faceH(ln.face) + 4
		a.put(ln.face, ln.text, image.Rect(8, y, W-8, y+h), c, true)
		y += h
	}
}

func (a *App) recording() bool {
	return a.recMode() != ""
}

func (a *App) recWord() string {
	switch a.recMode() {
	case "audio":
		return "AUD"
	case "av":
		return "REC"
	default:
		return ""
	}
}

func (a *App) paintHome(ink color.Color) {
	fill(a.Img, image.Rect(0, 0, W, statusH), color.RGBA{0, 0, 0, 255})
	if a.Toast != "" {
		r := image.Rect(4, 0, W-4, statusH)
		if a.recMode() != "" {
			r.Max.X = recRect().Min.X - 4
		}
		a.put(a.F.sans14, a.Toast, r, ink, true)
	} else {
		a.put(a.F.sans14, a.Now.Format("15:04"), clockRect(), ink, false)
		sum, sumCol := a.statusLine()
		a.put(a.F.sans14, sum, statusSummaryRect(), sumCol, true)
	}
	if word := a.recWord(); word != "" {
		a.put(a.F.sans14, word, recRect(), color.RGBA{255, 80, 80, 255}, true)
	}
	if a.Toast == "" && a.Snap != nil && a.Snap.TempIn != "" {
		tc := ink
		if a.Snap.WeatherAlert == "severe" {
			tc = metricInk("crit")
		} else if a.nightLook() {
			tc = nightInk()
		}
		a.put(a.F.sans14, a.Snap.TempIn, outTempRect(), tc, true)
	}
	if a.Snap == nil {
		return
	}
	white := color.RGBA{255, 255, 255, 255}
	for i, t := range a.Snap.Tiles {
		if i >= 8 {
			break
		}
		r := tileRect(i)
		col := dayFill(t.State)
		if a.nightLook() || a.Screen == scrGrey {
			col = color.RGBA{20, 20, 20, 255}
		}
		pressed := a.Down && a.Target == fmt.Sprintf("tile:%d", i)
		if pressed {
			col = color.RGBA{255, 255, 255, 255}
		}
		fill(a.Img, r, col)
		fg := white
		if a.nightLook() || a.Screen == scrGrey {
			fg = nightInk()
			if a.Screen == scrGrey {
				fg = color.RGBA{160, 160, 160, 255}
			}
		}
		if pressed {
			fg = color.RGBA{0, 0, 0, 255}
		}
		a.paintTile(r, t, fg)
	}
}

func (a *App) lockBox() image.Rectangle {
	if a.Screen == scrDetail {
		if t := a.cur(); t != nil && bigButtons(t.ID) {
			return gpuLockRect()
		}
	}
	return lockRect()
}

func (a *App) paintLock() {
	r := a.lockBox()
	fill(a.Img, r, color.RGBA{0, 0, 0, 255})
	ink := color.RGBA{220, 220, 220, 255}
	if a.Locked {
		ink = color.RGBA{250, 204, 21, 255}
	}
	drawLock(a.Img, r, ink, a.Locked)
}

func drawLock(dst *image.RGBA, r image.Rectangle, c color.Color, closed bool) {
	body := image.Rect(r.Min.X+9, r.Min.Y+18, r.Max.X-9, r.Max.Y-6)
	fill(dst, body, c)
	left, right := r.Min.X+11, r.Max.X-12
	top, neck := r.Min.Y+7, r.Min.Y+18
	for i := 0; i < 3; i++ {
		line(dst, image.Pt(left+i, top), image.Pt(left+i, neck), c)
		line(dst, image.Pt(left, top+i), image.Pt(right, top+i), c)
		if closed {
			line(dst, image.Pt(right-i, top), image.Pt(right-i, neck), c)
		} else {
			line(dst, image.Pt(right-i, top), image.Pt(right-i, top+8), c)
		}
	}
	if closed {
		fill(dst, image.Rect(r.Min.X+16, r.Min.Y+22, r.Min.X+20, r.Min.Y+28), color.RGBA{0, 0, 0, 255})
	}
}

func metricInk(state string) color.Color {
	switch state {
	case "warn":
		return color.RGBA{251, 191, 36, 255}
	case "crit":
		return color.RGBA{248, 113, 113, 255}
	case "off", "stale", "grey", "gray":
		return color.RGBA{156, 163, 175, 255}
	case "busy":
		return color.RGBA{96, 165, 250, 255}
	default:
		return color.RGBA{74, 222, 128, 255}
	}
}

func (a *App) paintTile(r image.Rectangle, t Tile, fg color.Color) {
	const pad = 4
	x0, x1 := r.Min.X+pad, r.Max.X-pad
	nameH := faceH(a.F.sans14) + 2
	capH := faceH(a.F.sans14) + 2
	a.put(a.F.sans14, shortName(t.Label), image.Rect(x0, r.Min.Y+3, x1, r.Min.Y+3+nameH), fg, true)
	big := shortNum(t.Big)
	face := a.fitFace(big, x1-x0, a.F.mono32, a.F.mono24, a.F.sans22)
	top := r.Min.Y + 3 + nameH
	bot := r.Max.Y - 3 - capH
	a.put(face, big, image.Rect(x0, top, x1, bot), fg, true)
	a.put(a.F.sans14, tileCap(t), image.Rect(x0, r.Max.Y-3-capH, x1, r.Max.Y-3), fg, true)
}

func (a *App) statusLine() (string, color.Color) {
	grey := color.RGBA{156, 163, 175, 255}
	if a.Screen == scrGrey || a.Snap == nil {
		return "none", grey
	}
	if a.LastOK > 0 && a.Mono-a.LastOK >= staleAfter {
		m := int((a.Mono - a.LastOK) / time.Minute)
		if m < 1 {
			m = 1
		}
		return fmt.Sprintf("old %dm", m), grey
	}
	if a.Snap.Summary.Crit > 0 {
		return fmt.Sprintf("%d bad", a.Snap.Summary.Crit), color.RGBA{248, 113, 113, 255}
	}
	if a.Snap.Summary.Warn > 0 {
		return fmt.Sprintf("%d warn", a.Snap.Summary.Warn), color.RGBA{251, 191, 36, 255}
	}
	return "all ok", color.RGBA{74, 222, 128, 255}
}

func (a *App) paintDetail(ink color.Color, headerOnly bool) {
	t := a.cur()
	fill(a.Img, image.Rect(0, 0, W, headerH), dayFill("off"))
	if t != nil && !a.nightLook() {
		fill(a.Img, image.Rect(0, 0, W, headerH), dayFill(t.State))
	}
	white := color.RGBA{255, 255, 255, 255}
	a.put(a.F.sans22, "<", backRect(), white, true)
	title := "detail"
	pages := 1
	if t != nil {
		title = shortName(t.Label)
		if len(t.Pages) > 0 {
			pages = len(t.Pages)
		}
	}
	a.put(a.F.sans22, title, titleRect(), white, true)
	a.put(a.F.sans20, fmt.Sprintf("%d/%d", a.Page+1, pages), pageRect(), white, true)
	if headerOnly || t == nil || a.Page >= len(t.Pages) {
		if !headerOnly {
			a.paintLock()
		}
		return
	}
	p := t.Pages[a.Page]
	rows := append([]Row{}, p.Rows...)
	if t.ID == "pi" {
		val, st := "none", "crit"
		if a.CamOK {
			val, st = "ok", "ok"
		}
		rows = append(rows, Row{Label: "cam", Value: val, State: st})
		if !rowHas(rows, "temp") && t.Big != "" && t.Big != "--" && strings.Contains(strings.ToLower(t.Cap), "temp") {
			rows = append(rows, Row{Label: "temp", Value: t.Big, State: "ok"})
		}
		if rowHas(rows, "soc") {
			rows = hoistRow(rows, "soc")
		} else {
			rows = hoistRow(rows, "temp")
		}
	}
	dual := false
	for _, row := range rows {
		if row.Value2 != "" {
			dual = true
			break
		}
	}
	face := a.F.sans20
	pitch := faceH(face) + 1
	// GPU page 1 has five rows and a power button stacked on the lock.
	// The 20px face clips the health row. The 9-row pages already use 17px.
	if t.ID == "gpu" || len(rows) >= 9 {
		face = a.F.sans17
		pitch = 22
	}
	left := 8
	right := W - 8
	btns := pageActionButtons(t.ID, len(p.Actions))
	textStop := H - 2
	if t.ID == "gpu" && len(btns) > 0 {
		// Power is the right column. Rows stay to its left, above the lock row.
		right = btns[0].Min.X - 4
		textStop = gpuLockRect().Min.Y - 4
	} else if len(btns) > 0 && t.ID == "backup" {
		top := btns[0].Min.Y
		for _, b := range btns {
			if b.Min.Y < top {
				top = b.Min.Y
			}
		}
		textStop = top - 4
	} else if len(btns) > 0 {
		right = btns[0].Min.X - 6
	}
	y := headerH + 2
	if dual {
		hh := faceH(a.F.sans11)
		a.put(a.F.sans11, "now", image.Rect(dualNowX0, y, dualNowX1, y+hh), white, false)
		a.put(a.F.sans11, "prev", image.Rect(dualPrevX0, y, right, y+hh), white, false)
		y += hh + 1
	}
	n := 0
	for _, row := range rows {
		if n >= 9 || y+pitch > textStop {
			break
		}
		a.paintMetricRow(face, row, y, pitch, left, right, dual)
		y += pitch
		n++
	}
	if n == 0 {
		a.put(a.F.mono32, shortNum(t.Big), image.Rect(12, headerH+16, W-12, headerH+80), white, true)
	}
	for i, act := range p.Actions {
		if i >= len(btns) {
			break
		}
		a.paintAction(btns[i], act)
	}
	if !headerOnly {
		a.paintLock()
	}
}

func rowHas(rows []Row, label string) bool {
	for _, row := range rows {
		if row.Label == label && row.Value != "" && row.Value != "--" && row.Value != "off" {
			return true
		}
	}
	return false
}

func hoistRow(rows []Row, label string) []Row {
	var hit, rest []Row
	for _, row := range rows {
		if row.Label == label {
			hit = append(hit, row)
		} else {
			rest = append(rest, row)
		}
	}
	return append(hit, rest...)
}

func (a *App) paintMetricRow(face font.Face, row Row, y, pitch, left, right int, dual bool) {
	x1 := right
	lock := lockRect()
	if y < lock.Max.Y && y+pitch > lock.Min.Y && x1 > lock.Min.X-4 {
		x1 = lock.Min.X - 4
	}
	labelX1 := left + 110
	if labelX1 > x1-40 {
		labelX1 = left + (x1-left)/2
	}
	white := color.RGBA{255, 255, 255, 255}
	if !dual {
		a.put(face, row.Label, image.Rect(left, y, labelX1, y+pitch), white, false)
		a.put(face, row.Value, image.Rect(labelX1+4, y, x1, y+pitch), metricInk(row.State), false)
		return
	}
	a.put(face, row.Label, image.Rect(left, y, dualLabelX1, y+pitch), white, false)
	a.put(face, row.Value, image.Rect(dualNowX0, y, dualNowX1, y+pitch), metricInk(row.State), false)
	if row.Value2 != "" && dualPrevX0 < x1 {
		a.put(face, row.Value2, image.Rect(dualPrevX0, y, x1, y+pitch), metricInk(row.State2), false)
	}
}

func border(img *image.RGBA, r image.Rectangle, c color.Color) {
	fill(img, image.Rect(r.Min.X, r.Min.Y, r.Max.X, r.Min.Y+2), c)
	fill(img, image.Rect(r.Min.X, r.Max.Y-2, r.Max.X, r.Max.Y), c)
	fill(img, image.Rect(r.Min.X, r.Min.Y, r.Min.X+2, r.Max.Y), c)
	fill(img, image.Rect(r.Max.X-2, r.Min.Y, r.Max.X, r.Max.Y), c)
}

func actionFill(act Action) color.RGBA {
	if !act.Enabled && !act.Current {
		return dayFill("off")
	}
	switch act.Color {
	case "yellow":
		return dayFill("warn")
	case "green":
		return dayFill("ok")
	case "red":
		return dayFill("crit")
	case "blue":
		return dayFill("busy")
	case "grey":
		return dayFill("off")
	default:
		if !act.Enabled {
			return dayFill("off")
		}
		return dayFill("ok")
	}
}

func (a *App) paintAction(r image.Rectangle, act Action) {
	c := actionFill(act)
	fill(a.Img, r, c)
	if act.Current {
		border(a.Img, r, color.RGBA{255, 255, 255, 255})
	}
	white := color.RGBA{255, 255, 255, 255}
	face := a.actionFace(act.Label, r.Dx()-8, r.Dy())
	lines := buttonLines(act.Label)
	if r.Dy() < faceH(a.F.sans20)*2 || len(lines) <= 1 {
		a.put(face, act.Label, r.Inset(2), white, true)
		return
	}
	h := faceH(face)
	total := h*2 + 2
	y := r.Min.Y + (r.Dy()-total)/2
	if y < r.Min.Y {
		y = r.Min.Y
	}
	a.put(face, lines[0], image.Rect(r.Min.X+4, y, r.Max.X-4, y+h), white, true)
	y += h + 2
	a.put(face, lines[1], image.Rect(r.Min.X+4, y, r.Max.X-4, y+h), white, true)
}

func (a *App) actionFace(label string, width, height int) font.Face {
	// A tall button wraps onto two lines, so the face is sized to the longer line.
	samples := []string{label}
	if lines := buttonLines(label); len(lines) > 1 && height >= faceH(a.F.sans20)*2 {
		samples = lines
	}
	for _, face := range []font.Face{a.F.sans22, a.F.sans20, a.F.sans17, a.F.sans11} {
		ok := true
		for _, s := range samples {
			if font.MeasureString(face, s).Ceil() > width {
				ok = false
				break
			}
		}
		if ok {
			return face
		}
	}
	return a.F.sans11
}

func buttonLines(label string) []string {
	f := strings.Fields(label)
	if len(f) <= 1 {
		return f
	}
	return []string{f[0], strings.Join(f[1:], " ")}
}

func (a *App) paintConfirm() {
	panel := confirmPanel()
	fill(a.Img, panel, color.RGBA{12, 12, 12, 255})
	a.dropBoxes(panel)
	title, verb := "Sure?", "OK"
	if a.Action != nil && a.Action.Confirm != nil {
		title = shortTitle(a.Action.Confirm.Title)
		if a.Action.Confirm.Verb != "" {
			verb = shortWord(a.Action.Confirm.Verb)
		}
	}
	white := color.RGBA{255, 255, 255, 255}
	y := panel.Min.Y + 28
	th := faceH(a.F.sans22) + 8
	a.put(a.F.sans22, title, image.Rect(panel.Min.X+8, y, panel.Max.X-8, y+th), white, true)
	cancel, okb := confirmButtons()
	fill(a.Img, cancel, dayFill("off"))
	oc := dayFill("ok")
	if a.Mono < a.ArmedAt {
		oc = dayFill("off")
	}
	fill(a.Img, okb, oc)
	a.put(a.F.sans22, "No", cancel.Inset(4), white, true)
	a.put(a.F.sans22, verb, okb.Inset(4), white, true)
}

func (a *App) dropBoxes(cover image.Rectangle) {
	kept := a.boxes[:0]
	for _, b := range a.boxes {
		if b.R.Intersect(cover).Empty() {
			kept = append(kept, b)
		}
	}
	a.boxes = kept
}

func (a *App) paintToast() {
	if a.Screen == scrHome || a.Screen == scrGrey {
		return
	}
	r := titleRect()
	fill(a.Img, r, color.RGBA{0, 0, 0, 255})
	a.dropBoxes(r)
	a.put(a.F.sans14, shortWord(a.Toast), r, color.RGBA{255, 255, 255, 255}, true)
}

func (a *App) paintCamera(ink color.Color) {
	fill(a.Img, image.Rect(0, 0, W, headerH), color.RGBA{0, 0, 0, 255})
	a.put(a.F.sans22, "<", backRect(), ink, true)
	a.put(a.F.sans22, "CAM", titleRect(), ink, true)
	cam := &Camera{Phase: "idle", MaxS: 1800, Note: "live view pauses while recording"}
	if t := a.cur(); t != nil && t.Camera != nil {
		cam = t.Camera
	}
	phase := cam.Phase
	if phase == "" {
		if cam.Recording {
			phase = "recording"
		} else {
			phase = "idle"
		}
	}
	el := a.camElapsed()
	mm, ss := el/60, el%60
	a.put(a.F.mono48, fmt.Sprintf("%02d:%02d", mm, ss), image.Rect(8, headerH+6, W-8, headerH+78), ink, true)
	kind := a.recMode()
	if phase != "recording" && phase != "starting" {
		kind = ""
	}
	a.camKey(audioButton(), "AUDIO", kind == "audio")
	a.camKey(recordsButton(), "RECORDS", kind == "av")
	a.paintLock()
}

func (a *App) camKey(r image.Rectangle, label string, on bool) {
	bc := dayFill("ok")
	if on {
		bc = dayFill("crit")
		label = "STOP"
	}
	fill(a.Img, r, bc)
	a.put(a.F.sans20, label, r.Inset(4), color.RGBA{255, 255, 255, 255}, true)
}

func (a *App) paintSettings(ink color.Color) {
	white := color.RGBA{255, 255, 255, 255}
	a.put(a.F.sans22, "<", backRect(), white, true)
	a.put(a.F.sans22, "SET", titleRect(), white, true)
	dim := dimButton()
	blank := blankButton()
	fill(a.Img, dim, dayFill("idle"))
	fill(a.Img, blank, dayFill("off"))
	label := "Dim off"
	if a.wantNight() {
		label = "Dim on"
		fill(a.Img, dim, dayFill("ok"))
	}
	a.put(a.F.sans22, label, dim.Inset(6), white, true)
	a.put(a.F.sans22, "Blank", blank.Inset(6), white, true)
	a.paintLock()
}

func (a *App) paintTemp(ink color.Color) {
	white := color.RGBA{255, 255, 255, 255}
	grey := color.RGBA{156, 163, 175, 255}
	a.put(a.F.sans22, "<", backRect(), white, true)
	a.put(a.F.sans22, "TEMP", titleRect(), white, true)
	y := headerH + 1
	hh := faceH(a.F.sans14)
	stop := lockRect().Min.Y - 2
	// Right column stays the device list, same size and place as before.
	a.put(a.F.sans14, "devices", image.Rect(168, y, W-8, y+hh), grey, false)
	ry := y + hh + 6
	lh := faceH(a.F.sans20) + 1
	for _, row := range a.tempLines() {
		if ry+lh > stop {
			break
		}
		a.put(a.F.sans20, row[0], image.Rect(168, ry, 236, ry+lh), white, false)
		a.put(a.F.sans20, row[1], image.Rect(240, ry, W-4, ry+lh), white, false)
		ry += lh
	}
	// Left column is two blocks: the room sensor, then the internet forecast.
	a.put(a.F.sans14, "sensor", image.Rect(8, y, 160, y+hh), grey, false)
	ly := a.paintMeter(a.sensorLines(), "sensor", y+hh+1, stop)
	ly += 2
	if ly+hh < stop {
		a.put(a.F.sans14, "weather", image.Rect(8, ly, 160, ly+hh), grey, false)
		a.paintMeter(a.weatherLines(), "weather", ly+hh+2, stop)
	}
	a.paintLock()
}

func weatherLevel(a *App) string {
	if a.Snap == nil {
		return ""
	}
	if a.Snap.WeatherAlert == "severe" || a.Snap.WeatherLevel == "crit" {
		return "crit"
	}
	if a.Snap.WeatherAlert == "warn" || a.Snap.WeatherLevel == "warn" {
		return "warn"
	}
	return ""
}

func (a *App) meterLevel(kind, label string) string {
	if a.Snap == nil {
		return ""
	}
	if kind == "sensor" && a.Snap.Sensor != nil {
		s := a.Snap.Sensor
		switch label {
		case "temp":
			return s.Level
		case "humid":
			return s.HumLevel
		case "hPa":
			return s.PressLevel
		case "gas":
			return s.GasLevel
		}
	}
	if kind == "weather" {
		switch label {
		case "temp":
			return weatherLevel(a)
		case "humid":
			return a.Snap.WeatherHumLevel
		case "hPa":
			return a.Snap.WeatherPressLevel
		}
	}
	return ""
}

func levelInk(level string, normal color.Color) color.Color {
	switch level {
	case "ok":
		return metricInk("ok")
	case "warn":
		return metricInk("warn")
	case "crit", "severe":
		return metricInk("crit")
	default:
		return normal
	}
}

func (a *App) paintMeter(lines [][2]string, kind string, y, stop int) int {
	white := color.RGBA{255, 255, 255, 255}
	lh := faceH(a.F.sans14)
	for _, ln := range lines {
		if ln[1] == "" || y+lh > stop {
			continue
		}
		col := levelInk(a.meterLevel(kind, ln[0]), white)
		a.put(a.F.sans14, ln[0], image.Rect(8, y, 52, y+lh), white, false)
		a.put(a.F.sans14, ln[1], image.Rect(54, y, 160, y+lh), col, false)
		y += lh
	}
	return y
}

func (a *App) weatherLines() [][2]string {
	if a.Snap == nil {
		return nil
	}
	var out [][2]string
	if a.Snap.TempOut != "" {
		out = append(out, [2]string{"temp", a.Snap.TempOut})
	}
	if a.Snap.Humidity != "" {
		out = append(out, [2]string{"humid", a.Snap.Humidity})
	}
	if a.Snap.Pressure != "" {
		out = append(out, [2]string{"hPa", a.Snap.Pressure})
	}
	return out
}

func (a *App) sensorLines() [][2]string {
	if a.Snap == nil || a.Snap.Sensor == nil {
		return nil
	}
	s := a.Snap.Sensor
	var out [][2]string
	if s.Temp != "" {
		out = append(out, [2]string{"temp", s.Temp})
	}
	if s.Humidity != "" {
		out = append(out, [2]string{"humid", s.Humidity})
	}
	if s.Pressure != "" {
		out = append(out, [2]string{"hPa", s.Pressure})
	}
	if s.Gas != "" {
		out = append(out, [2]string{"gas", s.Gas})
	}
	return out
}

func tileHasLabel(t Tile, label string) bool {
	for _, p := range t.Pages {
		for _, r := range p.Rows {
			if r.Label == label {
				return true
			}
		}
	}
	return false
}

func (a *App) tempLines() [][2]string {
	if a.Snap == nil {
		return nil
	}
	var out [][2]string
	for _, t := range a.Snap.Tiles {
		for _, p := range t.Pages {
			for _, r := range p.Rows {
				name := ""
				switch r.Label {
				case "temp":
					// The Pi temp row is the room sensor once a soc row exists.
					if t.ID == "pi" && tileHasLabel(t, "soc") {
						continue
					}
					name = shortName(t.Label)
				case "soc":
					name = "PI"
				case "cpu temp":
					name = "CGPU"
				case "gpu temp":
					name = "GPU"
				}
				if name != "" && r.Value != "" && r.Value != "--" && r.Value != "off" {
					out = append(out, [2]string{name, r.Value})
				}
			}
		}
	}
	return out
}

func (a *App) paintCalib(ink color.Color) {
	if a.CalStep != 4 {
		a.put(a.F.sans22, "tap", image.Rect(90, 100, W-90, 136), ink, true)
	}
	pts := []image.Point{{20, 20}, {W - 20, 20}, {20, H - 20}, {W - 20, H - 20}, {W / 2, H / 2}}
	if a.CalStep >= len(pts) {
		return
	}
	p := pts[a.CalStep]
	line(a.Img, image.Pt(p.X-8, p.Y), image.Pt(p.X+8, p.Y), ink)
	line(a.Img, image.Pt(p.X, p.Y-8), image.Pt(p.X, p.Y+8), ink)
}

func (a *App) hit(x, y int) string {
	p := image.Pt(x, y)
	switch a.Screen {
	case scrCalib:
		return "cross"
	case scrBang:
		return "bang"
	case scrBlank:
		return "blank"
	case scrNight:
		return "night"
	case scrConfirm:
		// The right half of the bottom band is OK, including the bezel past the drawn button.
		// A tap on the text stays. Outside the panel still leaves.
		cancel, okb := confirmButtons()
		if p.Y >= cancel.Min.Y-8 {
			if p.X >= W/2 {
				return "ok"
			}
			return "cancel"
		}
		if p.In(okb) {
			return "ok"
		}
		if p.In(cancel) || !p.In(confirmPanel()) {
			return "cancel"
		}
		return ""
	case scrCamera:
		if p.In(lockHit()) {
			return "lock"
		}
		if p.In(image.Rect(0, 0, 90, headerH)) {
			return "back"
		}
		kind := a.recMode()
		if p.In(audioButton()) {
			if kind == "audio" {
				return "stop"
			}
			return "audio"
		}
		if p.In(recordsButton()) {
			if kind == "av" {
				return "stop"
			}
			return "records"
		}
	case scrDetail:
		t := a.cur()
		if t != nil && bigButtons(t.ID) {
			// The controls are the drawn rectangles. The wide lock corner
			// used to sit on top of the button beside it and eat the tap.
			if a.Page < len(t.Pages) {
				acts := t.Pages[a.Page].Actions
				btns := pageActionButtons(t.ID, len(acts))
				for i, act := range acts {
					if i < len(btns) && p.In(btns[i]) {
						return "act:" + act.ID
					}
				}
			}
			if p.In(gpuLockRect()) {
				return "lock"
			}
		} else if p.In(lockHit()) {
			return "lock"
		}
		if t != nil && !bigButtons(t.ID) && a.Page < len(t.Pages) {
			acts := t.Pages[a.Page].Actions
			btns := pageActionButtons(t.ID, len(acts))
			for i, act := range acts {
				if i >= len(btns) {
					break
				}
				if p.In(actionHitRect(btns[i])) {
					return "act:" + act.ID
				}
			}
		}
		if (t == nil || !bigButtons(t.ID)) && p.In(lockHit()) {
			return "lock"
		}
		// The drawn header is 34px. A finger lands below it.
		// On the GPU screen the power button is under the page number, so that hit stays in the header.
		backH := headerH + 44
		if t != nil && t.ID == "gpu" {
			backH = headerH
		}
		if p.In(image.Rect(0, 0, 100, backH)) {
			return "back"
		}
		if p.In(image.Rect(W-100, 0, W, backH)) {
			return "page"
		}
	case scrSettings:
		if p.In(lockHit()) {
			return "lock"
		}
		if p.In(image.Rect(0, 0, 90, headerH)) {
			return "back"
		}
		if p.In(dimButton()) {
			return "dim"
		}
		if p.In(blankButton()) {
			return "blank"
		}
		return ""
	case scrTemp:
		if p.In(lockHit()) {
			return "lock"
		}
		if p.In(image.Rect(0, 0, 90, headerH)) {
			return "back"
		}
		return ""
	case scrHome, scrGrey:
		if a.Toast == "" && p.In(clockHit()) {
			return "clock"
		}
		if a.Toast == "" && p.In(outTempRect()) {
			return "temp"
		}
		if p.In(statusSummaryRect()) {
			return "summary"
		}
		if a.Snap != nil {
			n := len(a.Snap.Tiles)
			if n > 8 {
				n = 8
			}
			if i := nearestTile(x, y, n); i >= 0 {
				return fmt.Sprintf("tile:%d", i)
			}
		}
	}
	return ""
}

func shortName(s string) string {
	switch strings.ToUpper(strings.TrimSpace(s)) {
	case "RACOON":
		return "RAC"
	case "WORKER":
		return "WRK"
	case "EATERIA":
		return "EAT"
	case "BACKUP":
		return "BAK"
	case "NETWORK":
		return "NET"
	case "CAMERA":
		return "CAM"
	default:
		return shortWord(s)
	}
}

func shortWord(s string) string {
	s = strings.Trim(strings.TrimSpace(s), ".!?")
	if s == "" {
		return ""
	}
	if i := strings.IndexAny(s, " \t"); i > 0 {
		s = s[:i]
	}
	switch strings.ToLower(s) {
	case "starting", "start":
		return "Start"
	case "stopping", "stop":
		return "Stop"
	case "recording":
		return "Rec"
	}
	if rs := []rune(s); len(rs) > 6 {
		return string(rs[:6])
	}
	return s
}

func tileCap(t Tile) string {
	switch t.State {
	case "off":
		return "off"
	case "busy":
		// Blue is only the tile color. On Windows the caption stays the watts.
		if t.ID == "gpu" {
			if w := strings.TrimSpace(t.L2); len(w) > 1 && w[0] >= '0' && w[0] <= '9' && strings.HasSuffix(w, "W") {
				return w
			}
		}
		return "busy"
	}
	c := shortWord(t.Cap)
	switch strings.ToLower(c) {
	case "", "since", "last", "wan", "on":
		c = ""
	}
	if c == "" {
		c = shortWord(t.L2)
	}
	switch strings.ToLower(c) {
	case "", "since", "last", "wan", "on":
		if t.State == "warn" || t.State == "crit" {
			return "bad"
		}
		return ""
	}
	return c
}

func shortNum(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.IndexAny(s, " \t"); i > 0 {
		s = s[:i]
	}
	if i := strings.IndexByte(s, '%'); i >= 0 {
		return s[:i+1]
	}
	return s
}

func shortTitle(s string) string {
	s = strings.TrimRight(strings.TrimSpace(s), "?")
	f := strings.Fields(s)
	if len(f) == 0 {
		return "Sure?"
	}
	if len(f) == 1 {
		return f[0] + "?"
	}
	return f[0] + " " + f[1] + "?"
}

func fit(s string, n int) string {
	if len(s) <= n {
		return s
	}
	if n <= 1 {
		return ""
	}
	return s[:n-1] + "."
}
