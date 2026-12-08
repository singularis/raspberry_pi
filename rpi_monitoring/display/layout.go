package main

import (
	"image"

	"golang.org/x/image/font"
)

const (
	statusH = 22
	tileW   = 76
	tileH   = 104
	gap     = 4
	marginX = 2
	gridY   = 26
)

func tileRect(i int) image.Rectangle {
	col, row := i%4, i/4
	x := marginX + col*(tileW+gap)
	y := gridY + row*(tileH+gap)
	return image.Rect(x, y, x+tileW, y+tileH)
}

func statusSummaryRect() image.Rectangle {
	return image.Rect(82, 0, 168, statusH)
}

func lockRect() image.Rectangle {
	return image.Rect(W-44, H-44, W-4, H-4)
}

// gpuSide is the short side of the four GPU controls.
// The panel is 320×240. At 40px the power column was a 40×154 strip, and
// WINDOWS and LINUX were 40px tall with ~50px of empty panel above them, so a
// finger landed in the gap or on the lock corner. 64px is 8/5 of that and
// still clears five 22px rows, which end at y=146.
const gpuSide = 64

// gpuWordPx is the drawn advance of WINDOWS and LINUX. backupWordPx is the
// wider line of Wake/GPU and Run/backup. measureControlWords fills both from
// the largest face that still leaves 8px of padding on each button.
var gpuWordPx struct{ win, lin int }
var backupWordPx struct{ run, wake int }

func measureControlWords(f *faces) {
	usable := gpuOsUsable()
	for _, face := range []font.Face{f.sans22, f.sans20, f.sans17} {
		w := font.MeasureString(face, "WINDOWS").Ceil()
		l := font.MeasureString(face, "LINUX").Ceil()
		if w+l+16 <= usable {
			gpuWordPx.win, gpuWordPx.lin = w, l
			break
		}
	}
	if gpuWordPx.win < 1 {
		gpuWordPx.win = font.MeasureString(f.sans17, "WINDOWS").Ceil()
		gpuWordPx.lin = font.MeasureString(f.sans17, "LINUX").Ceil()
	}
	for _, face := range []font.Face{f.sans22, f.sans20, f.sans17} {
		run := labelPx(face, "Run backup")
		wake := labelPx(face, "Wake GPU")
		if run+wake+16 <= usable {
			backupWordPx.run, backupWordPx.wake = run, wake
			return
		}
	}
	backupWordPx.run = labelPx(f.sans17, "Run backup")
	backupWordPx.wake = labelPx(f.sans17, "Wake GPU")
}

func labelPx(face font.Face, label string) int {
	lines := buttonLines(label)
	if len(lines) == 0 {
		return font.MeasureString(face, label).Ceil()
	}
	w := 0
	for _, ln := range lines {
		if n := font.MeasureString(face, ln).Ceil(); n > w {
			w = n
		}
	}
	return w
}

func splitPad(usable, leftPx, rightPx int) (leftW, rightW int) {
	extra := usable - leftPx - rightPx
	leftW = leftPx + extra/2
	if extra < 0 {
		leftW = usable * leftPx / (leftPx + rightPx)
	}
	if leftW < 1 {
		leftW = 1
	}
	if leftW > usable-1 {
		leftW = usable - 1
	}
	return leftW, usable - leftW
}

func bigButtons(id string) bool {
	return id == "gpu" || id == "backup"
}

func gpuOsUsable() int {
	gap := 6
	rowLeft := 8
	rowRight := gpuLockRect().Min.X - gap
	return rowRight - rowLeft - gap
}

func gpuLockRect() image.Rectangle {
	return image.Rect(W-4-gpuSide, H-4-gpuSide, W-4, H-4)
}

func lockHit() image.Rectangle {
	return image.Rect(W-78, H-78, W, H)
}

func clockRect() image.Rectangle {
	return image.Rect(4, 0, 78, statusH)
}

// clockHit is taller than the drawn time. The bar is 22px and a finger lands below it.
func clockHit() image.Rectangle {
	r := clockRect()
	return image.Rect(0, 0, r.Max.X+8, r.Max.Y+36)
}

func recRect() image.Rectangle {
	return image.Rect(172, 0, 228, statusH)
}

func outTempRect() image.Rectangle {
	return image.Rect(232, 0, W-4, statusH)
}

func dimButton() image.Rectangle {
	return image.Rect(16, 70, W-16, 130)
}

func blankButton() image.Rectangle {
	return image.Rect(16, 146, W-16, lockRect().Min.Y-8)
}

