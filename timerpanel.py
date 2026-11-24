"""
Mojo's timer panel: a small see-through rounded rectangle in a corner of the screen that shows the timers that are
running, with the same glowing look and colour as the ball. It lives inside the ball's process (ball.py starts it)
and is told about timers by jarvis.py through the same pipe the ball uses.

Settings (environment variables, all optional):
    JARVIS_TIMER_UI=0           turn the panel off (timers are still announced out loud)
    JARVIS_TIMER_POS            top-right (default), top-left, bottom-right, bottom-left
    JARVIS_TIMER_SCALE          1.0 is the normal size; 1.3 is bigger, 0.8 smaller
    JARVIS_TIMER_COLOR          nixie (default, warm orange tubes) or ball (the ball's idle colour)

It looks like a row of nixie tubes: each digit sits in its own glass tube, lit in warm orange with the unused digits
faintly showing behind it, like the real thing. While Mojo is asleep for a game the panel is hidden.
"""

import math
import os
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

MAX_ROWS = 3
DONE_SECONDS = 6.0     # how long a finished timer keeps flashing before it goes
GOLD = (1.00, 0.62, 0.10)
NIXIE = (1.00, 0.46, 0.10)   # the orange of neon in a nixie tube


def _fmt(sec: float) -> str:
    sec = max(0, int(math.ceil(sec)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class TimerPanel(QWidget):
    def __init__(self):
        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        try:
            self.scale = min(2.5, max(0.5, float(os.environ.get("JARVIS_TIMER_SCALE", "1"))))
        except ValueError:
            self.scale = 1.0
        self.pos_name = os.environ.get("JARVIS_TIMER_POS", "top-right").lower()
        self.rows = []        # running: {"id", "label", "end", "total"}
        self.finished = []    # {"id", "label", "total", "at"}  flashing for a few seconds
        self.follow_ball = os.environ.get("JARVIS_TIMER_COLOR", "nixie").lower() == "ball"
        self.rgb = GOLD if self.follow_ball else NIXIE
        self.hidden_for_game = False
        self.opacity = 0.0
        self.pad = int(14 * self.scale)           # room around the box for the glow
        self.box_w = int(256 * self.scale)
        self.row_h = int(82 * self.scale)
        self._paths = {}
        self.setWindowOpacity(0.0)
        self._cache = {}
        self.tick = QTimer(self)
        self.tick.setTimerType(Qt.PreciseTimer)
        self.tick.timeout.connect(self._step)
        self._last = time.perf_counter()

    # ---- fed by ball.py ----
    def set_color(self, rgb):
        if self.follow_ball:
            self.rgb = tuple(rgb) if rgb else GOLD
            self.update()

    def set_timers(self, items):
        self.rows = []
        for it in items or []:
            try:
                self.rows.append({"id": it["id"], "label": str(it.get("label", ""))[:28],
                                  "end": float(it["end"]), "total": max(1.0, float(it.get("total", 1)))})
            except (KeyError, TypeError, ValueError):
                continue
        self.rows.sort(key=lambda r: r["end"])
        self._refresh()

    def done(self, tid):
        for r in list(self.rows):
            if r["id"] == tid:
                self.rows.remove(r)
                self.finished.append({"id": tid, "label": r["label"], "total": r["total"], "at": time.time()})
        self._refresh()

    def set_hidden(self, hidden):
        self.hidden_for_game = bool(hidden)
        self._refresh()

    # ---- layout ----
    def _shown_rows(self):
        return self.finished + self.rows

    def _refresh(self):
        n = len(self._shown_rows())
        if n and not self.tick.isActive():
            self._last = time.perf_counter()
            self.tick.start(50)
        shown = min(n, MAX_ROWS)
        if shown:
            extra = int(18 * self.scale) if n > MAX_ROWS else 0
            h = self.pad * 2 + int(10 * self.scale) + shown * self.row_h + extra
            self.resize(self.box_w + self.pad * 2, h)
            self._place()
        self.update()

    def _place(self):
        geo = QGuiApplication.primaryScreen().availableGeometry()
        m = int(14 * self.scale)
        x = geo.left() + m - self.pad if "left" in self.pos_name else geo.right() - self.width() - m + self.pad + 1
        y = geo.top() + m - self.pad if "top" in self.pos_name else geo.bottom() - self.height() - m + self.pad + 1
        self.move(x, y)

    def _step(self):
        now_p = time.perf_counter()
        dt, self._last = min(0.2, now_p - self._last), now_p
        now = time.time()
        self.finished = [f for f in self.finished if now - f["at"] < DONE_SECONDS]
        want = 1.0 if (self._shown_rows() and not self.hidden_for_game) else 0.0
        self.opacity += max(-4 * dt, min(4 * dt, want - self.opacity))
        if want == 0.0 and self.opacity <= 0.01:
            self.opacity = 0.0
            self.setWindowOpacity(0.0)
            if self.isVisible():
                self.hide()
            if not self._shown_rows():
                self.tick.stop()
            return
        if not self.isVisible():
            self._place()
            self.show()
        self.setWindowOpacity(max(0.0, min(1.0, self.opacity)))
        if self.finished or len(self._shown_rows()) != self._cache.get("n"):
            self._refresh()
        self._cache["n"] = len(self._shown_rows())
        self.update()

    # ---- drawing ----
    def _font(self, pt, weight=QFont.Light):
        f = QFont()
        f.setFamilies(["Bahnschrift Light", "Segoe UI Light", "Consolas", "Helvetica Neue", "Arial"])
        f.setPointSizeF(pt * self.scale)
        f.setWeight(weight)
        f.setHintingPreference(QFont.PreferNoHinting)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1.2 * self.scale)
        return f

    def _glow_text(self, p, text, font, x, y, align_right=False, strength=1.0, dim=1.0):
        """Text the way the ball is lit: a soft coloured halo with a hot, nearly white core."""
        r, g, b = (int(c * 255) for c in self.rgb)
        path = QPainterPath()
        path.addText(0, 0, font, text)
        br = path.boundingRect()
        path.translate(x - (br.right() if align_right else br.left()), y)
        p.setBrush(Qt.NoBrush)
        for width, alpha in ((9, 20), (6, 34), (3.5, 60)):
            pen = QPen(QColor(r, g, b, int(alpha * strength * dim)), width * self.scale * 0.6)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.drawPath(path)
        core = QColor(int(r + (255 - r) * 0.55), int(g + (255 - g) * 0.55), int(b + (255 - b) * 0.55), int(255 * dim))
        p.setPen(Qt.NoPen)
        p.setBrush(core)
        p.drawPath(path)

    # ---- the tubes ----
    def _digit_path(self, ch, w, h):
        """The outline of one numeral, centred in a tube of this size (built once and kept)."""
        key = (ch, w, h)
        if key not in self._paths:
            f = QFont()
            f.setFamilies(["Bahnschrift SemiBold", "Segoe UI Semibold", "Consolas", "DejaVu Sans", "Arial"])
            f.setPixelSize(int(h * 0.60))
            f.setWeight(QFont.DemiBold)
            path = QPainterPath()
            path.addText(0, 0, f, ch)
            br = path.boundingRect()
            path.translate(w / 2 - br.center().x(), h * 0.52 - br.center().y())
            self._paths[key] = path
        return self._paths[key]

    def _tube(self, p, x, y, w, h, ch, bright):
        """One nixie tube at (x, y): glass, a faint stack of unlit digits, and the lit digit with its glow."""
        r, g, b = (int(c * 255) for c in self.rgb)
        s = self.scale
        glass = QPainterPath()   # round top, nearly square base, like the glass of the tube
        top, bot = w / 2, 5 * s
        glass.moveTo(x, y + top)
        glass.arcTo(x, y, w, w, 180, -180)
        glass.lineTo(x + w, y + h - bot)
        glass.quadTo(x + w, y + h, x + w - bot, y + h)
        glass.lineTo(x + bot, y + h)
        glass.quadTo(x, y + h, x, y + h - bot)
        glass.closeSubpath()
        grad = QLinearGradient(x, y, x + w, y)
        grad.setColorAt(0.0, QColor(34, 16, 8, 215))
        grad.setColorAt(0.5, QColor(16, 8, 5, 225))
        grad.setColorAt(1.0, QColor(30, 14, 7, 215))
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawPath(glass)
        # the warm light of the lit digit washing over the glass
        wash = QLinearGradient(x, y + h, x, y)
        wash.setColorAt(0.0, QColor(r, g, b, int(46 * bright)))
        wash.setColorAt(1.0, QColor(r, g, b, int(14 * bright)))
        p.setBrush(wash)
        p.drawPath(glass)
        # unlit digits, stacked behind like the cathodes of a real tube
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(r, g, b, 22), 0.9 * s))
        for other in "0123456789":
            if other != ch:
                p.drawPath(self._digit_path(other, w, h).translated(x, y))
        # the lit digit: halo, bright body, hot core
        path = self._digit_path(ch, w, h).translated(x, y)
        for width, alpha in ((13, 16), (8, 30), (4.5, 60)):
            pen = QPen(QColor(r, g, b, int(alpha * bright)), width * s * 0.7)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.drawPath(path)
        p.setPen(Qt.NoPen)
        body = QLinearGradient(x, y + h * 0.2, x, y + h * 0.85)
        body.setColorAt(0.0, QColor(255, 226, 170, int(255 * min(1.0, bright))))
        body.setColorAt(0.55, QColor(255, min(255, g + 90), min(255, b + 60), int(255 * min(1.0, bright))))
        body.setColorAt(1.0, QColor(255, min(255, g + 40), b, int(255 * min(1.0, bright))))
        p.setBrush(body)
        p.drawPath(path)
        # glass edge and a thin highlight down the left side
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(r, g, b, 70), 1.0 * s))
        p.drawPath(glass)
        p.setPen(QPen(QColor(255, 235, 215, 34), 1.4 * s, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(int(x + 3.5 * s), int(y + top), int(x + 3.5 * s), int(y + h - 8 * s))

    def _colon(self, p, x, y, h, bright):
        r, g, b = (int(c * 255) for c in self.rgb)
        s = self.scale
        for cy in (y + h * 0.36, y + h * 0.66):
            for rad, alpha in ((7, 24), (4.5, 50)):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(r, g, b, int(alpha * bright)))
                p.drawEllipse(QRectF(x - rad * s / 2 * 1.3, cy - rad * s / 2 * 1.3, rad * s * 1.3, rad * s * 1.3))
            p.setBrush(QColor(255, 225, 170, int(255 * min(1.0, bright))))
            p.drawEllipse(QRectF(x - 2 * s, cy - 2 * s, 4 * s, 4 * s))

    def paintEvent(self, _):
        rows = self._shown_rows()
        if not rows:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        r, g, b = (int(c * 255) for c in self.rgb)
        pad, s = self.pad, self.scale
        box = QRectF(pad, pad, self.box_w, self.height() - pad * 2)
        radius = 13 * s
        p.setBrush(Qt.NoBrush)
        for width, alpha in ((10, 8), (6, 14), (3, 24)):
            p.setPen(QPen(QColor(r, g, b, alpha), width * s))
            p.drawRoundedRect(box, radius, radius)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(10, 6, 4, 190))
        p.drawRoundedRect(box, radius, radius)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(r, g, b, 120), 1.2 * s))
        p.drawRoundedRect(box, radius, radius)

        now = time.time()
        tube_w, tube_h, gap = 27 * s, 46 * s, 4 * s
        colon_w = 11 * s
        top = pad + 6 * s
        for i, row in enumerate(rows[:MAX_ROWS]):
            y0 = top + i * self.row_h
            fin = "at" in row
            left = 0.0 if fin else max(0.0, row["end"] - now)
            # a nixie's light flickers a hair; a finished timer pulses
            bright = 0.96 + 0.04 * math.sin(now * 41.0 + i)
            if fin:
                bright *= 0.45 + 0.55 * (0.5 + 0.5 * math.sin((now - row["at"]) * 9.0))
            label = row["label"] or ("Timer" if len(rows) > 1 else "")
            if label:
                self._glow_text(p, label.upper(), self._font(7.5), pad + 16 * s, y0 + 11 * s, strength=0.7, dim=0.8)
            text = _fmt(left)
            n_tubes = sum(c.isdigit() for c in text)
            n_colons = text.count(":")
            total_w = n_tubes * tube_w + n_colons * colon_w + (len(text) - 1) * gap
            x = pad + (self.box_w - total_w) / 2
            ty = y0 + 18 * s
            for c in text:
                if c == ":":
                    self._colon(p, x + colon_w / 2, ty, tube_h, bright)
                    x += colon_w + gap
                else:
                    self._tube(p, x, ty, tube_w, tube_h, c, bright)
                    x += tube_w + gap
            # a thin filament-bright bar that drains as the time runs out
            bar_y, bar_x0, bar_x1 = y0 + self.row_h - 9 * s, pad + 16 * s, pad + self.box_w - 16 * s
            frac = 0.0 if fin else min(1.0, left / row["total"])
            p.setPen(QPen(QColor(r, g, b, 36), 2 * s, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(int(bar_x0), int(bar_y), int(bar_x1), int(bar_y))
            if frac > 0:
                x_end = bar_x0 + (bar_x1 - bar_x0) * frac
                p.setPen(QPen(QColor(r, g, b, 45), 6 * s, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(int(bar_x0), int(bar_y), int(x_end), int(bar_y))
                p.setPen(QPen(QColor(255, min(255, g + 80), min(255, b + 50), 235), 2 * s, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(int(bar_x0), int(bar_y), int(x_end), int(bar_y))
        if len(rows) > MAX_ROWS:
            self._glow_text(p, f"+{len(rows) - MAX_ROWS} more", self._font(8), pad + self.box_w - 16 * s,
                            self.height() - pad - 7 * s, align_right=True, strength=0.6, dim=0.7)
        p.end()