// actionButtons is the right-hand column on a detail page, above the lock.
func actionButtons(n int) []image.Rectangle {
	return pageActionButtons("", n)
}

// pageActionButtons puts the backup actions under the text. Other pages keep the right column.
func pageActionButtons(id string, n int) []image.Rectangle {
	if id == "gpu" {
		// Order is power, Windows, Linux. Power sits on the lock.
		// Windows and Linux share the lock row, same as backup's Run / Wake.
		if n > 3 {
			n = 3
		}
		if n < 1 {
			return nil
		}
		lock := gpuLockRect()
		gap := 6
		// Power matches the lock: 64 wide, from under the page number down to it.
		power := image.Rect(lock.Min.X, headerH+2, lock.Max.X, lock.Min.Y-gap)
		// WINDOWS and LINUX share the lock row. Widths are the measured word
		// pixels plus the same leftover, so each label has equal padding.
		rowLeft := 8
		rowRight := lock.Min.X - gap
		usable := rowRight - rowLeft - gap
		winPx, linPx := gpuWordPx.win, gpuWordPx.lin
		if winPx < 1 || linPx < 1 {
			winPx, linPx = 99, 58
		}
		winW, _ := splitPad(usable, winPx, linPx)
		windows := image.Rect(rowLeft, lock.Min.Y, rowLeft+winW, lock.Max.Y)
		linux := image.Rect(windows.Max.X+gap, lock.Min.Y, rowRight, lock.Max.Y)
		out := make([]image.Rectangle, n)
		out[0] = power
		if n > 1 {
			out[1] = windows
		}
		if n > 2 {
			out[2] = linux
		}
		return out
	}
	if n > 2 {
		n = 2
	}
	if n < 1 {
		return nil
	}
	if id == "backup" {
		// Same row as WINDOWS and LINUX: 64px tall, on the 64px lock.
		// Run backup is the wider word, so it takes the left. Wake sits on the lock.
		lock := gpuLockRect()
		gap := 6
		rowLeft := 8
		rowRight := lock.Min.X - gap
		usable := rowRight - rowLeft - gap
		runPx, wakePx := backupWordPx.run, backupWordPx.wake
		if runPx < 1 || wakePx < 1 {
			runPx, wakePx = 90, 67
		}
		runW, _ := splitPad(usable, runPx, wakePx)
		run := image.Rect(rowLeft, lock.Min.Y, rowLeft+runW, lock.Max.Y)
		wake := image.Rect(run.Max.X+gap, lock.Min.Y, rowRight, lock.Max.Y)
		out := make([]image.Rectangle, n)
		if n == 1 {
			out[0] = image.Rect(rowLeft, lock.Min.Y, rowRight, lock.Max.Y)
			return out
		}
		out[0] = wake
		out[1] = run
		return out
	}
	x0, x1 := 222, W-6
	y0 := headerH + 8
	y1 := lockRect().Min.Y - 8
	gap := 8
	h := (y1 - y0 - gap*(n-1)) / n
	out := make([]image.Rectangle, n)
	for i := 0; i < n; i++ {
		y := y0 + i*(h+gap)
		out[i] = image.Rect(x0, y, x1, y+h)
	}
	return out
}

// actionHitRect is wider than the drawn button so a tap on the right edge still counts.
func actionHitRect(r image.Rectangle) image.Rectangle {
	x := r.Min.X - 36
	if x < 0 {
		x = 0
	}
	y0 := r.Min.Y - 12
	if y0 < headerH {
		y0 = headerH
	}
	return image.Rect(x, y0, W, r.Max.Y+12)
}

const headerH = 34

// Eateria today / yesterday columns. The gaps are the empty space between them.
const (
	dualLabelX1 = 112
	dualNowX0   = 148
	dualNowX1   = 196
	dualPrevX0  = 236
)

func backRect() image.Rectangle  { return image.Rect(2, 2, 40, headerH) }
func titleRect() image.Rectangle { return image.Rect(44, 2, W-48, headerH) }
func pageRect() image.Rectangle  { return image.Rect(W-42, 2, W-4, headerH) }

func audioButton() image.Rectangle   { return image.Rect(8, 120, 154, 188) }
func recordsButton() image.Rectangle { return image.Rect(166, 120, W-8, 188) }

func confirmPanel() image.Rectangle { return image.Rect(4, headerH+6, W-4, H-1) }

func confirmButtons() (cancel, ok image.Rectangle) {
	y0 := H - 56
	mid := W / 2
	// Reach the bottom edge. A finger on OK was landing past the old button and counted as No.
	return image.Rect(4, y0, mid-4, H-1), image.Rect(mid+4, y0, W-4, H-1)
}
