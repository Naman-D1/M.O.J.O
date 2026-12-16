"""
Mojo's hologram ball: a glowing, rotating 3D sphere of light streaks on a see-through, click-through overlay.

    python ball.py --demo        # preview: the ball summons, thinks, talks and fades, in a loop
    python jarvis.py --listen --face      # the real thing (jarvis.py starts this for you)

It stays invisible until you say the name. Then it appears, turns blue while Mojo thinks, and swells and
shrinks with her voice. A moment after she finishes it fades away. It never takes focus or mouse clicks.

Needs:  pip install PySide6-Essentials numpy   (PyAV comes with faster-whisper)
The folder ball_assets (next to this file) holds the video layers; without it a generated ball is used.

Settings (environment variables, all optional):
    JARVIS_BALL_SIZE      window size in pixels, default 420
    JARVIS_BALL_POS       bottom-right (default), bottom-left, top-right, top-left, center
    JARVIS_BALL_LINGER    seconds it stays after Mojo finishes, default 2.5
    JARVIS_BALL_QUALITY   low, medium (default) or high: how big the generated shapes are drawn and how many light streaks
    JARVIS_BALL_SHARP     0 to 1, how crisp the generated shapes are (see SHARPNESS in the colour panel)
    JARVIS_BALL_SHAPE     ball, hologram, crystal, dodecahedron, gem or constellation (see SHAPE in the colour panel)
    JARVIS_BALL_COLOR     one colour for every state (a PALETTE name or #rrggbb); overrides STATE_COLOR below

Colours and shape: right-click Mojo's tray icon > Colour / Shape (changes show at once), or edit the COLOUR PANEL just
below the imports. A choice made from the tray is kept in mojo_settings.json and wins over the panel.
"""

import json
import math
import os
import sys
import threading
import time

import numpy as np

# ================================================================ COLOUR PANEL
# Change Mojo's colours here, save the file, and restart Mojo from the tray (or run: python ball.py --demo).
#
# 1. PALETTE: the colours you can pick from, as (red, green, blue), each from 0 to 1. Add your own lines.
#    "original" means "leave the ball exactly as it was drawn" (gold, and blue while thinking).
PALETTE = {
    "original": None,
    "gold":     (1.00, 0.62, 0.10),
    "arc":      (0.30, 0.75, 1.00),
    "emerald":  (0.30, 1.00, 0.62),
    "crimson":  (1.00, 0.22, 0.18),
    "violet":   (0.62, 0.45, 1.00),
    "pink":     (1.00, 0.35, 0.70),
    "white":    (1.00, 1.00, 1.00),
}

# 2. STATE_COLOR: which colour Mojo wears in each state. Use a PALETTE name or a hex code like "#33ffaa".
STATE_COLOR = {
    "idle":      "original",   # just after he finishes, before he fades away
    "listening": "emerald",    # he heard his name and is listening to you
    "thinking":  "original",   # working on the answer (original = the blue clip)
    "speaking":  "original",   # talking
}

# 3. SHAPE: what Mojo looks like.
#    "ball"     = your video ball (needs the ball_assets folder; without it you get the hologram)
#    "hologram" = the generated ball of light streaks
#    "crystal"  = a six-sided crystal with hexagonal rings; only its inner crystal swells when he speaks
#    "dodecahedron" = twelve five-sided faces with soft edges and hexagonal rings; behaves like the crystal
#    "constellation" = a network globe with twinkling nodes and side discs that act like ears (Poppy's look):
#                 hops, head tilts, little tricks when idle, sparkles
#    "gem"      = a tall five-sided bipyramid in crisp lines, a smaller one turning inside, a neural network
#                 around its core, a scan plane and HUD rings; voice bars rise around it while he speaks
SHAPE = "ball"
SHAPES = ("ball", "hologram", "crystal", "dodecahedron", "gem", "constellation")

# 4. SHARPNESS of the generated shapes (hologram, crystal, dodecahedron; the video ball is left as it is).
#    0 = the old soft, glowing look, 1 = crisp thin lines with almost no haze. They are also drawn at the full
#    size of the window now, so nothing gets stretched and blurred. Set JARVIS_BALL_QUALITY=low if it runs slowly.
SHARPNESS = 0.6

# 5. Extras
COLOR_FADE = 6.0        # how quickly one colour melts into the next (higher = faster)
LISTEN_PULSE = 0.025    # how much the ball gently pulses while listening (0 = off)
RIPPLE = True           # the burst of rings when he hears his name
RIPPLE_RINGS = 3        # how many rings in the burst
RIPPLE_SECONDS = 1.1    # how long the burst lasts
RIPPLE_COLOR = None     # None = same colour as the ball; or a PALETTE name / hex code
# ================================================================ end of the colour panel

FORCE_COLOR = os.environ.get("JARVIS_BALL_COLOR", "").strip() or None
try:
    SHARPNESS = min(1.0, max(0.0, float(os.environ.get("JARVIS_BALL_SHARP", SHARPNESS))))
except ValueError:
    pass
if os.environ.get("JARVIS_BALL_SHAPE", "").strip().lower() in SHAPES:
    SHAPE = os.environ["JARVIS_BALL_SHAPE"].strip().lower()
SETTINGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mojo_settings.json")  # written by the tray menu
STATES = ("listening", "thinking", "speaking", "idle")


def load_colors():
    """Take the colours and shape chosen in the tray menu (mojo_settings.json), if any. Returns the states whose
    colour changed."""
    global SHAPE
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
        chosen = data.get("colors") or {}
        if data.get("shape") in SHAPES:
            SHAPE = data["shape"]
    except (OSError, ValueError, AttributeError):
        return []
    changed = []
    for st in STATES:
        c = chosen.get(st) if isinstance(chosen, dict) else None
        if isinstance(c, str) and c != STATE_COLOR.get(st):
            STATE_COLOR[st] = c
            changed.append(st)
    return changed


load_colors()


def _rgb(c):
    """PALETTE name, '#rrggbb' or (r, g, b)  ->  float array, or None for 'original'. Unknown names count as original."""
    if c is None:
        return None
    if isinstance(c, str):
        key = c.strip().lower()
        if key in PALETTE:
            c = PALETTE[key]
            if c is None:
                return None
        elif key.startswith("#") and len(key) == 7:
            try:
                c = tuple(int(key[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
            except ValueError:
                return None
        else:
            print(f"ball: unknown colour {c!r}, using the original", file=sys.stderr)
            return None
    try:
        v = np.clip(np.array(c, dtype=np.float32).reshape(3), 0.0, 1.0)
    except (TypeError, ValueError):
        return None
    return v if v.max() > 0.02 else None


def _recolor(rgb, tint, amt):
    """Shift a picture (height x width x 3, values 0..1) towards a tint. The white-hot highlights stay white and
    the brightness stays the same; only the coloured part of the light changes hue."""
    if tint is None or amt <= 0.004:
        return rgb
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]  # (max/min over a size-3 axis is slow in numpy)
    hi = np.maximum(np.maximum(r, g), b)[..., None]
    lo = np.minimum(np.minimum(r, g), b)[..., None]
    new = lo + (hi - lo) * (tint / max(float(tint.max()), 1e-3))
    return rgb + (new - rgb) * min(1.0, float(amt))


def _ripple_steps(shock):
    """(progress 0..1, strength) of every ring in the burst that is on screen right now."""
    n = max(1, int(RIPPLE_RINGS))
    gap = 0.18
    p0 = (1.0 - shock) * (1.0 + gap * (n - 1))
    return [(p0 - gap * k, (1.0 - (p0 - gap * k)) ** 1.2 * (1.0 - 0.22 * k)) for k in range(n) if 0.0 < p0 - gap * k <= 1.0]


# ---------------------------------------------------------------- colours
GOLD = [(0.00, (1.00, 0.28, 0.02)), (0.40, (1.00, 0.52, 0.05)), (0.75, (1.00, 0.78, 0.20)), (1.00, (1.00, 0.92, 0.55))]
ICE = [(0.00, (0.03, 0.28, 1.00)), (0.40, (0.05, 0.52, 1.00)), (0.75, (0.18, 0.78, 1.00)), (1.00, (0.65, 0.94, 1.00))]


def _ramp(stops, h):
    xs = np.array([s[0] for s in stops], dtype=np.float32)
    cs = np.array([s[1] for s in stops], dtype=np.float32)
    return np.stack([np.interp(h, xs, cs[:, k]) for k in range(3)], axis=1).astype(np.float32)


def _rot_y(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=np.float32)


def _rot_x(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=np.float32)


def _rot_z(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=np.float32)


def _box_blur(a, r):
    """Fast blur by cumulative sums (the glow). a: height x width x channels."""
    k = 2 * r + 1
    h, w = a.shape[:2]
    p = np.pad(a, ((r + 1, r), (0, 0), (0, 0)))
    c = np.cumsum(p, axis=0, dtype=np.float32)
    a = (c[k:k + h] - c[:h]) / k
    p = np.pad(a, ((0, 0), (r + 1, r), (0, 0)))
    c = np.cumsum(p, axis=1, dtype=np.float32)
    return (c[:, k:k + w] - c[:, :w]) / k


def _blur3(a):
    """3 x 3 box blur (the same as _box_blur with radius 1) using plain slices: several times faster."""
    h, w, c = a.shape
    p = np.zeros((h + 2, w + 2, c), dtype=np.float32)
    p[1:-1, 1:-1] = a
    v = p[:-2] + p[1:-1] + p[2:]
    return (v[:, :-2] + v[:, 1:-1] + v[:, 2:]) * np.float32(1.0 / 9.0)


def _wide_glow(img, r):
    """The big soft glow. It is smooth, so it is computed at half size and scaled back up: about 4x less work."""
    h, w, c = img.shape
    h2, w2 = h // 2, w // 2
    q = img[:h2 * 2, :w2 * 2]
    small = (q[0::2, 0::2] + q[1::2, 0::2] + q[0::2, 1::2] + q[1::2, 1::2]) * np.float32(0.25)
    small = _box_blur(_box_blur(small, max(1, r // 2)), max(1, r // 2))
    big = np.repeat(np.repeat(small, 2, axis=0), 2, axis=1)
    out = np.zeros_like(img)
    out[:h2 * 2, :w2 * 2] = big
    return _blur3(out)  # smooths the 2 x 2 blocks


# ---------------------------------------------------------------- the renderer
RING_SPIN = float(os.environ.get("JARVIS_RING_SPIN", "0.7"))  # equator ring speed, radians per second (negative = other way)
OUT_SPIN = float(os.environ.get("JARVIS_OUTER_SPIN", "-0.45"))  # outermost circle speed


class Renderer:
    """Draws the ball into an RGBA image (premultiplied alpha, transparent where there's no light)."""

    K = 8  # points along each light streak

    def __init__(self, size=288, quality=1.0, seed=11):
        self.size = size
        rng = np.random.default_rng(seed)

        def sphere(n):
            v = rng.normal(size=(n, 3))
            return (v / np.linalg.norm(v, axis=1, keepdims=True)).astype(np.float32)

        def perpendicular(p, preferred, share):
            """Directions the streaks flow along: some random, some bundled into a few swirling bands."""
            r = rng.normal(size=p.shape)
            pick = rng.random(len(p)) < share
            r[pick] = preferred[rng.integers(0, len(preferred), pick.sum())] + rng.normal(0, 0.25, (pick.sum(), 3))
            r -= (r * p).sum(1, keepdims=True) * p
            return (r / np.linalg.norm(r, axis=1, keepdims=True)).astype(np.float32)

        bands = np.array([[0.2, 1, 0.1], [1, 0.3, 0.2], [-0.6, 0.5, 1], [0.4, -0.8, 0.5]], dtype=np.float32)
        n_rim, n_in = int(780 * quality), int(430 * quality)
        self.n_rim = n_rim
        self.p0 = np.concatenate([sphere(n_rim), sphere(n_in)])
        self.axis = perpendicular(self.p0, bands, 0.65)
        self.cross = np.cross(self.axis, self.p0).astype(np.float32)
        self.along = (self.axis * (self.axis * self.p0).sum(1, keepdims=True)).astype(np.float32)
        self.radius = np.concatenate([1.0 - rng.uniform(0, 0.08, n_rim), rng.uniform(0.28, 0.86, n_in)]).astype(np.float32)
        self.length = np.concatenate([rng.uniform(0.16, 0.42, n_rim), rng.uniform(0.09, 0.26, n_in)]).astype(np.float32)
        self.omega = (rng.uniform(-0.55, 0.55, n_rim + n_in) * np.concatenate([np.ones(n_rim), np.full(n_in, 1.7)])).astype(np.float32)
        self.phase = rng.uniform(0, 2 * math.pi, n_rim + n_in).astype(np.float32)
        self.hue = np.concatenate([rng.beta(2.2, 1.6, n_rim), rng.beta(1.6, 2.4, n_in)]).astype(np.float32)
        self.gain = np.concatenate([rng.uniform(0.7, 1.4, n_rim), rng.uniform(0.9, 1.7, n_in)]).astype(np.float32)

        # orbiting rings of light dashes (tilt_x, tilt_z, radius, speed, dashes)
        self.rings = [(1.25, 0.2, 1.10, 0.55, 90), (0.35, 1.1, 1.06, -0.42, 80), (-0.9, -0.5, 1.15, 0.30, 70),
                      (1.55, 2.2, 1.02, -0.65, 60)]
        self.ring_hue = [0.75, 0.55, 0.9, 0.65]
        # a bright, swirling core
        n_core = int(200 * quality)
        self.core_dir = sphere(n_core)
        self.core_r = (rng.uniform(0.02, 0.2, n_core) ** 1.2).astype(np.float32)
        self.core_hue = rng.uniform(0.6, 1.0, n_core).astype(np.float32)

        yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
        d2 = ((xx - size / 2) ** 2 + (yy - size / 2) ** 2) / (0.5 * size) ** 2
        self.haze = np.exp(-d2 / (2 * 0.30 ** 2))[..., None].astype(np.float32)

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0, tint=None, tint_amt=0.0):
        S, K = self.size, self.K
        tilt = 0.42 + 0.10 * math.sin(t * 0.31)
        R_rim = _rot_x(tilt) @ _rot_y(spin)
        R_in = _rot_x(tilt * 0.6 + 0.5) @ _rot_y(-spin * 1.6)

        # --- streaks: glide along their own arcs
        ang = (self.omega * t)[:, None] + (np.arange(K) / (K - 1) - 0.5)[None, :] * self.length[:, None]
        c, s = np.cos(ang)[..., None], np.sin(ang)[..., None]
        P = self.p0[:, None, :] * c + self.cross[:, None, :] * s + self.along[:, None, :] * (1 - c)
        breath = 1 + level * 0.12 * np.sin(self.phase * 3 + t * 9)
        P *= (self.radius * breath)[:, None, None]
        n = self.n_rim
        P[:n] = P[:n] @ R_rim.T
        P[n:] = P[n:] @ R_in.T
        taper = np.sin(np.pi * (np.arange(K) + 0.5) / K)[None, :]
        twinkle = 0.78 + 0.22 * np.sin(t * (2.0 + self.gain) + self.phase)
        w_streak = (self.gain * twinkle)[:, None] * taper * 0.62
        pts = [P.reshape(-1, 3)]
        wts = [w_streak.reshape(-1)]
        hues = [np.repeat(self.hue, K)]

        # --- rings
        for (tx, tz, rad, spd, nd), hh in zip(self.rings, self.ring_hue):
            th = (np.arange(nd) / nd * 2 * math.pi)[:, None] + spd * t + np.linspace(0, 0.55 * 2 * math.pi / nd, 3)[None, :]
            ring = np.stack([np.cos(th), np.sin(th), np.zeros_like(th)], axis=-1).reshape(-1, 3) * rad
            ring = ring @ (_rot_x(tx) @ _rot_z(tz)).T
            ring = ring @ R_rim.T
            pts.append(ring.astype(np.float32))
            wts.append(np.full(len(ring), 0.30, dtype=np.float32))
            hues.append(np.full(len(ring), hh, dtype=np.float32))

        # --- hologram frame: its own rings, NOT tied to the sphere's spin, so they turn independently
        def band(radius, nd, tx, rz, speed, hue, wmin, wpeak, width=0.0, nrings=1):
            out = []
            for j in range(nrings):
                rr = radius + (j - (nrings - 1) / 2) * width
                th0 = np.arange(nd) / nd * 2 * math.pi
                th = th0 + 0.35 * (j % 2) * 2 * math.pi / nd
                glow = wmin + wpeak * np.exp(2.4 * (np.cos(th - speed * t) - 1)) + 0.5 * wpeak * np.exp(2.4 * (np.cos(th - speed * t - 2.5) - 1))
                p = np.stack([np.cos(th), np.sin(th), np.zeros_like(th)], axis=-1) * rr
                p = p @ (_rot_x(tx) @ _rot_z(rz)).T
                out.append((p.astype(np.float32), glow.astype(np.float32)))
            for p, g in out:
                pts.append(p); wts.append(g); hues.append(np.full(len(p), hue, dtype=np.float32))

        ring_ang = t * RING_SPIN * (1.0 + 1.2 * mix + 0.8 * level)
        out_ang = t * OUT_SPIN * (1.0 + 1.2 * mix + 0.8 * level)
        # big equator ring: a band of dashes that spins, nods toward and away from you, with a light orbiting it
        band(1.30, 190, 1.18 + 0.30 * math.sin(t * 0.8 + 0.6), ring_ang, 1.6, 0.80, 0.16, 0.85, width=0.035, nrings=5)
        # outermost circle: tips and turns the opposite way
        band(1.02, 260, 0.55 + 0.45 * math.sin(t * 0.6 + 1.0), out_ang, -0.9, 0.95, 0.16, 0.70, width=0.02, nrings=2)
        # two inner circles facing you, counter-rotating
        band(0.62, 150, 0.12 * math.sin(t * 0.5), -ring_ang * 1.4, 1.2, 0.70, 0.08, 0.40)
        band(0.40, 110, 0.18 * math.sin(t * 0.7 + 1), ring_ang * 1.9, -1.5, 0.60, 0.08, 0.40)

        # --- shock ring: a burst that expands when the ball is summoned
        if shock > 0.01:
            th = np.linspace(0, 2 * math.pi, 200, endpoint=False)
            for p, strength in _ripple_steps(shock):
                ring = np.stack([np.cos(th), np.sin(th), np.zeros_like(th)], axis=-1) * (1.0 + p * 0.55)
                ring = (ring @ _rot_x(1.25).T).astype(np.float32)
                pts.append(ring)
                wts.append(np.full(len(ring), 0.9 * strength, dtype=np.float32))
                hues.append(np.full(len(ring), 0.95, dtype=np.float32))

        # --- core: points spiral faster the closer they are to the centre
        a_core = t * 2.2 / (0.25 + self.core_r) + self.phase[: len(self.core_r)]
        cc = self.core_dir * self.core_r[:, None]
        core = np.stack([cc[:, 0] * np.cos(a_core) - cc[:, 2] * np.sin(a_core), cc[:, 1], cc[:, 0] * np.sin(a_core) + cc[:, 2] * np.cos(a_core)], axis=1)
        pts.append((core @ R_in.T).astype(np.float32))
        wts.append(np.full(len(core), 0.8 + 0.8 * level, dtype=np.float32))
        hues.append(self.core_hue)

        return self._draw(np.concatenate(pts), np.concatenate(wts), np.concatenate(hues), scale, mix, fade, tint, tint_amt,
                          gain=1 + 0.9 * level)

    def _draw(self, pos, w, hue, scale, mix, fade, tint, tint_amt, gain=1.0, haze=0.16):
        """Turn points of light (position, brightness, colour 0..1) into the glowing picture."""
        S = self.size
        # --- project with a little perspective
        z = pos[:, 2]
        persp = 3.2 / (3.2 - z * 0.85)
        radius_px = 0.30 * S * scale
        X = S / 2 + pos[:, 0] * persp * radius_px
        Y = S / 2 - pos[:, 1] * persp * radius_px
        depth = np.clip((z + 1.2) / 2.4, 0, 1)
        # drawn bigger, the same dots spread thinner: add light so the picture doesn't go dim
        w = w * (0.20 + 0.80 * depth ** 1.25) * gain * (1.0 + (min(2.0, max(1.0, S / 280.0)) - 1.0) * min(1.0, SHARPNESS * 2))

        col = (1 - mix) * _ramp(GOLD, hue) + mix * _ramp(ICE, hue)
        col *= w[:, None]

        # --- splat into the image (bilinear), then bloom
        x0 = np.floor(X).astype(np.int64)
        y0 = np.floor(Y).astype(np.int64)
        fx, fy = (X - x0).astype(np.float32), (Y - y0).astype(np.float32)
        flat, weights, src = [], [], []
        for dx, dy, ww in ((0, 0, (1 - fx) * (1 - fy)), (1, 0, fx * (1 - fy)), (0, 1, (1 - fx) * fy), (1, 1, fx * fy)):
            xi, yi = x0 + dx, y0 + dy
            ok = (xi >= 0) & (xi < S) & (yi >= 0) & (yi < S)
            flat.append((yi * S + xi)[ok])
            weights.append(ww[ok])
            src.append(np.nonzero(ok)[0])
        flat, weights, src = np.concatenate(flat), np.concatenate(weights), np.concatenate(src)
        buf = np.zeros((S * S, 3), dtype=np.float32)
        for k in range(3):
            buf[:, k] = np.bincount(flat, weights=weights * col[src, k], minlength=S * S)
        img = buf.reshape(S, S, 3)

        tight = _blur3(_blur3(img))
        wide = _wide_glow(img, max(2, S // 40))
        haze_col = (1 - mix) * np.array([1.0, 0.45, 0.06], dtype=np.float32) + mix * np.array([0.1, 0.45, 1.0], dtype=np.float32)
        a = SHARPNESS  # less haze and a tighter picture as it goes up
        acc = (0.70 + 0.60 * a) * img + (1.05 - 0.40 * a) * tight + (1.70 - 1.50 * a) * wide + haze * (1 - 0.85 * a) * self.haze * haze_col
        acc = acc.astype(np.float32, copy=False)
        np.multiply(acc, np.float32(-(1.75 - 0.10 * a)), out=acc)
        np.exp(acc, out=acc)
        np.subtract(np.float32(1.0), acc, out=acc)
        rgb = _recolor(acc, tint, tint_amt)
        k = np.float32(255.0 * float(fade))
        out = np.empty((S, S, 4), dtype=np.uint8)
        np.multiply(rgb, k, out=rgb)
        out[..., :3] = rgb
        out[..., 3] = np.maximum(np.maximum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])  # alpha = the brightest channel
        return out


# ---------------------------------------------------------------- the crystal (a hexagonal bipyramid)
def _hexagon(th, r):
    """Points on a flat hexagon outline (z = 0) of corner radius r, at angles th."""
    k = math.pi / 3
    rr = r * math.cos(k / 2) / np.cos((th % k) - k / 2)
    return np.stack([np.cos(th) * rr, np.sin(th) * rr, np.zeros_like(th)], axis=-1)


class CrystalRenderer(Renderer):
    """A hexagonal bipyramid made of light: streaks glide around its six-sided contours and up its edges,
    a smaller crystal counter-rotates inside, and bands of nested hexagonal rings turn around it."""

    RAD, TOP = 0.80, 1.18   # equator corner radius, height of each tip
    # ring bands: (radius, hexagons in the band, gap between them, tilt, spin speed, precession speed, dashes per hexagon)
    BANDS = [(1.02, 4, 0.030, 1.30, 0.55, 0.16, 150), (1.20, 6, 0.028, 0.50, -0.40, -0.22, 170), (1.37, 4, 0.026, -0.85, 0.30, 0.12, 190)]

    def __init__(self, size=288, quality=1.0, seed=7):
        super().__init__(size, quality, seed)
        rng = np.random.default_rng(seed)
        a = np.arange(6) * math.pi / 3
        self.eq = np.stack([np.cos(a) * self.RAD, np.zeros(6), np.sin(a) * self.RAD], axis=1).astype(np.float32)
        n = int(900 * quality)  # streaks that travel around the six-sided contours
        self.c_sign = rng.choice([-1.0, 1.0], n).astype(np.float32)
        self.c_h = np.sqrt(rng.uniform(0.02, 1.0, n)).astype(np.float32)
        self.c_h[rng.random(n) < 0.12] = 1.0  # some run along the equator itself
        self.c_q = rng.uniform(0, 6, n).astype(np.float32)
        self.c_om = (rng.uniform(0.12, 0.55, n) * np.where(rng.random(n) < 0.8, self.c_sign, -self.c_sign)).astype(np.float32)
        self.c_len = rng.uniform(0.25, 1.1, n).astype(np.float32)
        self.c_hue = rng.beta(2.2, 1.6, n).astype(np.float32)
        self.c_gain = rng.uniform(0.6, 1.4, n).astype(np.float32)
        self.c_ph = rng.uniform(0, 2 * math.pi, n).astype(np.float32)
        m = int(400 * quality)  # streaks that climb from the equator to the tips
        self.m_sign = rng.choice([-1.0, 1.0], m).astype(np.float32)
        self.m_q = rng.uniform(0, 6, m).astype(np.float32)
        snap = rng.random(m) < 0.55
        self.m_q[snap] = np.round(self.m_q[snap]) % 6  # most of them run along the real edges
        self.m_h = rng.uniform(0, 1, m).astype(np.float32)
        self.m_om = rng.uniform(-0.30, 0.30, m).astype(np.float32)
        self.m_len = rng.uniform(0.10, 0.34, m).astype(np.float32)
        self.m_hue = rng.beta(2.0, 1.4, m).astype(np.float32)
        self.m_gain = rng.uniform(0.7, 1.5, m).astype(np.float32)
        # the frame: every edge drawn as a fine line of dots
        e = np.linspace(0, 1, 34, endpoint=False)
        qs = np.concatenate([i + e for i in range(6)])
        self.f_eq = (np.ones_like(qs), np.ones_like(qs), qs)
        hs = np.linspace(0.0, 1.0, 40)
        self.f_up = [(np.full(40, s), hs, np.full(40, float(i))) for i in range(6) for s in (1.0, -1.0)]
        # facet lines: faint six-sided contours and mid-face lines, like the cuts of a gem
        fq = np.concatenate([i + np.linspace(0, 1, 16, endpoint=False) for i in range(6)])
        lv = np.array([0.2, 0.4, 0.6, 0.8])
        self.g_sign = np.repeat([1.0, -1.0], len(lv) * len(fq))
        self.g_h = np.tile(np.repeat(lv, len(fq)), 2)
        self.g_q = np.tile(fq, 2 * len(lv))
        mh = np.linspace(0.05, 1.0, 22)
        self.g2_sign = np.repeat([1.0, -1.0], 6 * len(mh))
        self.g2_h = np.tile(mh, 12)
        self.g2_q = np.tile(np.repeat(np.arange(6) + 0.5, len(mh)), 2)
        # motes of light drifting inside
        nm = int(170 * quality)
        self.mo_sign = rng.choice([-1.0, 1.0], nm)
        self.mo_h = rng.uniform(0.15, 1.0, nm)
        self.mo_q = rng.uniform(0, 6, nm)
        self.mo_in = rng.uniform(0.25, 0.9, nm).astype(np.float32)  # how far in from the surface
        self.mo_ph = rng.uniform(0, 2 * math.pi, nm)
        # a small crystal's frame, for the satellites that ride the rings
        se = np.linspace(0, 1, 7)
        self.sat = np.concatenate([self.surf(np.ones(7), np.ones(7), i + se) for i in range(6)]
                                  + [self.surf(np.full(7, sg), se, np.full(7, float(i))) for i in range(6) for sg in (1.0, -1.0)]).astype(np.float32)
        self.ring_clock, self.last_t = 0.0, 0.0

    def surf(self, sign, h, q):
        """A point on the crystal: h = 0 at a tip, 1 at the equator; q runs 0..6 around the six sides."""
        i = np.floor(q).astype(np.int64) % 6
        fr = (q - np.floor(q))[..., None]
        base = self.eq[i] * (1 - fr) + self.eq[(i + 1) % 6] * fr
        p = base * h[..., None]
        p[..., 1] = sign * self.TOP * (1 - h)
        return p

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0, tint=None, tint_amt=0.0):
        K = self.K
        scale = scale / (1 + 0.32 * level)  # the window no longer swells with his voice: only the inner crystal does
        dt, self.last_t = min(0.2, max(0.0, t - self.last_t)), t
        self.ring_clock += dt * (1.0 + 1.6 * mix + 3.2 * level)  # the rings speed up while he thinks, and more when he speaks
        rc = self.ring_clock
        tilt = 0.40 + 0.10 * math.sin(t * 0.31)
        view = _rot_x(tilt)
        R_body = view @ _rot_y(spin)
        R_in = _rot_x(tilt * 0.6 + 0.5) @ _rot_y(-spin * 1.7)
        k = (np.arange(K) / (K - 1) - 0.5)[None, :]
        taper = np.sin(np.pi * (np.arange(K) + 0.5) / K)[None, :]
        pts, wts, hues = [], [], []

        # --- contour streaks
        q = (self.c_q + self.c_om * t)[:, None] + k * self.c_len[:, None]
        P = self.surf(self.c_sign[:, None] * np.ones_like(q), self.c_h[:, None] * np.ones_like(q), q)
        tw = 0.78 + 0.22 * np.sin(t * (2.0 + self.c_gain) + self.c_ph)
        w = (self.c_gain * tw)[:, None] * taper * 0.60
        body_p, body_w, body_h = [P.reshape(-1, 3)], [w.reshape(-1)], [np.repeat(self.c_hue, K)]
        # --- climbing streaks
        h = ((self.m_h + self.m_om * t) % 1.0)[:, None] + k * self.m_len[:, None]
        h = np.clip(h, 0.0, 1.0)
        P = self.surf(self.m_sign[:, None] * np.ones_like(h), h, self.m_q[:, None] * np.ones_like(h))
        body_p.append(P.reshape(-1, 3)); body_w.append(((self.m_gain)[:, None] * taper * 0.62).reshape(-1)); body_h.append(np.repeat(self.m_hue, K))
        # --- the frame, with light pulsing along it
        s_, h_, q_ = self.f_eq
        body_p.append(self.surf(s_, h_, q_)); body_w.append(0.20 + 0.45 * np.exp(2.5 * (np.cos(q_ * math.pi / 3 - t * 1.4) - 1))); body_h.append(np.full(len(q_), 0.88))
        for j, (s_, h_, q_) in enumerate(self.f_up):
            body_p.append(self.surf(s_, h_, q_)); body_w.append(0.20 + 0.50 * np.exp(3.0 * (np.cos(h_ * 2 * math.pi - t * 1.7 - j * 1.05) - 1))); body_h.append(np.full(len(h_), 0.90))
        # --- facet lines
        gw = 0.085 + 0.10 * np.exp(3.0 * (np.cos(self.g_q * math.pi / 3 * 2 + self.g_h * 5 - t * 0.9) - 1))
        body_p.append(self.surf(self.g_sign, self.g_h, self.g_q)); body_w.append(gw); body_h.append(np.full(len(gw), 0.55))
        body_p.append(self.surf(self.g2_sign, self.g2_h, self.g2_q)); body_w.append(np.full(len(self.g2_h), 0.075)); body_h.append(np.full(len(self.g2_h), 0.5))
        bp = np.concatenate(body_p).astype(np.float32)
        bw = np.concatenate(body_w).astype(np.float32)
        bh = np.concatenate(body_h).astype(np.float32)
        pts.append(bp @ R_body.T); wts.append(bw); hues.append(bh)
        # bright corners
        corners = np.concatenate([self.eq, [[0, self.TOP, 0], [0, -self.TOP, 0]]]).astype(np.float32)
        pts.append(np.repeat(corners, 5, axis=0) @ R_body.T); wts.append(np.full(40, 0.55, dtype=np.float32)); hues.append(np.full(40, 0.98, dtype=np.float32))
        # a fine axis of light through the two tips
        ay = np.linspace(-1.42, 1.42, 90)
        axis = np.stack([np.zeros(90), ay, np.zeros(90)], axis=1).astype(np.float32)
        pts.append(axis @ R_body.T); wts.append((0.10 + 0.30 * np.exp(4.0 * (np.cos(ay * 2.2 - t * 2.0) - 1))).astype(np.float32)); hues.append(np.full(90, 0.92, dtype=np.float32))
        # motes drifting around inside
        mh = (self.mo_h + 0.05 * np.sin(t * 0.7 + self.mo_ph))
        mp = self.surf(self.mo_sign, np.clip(mh, 0.05, 1.0), self.mo_q + 0.15 * t) * self.mo_in[:, None]
        pts.append((mp @ R_body.T).astype(np.float32)); wts.append((0.30 * (0.5 + 0.5 * np.sin(t * 2.3 + self.mo_ph * 3)) ** 2).astype(np.float32)); hues.append(np.full(len(mp), 0.85, dtype=np.float32))
        # --- a smaller crystal inside, turning the other way
        sel = slice(0, len(bp), 3)
        bloom = 1.0 + 0.62 * level  # ...this is the part that swells and brightens with his voice
        pts.append((bp[sel] * 0.43 * bloom) @ R_in.T); wts.append(bw[sel] * 1.25 * (1 + 1.5 * level)); hues.append(np.clip(bh[sel] + 0.1, 0, 1))

        # --- bands of nested hexagonal rings, each turning and tipping by itself
        for b, (rad, count, gap, tx, spd, prec, nd) in enumerate(self.BANDS):
            Rb = view @ _rot_y(prec * rc + b * 2.1) @ _rot_x(tx + 0.22 * math.sin(t * 0.7 + b * 1.7)) @ _rot_z(spd * rc)
            th = np.arange(nd) / nd * 2 * math.pi
            for j in range(count):
                rr = rad + (j - (count - 1) / 2) * gap
                thj = th + (j % 2) * math.pi / nd
                glow = 0.21 + 0.70 * np.exp(2.6 * (np.cos(thj - t * (1.3 if b % 2 == 0 else -1.0) - j * 0.25) - 1)) \
                    + 0.35 * np.exp(2.6 * (np.cos(thj - t * (1.3 if b % 2 == 0 else -1.0) - j * 0.25 - 2.6) - 1))
                dash = np.where((np.arange(nd) // 4 + j) % 5 == 0, 0.25, 1.0)  # small gaps, so each line reads as a dashed ring
                pts.append((_hexagon(thj, rr) @ Rb.T).astype(np.float32)); wts.append((glow * dash).astype(np.float32))
                hues.append(np.full(nd, 0.70 + 0.08 * b + 0.03 * j, dtype=np.float32))
            # bright nodes at the six corners, joined by short struts across the band
            ca = np.repeat(np.arange(6) * math.pi / 3, 9)
            cr = np.tile(np.linspace(rad - (count - 1) / 2 * gap - 0.02, rad + (count - 1) / 2 * gap + 0.02, 9), 6)
            strut = np.stack([np.cos(ca) * cr, np.sin(ca) * cr, np.zeros_like(ca)], axis=1)
            pts.append((strut @ Rb.T).astype(np.float32)); wts.append(np.full(54, 0.42, dtype=np.float32)); hues.append(np.full(54, 0.97, dtype=np.float32))
            # a tiny crystal riding the band
            sa = rc * (0.9 if b % 2 == 0 else -0.7) + b * 2.0
            centre = np.array([math.cos(sa) * rad, math.sin(sa) * rad, 0.0], dtype=np.float32)
            sat = (self.sat * 0.085) @ _rot_y(t * 2.0 + b).T + centre
            pts.append((sat @ Rb.T).astype(np.float32)); wts.append(np.full(len(sat), 0.50, dtype=np.float32)); hues.append(np.full(len(sat), 0.93, dtype=np.float32))

        # --- wake ripple: hexagons spreading out
        if shock > 0.01:
            th = np.linspace(0, 2 * math.pi, 240, endpoint=False)
            for p, strength in _ripple_steps(shock):
                pts.append((_hexagon(th + 0.5, 0.95 + p * 0.50) @ _rot_x(0.25).T).astype(np.float32))
                wts.append(np.full(240, 0.9 * strength, dtype=np.float32)); hues.append(np.full(240, 0.95, dtype=np.float32))

        # --- swirling core (same as the ball's)
        a_core = t * 2.2 / (0.25 + self.core_r) + self.phase[: len(self.core_r)]
        cc = self.core_dir * self.core_r[:, None]
        core = np.stack([cc[:, 0] * np.cos(a_core) - cc[:, 2] * np.sin(a_core), cc[:, 1], cc[:, 0] * np.sin(a_core) + cc[:, 2] * np.cos(a_core)], axis=1)
        pts.append((core * bloom @ R_in.T).astype(np.float32)); wts.append(np.full(len(core), 0.8 + 1.6 * level, dtype=np.float32)); hues.append(self.core_hue)
        # no all-over brightening with his voice (gain stays 1): the inner crystal carries it
        return self._draw(np.concatenate(pts), np.concatenate(wts), np.clip(np.concatenate(hues), 0, 1), scale, mix, fade, tint, tint_amt,
                          haze=0.12)



# ---------------------------------------------------------------- the gem (a 3D rhombus with an AI core)
class GemRenderer(Renderer):
    """A tall octahedron (a 3D rhombus) drawn as crisp lines of light, with a smaller one counter-rotating inside
    and a small neural network around its core.

    Data pulses run along the network's links, a scan plane sweeps down through the crystal, clean HUD rings with
    tick marks turn around its waist, and a ring of voice bars rises around it while he speaks."""

    RAD, TOP = 0.74, 1.20                  # corner radius at the waist, height of each tip
    SIDES = 5                              # 4 = a 3D rhombus (octahedron); 5 or 6 = pentagonal / hexagonal bipyramid
    BARS = 64                              # voice bars around the waist
    GROW, LIFT = 1.0, 0.0

    def __init__(self, size=288, quality=1.0, seed=5):
        super().__init__(size, quality, seed)
        rng = np.random.default_rng(seed)
        tau = 2 * math.pi
        N = self.SIDES
        a4 = np.arange(N) * tau / N
        E = np.stack([np.cos(a4) * self.RAD, np.zeros(N), np.sin(a4) * self.RAD], axis=1)
        U, D = np.array([0.0, self.TOP, 0.0]), np.array([0.0, -self.TOP, 0.0])
        edges = []  # (start, end, how bright)
        for k in range(N):
            k1 = (k + 1) % N
            edges += [(E[k], E[k1], 1.0), (U, E[k], 1.0), (D, E[k], 1.0)]
            mid = (E[k] + E[k1]) / 2
            edges += [(U, mid, 0.22), (D, mid, 0.22)]               # a faint line down the middle of each face
            for h in (0.25, 0.5, 0.75):                              # faint contour rings across the faces
                for tip in (U, D):
                    edges.append((tip + (E[k] - tip) * h, tip + (E[k1] - tip) * h, 0.20 if h != 0.5 else 0.30))
        self.Y_GT = self.Y_GB = 0.0
        self.E0 = np.array([e[0] for e in edges], dtype=np.float32)
        self.E1 = np.array([e[1] for e in edges], dtype=np.float32)
        lens = np.linalg.norm(self.E1 - self.E0, axis=1)
        per_unit = max(90, int(size * 0.62))
        pts, wts = [], []
        for (a, b, bright), ln in zip(edges, lens):
            n = max(4, int(ln * per_unit))
            s = (np.arange(n) + 0.5) / n
            pts.append(a[None, :] + (b - a)[None, :] * s[:, None])
            wts.append(np.full(n, bright, dtype=np.float32))
        self.f_p = np.concatenate(pts).astype(np.float32)
        self.f_w = np.concatenate(wts) ** 1.6 * np.float32(0.15 * 120.0 / per_unit)
        self.f_ph = (self.f_p[:, 0] * 2.1 + self.f_p[:, 2] * 1.3).astype(np.float32)
        self.corners = np.concatenate([E, [U, D]]).astype(np.float32)
        # the inner crystal: only its 12 main edges
        main = [(e0, e1) for (e0, e1, br) in edges if br == 1.0]
        ip = []
        for a, b in main:
            n = max(4, int(np.linalg.norm(b - a) * per_unit * 0.5))
            s = (np.arange(n) + 0.5) / n
            ip.append(a[None, :] + (b - a)[None, :] * s[:, None])
        self.in_p = np.concatenate(ip).astype(np.float32)
        self.in_w = np.float32(0.16 * 120.0 / per_unit / 0.5)
        # light streaks that glide along the edges
        n = int(170 * quality)
        self.s_e = rng.choice(np.flatnonzero(np.array([e[2] for e in edges]) >= 0.99), n)
        self.s_pos = rng.uniform(0, 1, n).astype(np.float32)
        self.s_om = (rng.uniform(0.15, 0.6, n) * rng.choice([-1, 1], n) / np.maximum(0.3, lens[self.s_e])).astype(np.float32)
        self.s_len = (rng.uniform(0.06, 0.16, n) / np.maximum(0.3, lens[self.s_e])).astype(np.float32)
        self.s_gain = rng.uniform(0.6, 1.3, n).astype(np.float32)
        # the neural network inside: nodes, the links between them, and pulses running along the links
        nn = 26
        yy = rng.uniform(-0.62, 0.62, nn)
        rr = self._hull(yy) * 0.62 * np.sqrt(rng.uniform(0.05, 1.0, nn))
        aa = rng.uniform(0, tau, nn)
        nodes = np.stack([np.cos(aa) * rr, yy, np.sin(aa) * rr], axis=1)
        nodes = np.concatenate([[[0.0, 0.0, 0.0]], nodes]).astype(np.float32)   # node 0 is the core
        d = np.linalg.norm(nodes[:, None] - nodes[None], axis=2)
        links = set()
        for i in range(len(nodes)):
            for j in np.argsort(d[i])[1:3 if i else 7]:
                links.add((min(i, j), max(i, j)))
        self.nodes = nodes
        self.n_ph = rng.uniform(0, tau, len(nodes)).astype(np.float32)
        self.links = np.array(sorted(links))
        self.l_a, self.l_b = nodes[self.links[:, 0]], nodes[self.links[:, 1]]
        ll = np.linalg.norm(self.l_b - self.l_a, axis=1)
        lp, li = [], []
        for k, ln in enumerate(ll):
            m = max(3, int(ln * per_unit * 0.55))
            s = (np.arange(m) + 0.5) / m
            lp.append(self.l_a[k] + (self.l_b[k] - self.l_a[k]) * s[:, None])
            li.append(np.full(m, ln, dtype=np.float32))
        self.lk_p = np.concatenate(lp).astype(np.float32)
        self.lk_w = np.float32(0.13 * 120.0 / per_unit / 0.55)
        np_ = 2 * len(self.links)
        self.p_link = np.tile(np.arange(len(self.links)), 2)
        self.p_ph = rng.uniform(0, 1, np_).astype(np.float32)
        self.p_om = (rng.uniform(0.35, 0.8, np_) * np.where(np.arange(np_) < len(self.links), 1, -1)).astype(np.float32)
        # voice bars: each has its own wobble so the ring looks like a live waveform
        self.b_ph = rng.uniform(0, tau, (self.BARS, 3)).astype(np.float32)
        self.b_fr = rng.uniform(4, 11, (self.BARS, 3)).astype(np.float32)
        self.ring_clock, self.last_t = 0.0, 0.0

    def _hull(self, y):
        """Radius of the stone at height y."""
        y = np.asarray(y, dtype=np.float32)
        return np.clip(self.RAD * (1 - np.abs(y) / self.TOP), 0.0, self.RAD)

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0, tint=None, tint_amt=0.0):
        K, tau = self.K, 2 * math.pi
        scale = scale / (1 + 0.32 * level)   # the stone keeps its size; the core and the voice bars carry his voice
        dt, self.last_t = min(0.2, max(0.0, t - self.last_t)), t
        self.ring_clock += dt * (1.0 + 1.8 * mix + 2.5 * level)
        busy_now = 1.0 + 1.6 * mix + 1.2 * level
        # moving parts advance by small steps, so a change of speed (thinking, speaking) never makes them jump
        self.flow_clock = getattr(self, "flow_clock", 0.0) + dt * busy_now
        self.scan_clock = getattr(self, "scan_clock", 0.0) + dt * (0.30 + 0.45 * mix)
        rc = self.ring_clock
        busy = 1.0 + 1.6 * mix + 1.2 * level
        view = _rot_x(0.36 + 0.08 * math.sin(t * 0.31))
        R = view @ _rot_y(spin * 0.8)
        pts, wts, hues = [], [], []
        body_p, body_w, body_h = [], [], []

        # --- the scan plane: sweeps down through the stone (faster while he thinks)
        span = 2 * self.TOP + 0.3
        scan = self.TOP + 0.15 - (self.scan_clock % 1.0) * span

        def scan_boost(y):
            return np.exp(-((y - scan) / 0.035) ** 2)

        # --- the cut: crisp edges, with a slow shimmer and the scan line lighting them up
        sh = 0.75 + 0.25 * np.sin(t * 1.3 + self.f_ph * 2.0)
        body_p.append(self.f_p); body_w.append(self.f_w * sh * (1 + 3.0 * scan_boost(self.f_p[:, 1])))
        body_h.append(np.full(len(self.f_p), 0.80, dtype=np.float32))
        # streaks gliding along the edges
        KS = 18
        s = (self.s_pos + self.s_om * self.flow_clock)[:, None] + (np.arange(KS) / (KS - 1) - 0.5)[None, :] * self.s_len[:, None]
        s = np.mod(s, 1.0)
        a, b = self.E0[self.s_e], self.E1[self.s_e]
        P = a[:, None, :] + (b - a)[:, None, :] * s[..., None]
        taper = np.sin(np.pi * (np.arange(KS) + 0.5) / KS)[None, :]
        body_p.append(P.reshape(-1, 3)); body_w.append(((self.s_gain * 0.40 * K / KS)[:, None] * taper).reshape(-1))
        body_h.append(np.full(P.shape[0] * KS, 0.93, dtype=np.float32))
        # bright corners
        body_p.append(np.repeat(self.corners, 4, axis=0)); body_w.append(np.full(len(self.corners) * 4, 0.30, dtype=np.float32))
        body_h.append(np.full(len(self.corners) * 4, 0.98, dtype=np.float32))
        # the slice the scan plane cuts through the stone
        r_scan = float(self._hull(scan))
        if r_scan > 0.02 and abs(scan) < self.TOP:
            th = np.linspace(0, tau, 180, endpoint=False)
            k4 = tau / self.SIDES
            rq = r_scan * math.cos(k4 / 2) / np.cos((th % k4) - k4 / 2)   # the slice of an octahedron is a square
            sl = np.stack([np.cos(th) * rq, np.full(180, scan), np.sin(th) * rq], axis=1)
            body_p.append(sl.astype(np.float32)); body_w.append(np.full(180, 0.10 + 0.06 * mix, dtype=np.float32))
            body_h.append(np.full(180, 0.72, dtype=np.float32))

        # --- the network: faint links, blinking nodes, pulses of data running between them
        body_p.append(self.lk_p); body_w.append(np.full(len(self.lk_p), self.lk_w * (1 + 0.6 * mix), dtype=np.float32))
        body_h.append(np.full(len(self.lk_p), 0.55, dtype=np.float32))
        blink = 0.35 + 0.65 * (0.5 + 0.5 * np.sin(t * 2.4 + self.n_ph)) ** 3
        body_p.append(np.repeat(self.nodes, 4, axis=0)); body_w.append(np.repeat(0.16 * blink * 1.5 * (1 + 0.8 * level), 4).astype(np.float32))
        body_h.append(np.full(len(self.nodes) * 4, 0.95, dtype=np.float32))
        f = np.mod(self.p_ph + self.p_om * self.flow_clock, 1.0)[:, None] + (np.arange(K) / (K - 1) - 1.0)[None, :] * 0.10
        f = np.clip(f, 0, 1)
        la, lb = self.l_a[self.p_link], self.l_b[self.p_link]
        P = la[:, None, :] + (lb - la)[:, None, :] * f[..., None]
        tail = ((np.arange(K) + 1) / K)[None, :] ** 2
        pw = 0.30 * (0.8 + 0.9 * mix + 1.2 * level)
        body_p.append(P.reshape(-1, 3)); body_w.append(np.repeat(np.full(len(f), pw, dtype=np.float32)[:, None] * tail, 1, axis=0).reshape(-1))
        body_h.append(np.full(P.shape[0] * K, 0.97, dtype=np.float32))

        bp = np.concatenate(body_p).astype(np.float32) * self.GROW
        bp[:, 1] += self.LIFT
        pts.append(bp @ R.T); wts.append(np.concatenate(body_w).astype(np.float32)); hues.append(np.concatenate(body_h))

        # --- a smaller crystal inside, turning the other way; it swells and brightens with his voice
        bloom = 1.0 + 0.9 * level
        R_in = view @ _rot_y(-spin * 1.7) @ _rot_x(0.15 * math.sin(t * 0.6))
        pts.append((self.in_p * (0.38 * (1 + 0.45 * level))) @ R_in.T)
        wts.append(np.full(len(self.in_p), self.in_w * (1 + 1.4 * level), dtype=np.float32))
        hues.append(np.full(len(self.in_p), 0.92, dtype=np.float32))
        # --- the core: a small bright heart that swells with his voice
        a_core = t * 2.2 / (0.25 + self.core_r) + self.phase[: len(self.core_r)]
        cc = self.core_dir * self.core_r[:, None] * 0.55
        core = np.stack([cc[:, 0] * np.cos(a_core) - cc[:, 2] * np.sin(a_core), cc[:, 1], cc[:, 0] * np.sin(a_core) + cc[:, 2] * np.cos(a_core)], axis=1)
        pts.append((core * bloom @ R.T).astype(np.float32)); wts.append(np.full(len(core), 0.55 + 1.4 * level, dtype=np.float32)); hues.append(self.core_hue)
        th = np.linspace(0, tau, 120, endpoint=False)
        halo = np.stack([np.cos(th), np.sin(th), np.zeros(120)], axis=1) * (0.16 + 0.10 * level) 
        pts.append(halo.astype(np.float32)); wts.append(np.full(120, 0.10 + 0.25 * level, dtype=np.float32)); hues.append(np.full(120, 0.9, dtype=np.float32))

        # --- voice bars around the waist (only while he speaks)
        if level > 0.02:
            ang = np.arange(self.BARS) * tau / self.BARS + spin * 0.8
            wob = (np.sin(t * self.b_fr + self.b_ph).mean(axis=1) * 0.5 + 0.5)
            ln = 0.04 + 0.30 * level * wob ** 1.5
            m = 10
            r = self.RAD + 0.14 + (np.arange(m) / (m - 1))[None, :] * ln[:, None]
            bars = np.stack([np.cos(ang)[:, None] * r, np.full_like(r, (self.Y_GT + self.Y_GB) / 2 + self.LIFT / self.GROW), np.sin(ang)[:, None] * r], axis=-1) * self.GROW
            pts.append((bars.reshape(-1, 3) @ view.T).astype(np.float32))
            wts.append(np.full(self.BARS * m, 0.16 * min(1.0, level * 3), dtype=np.float32))
            hues.append(np.full(self.BARS * m, 0.9, dtype=np.float32))

        # --- HUD rings: clean circles with tick marks, a few turning arcs, and a dotted data ring (around the waist)
        hud_from = len(pts)
        def circle(radius, n, tilt_x, tilt_z, prec, phase=0.0):
            th = np.arange(n) / n * tau + phase
            p = np.stack([np.cos(th), np.sin(th), np.zeros(n)], axis=1) * radius
            M = view @ _rot_y(prec) @ _rot_x(tilt_x) @ _rot_z(tilt_z)
            return th, (p @ M.T).astype(np.float32), M

        # ring 1: a thin circle with 72 ticks and a bright sweep travelling round it
        th, p, M = circle(1.30, 520, 1.32 + 0.10 * math.sin(t * 0.5), 0.0, 0.18 * rc)
        sweep = np.exp(3.2 * (np.cos(th - rc * 1.4) - 1))
        pts.append(p); wts.append((0.035 + 0.30 * sweep).astype(np.float32)); hues.append(np.full(len(p), 0.80, dtype=np.float32))
        ta = np.repeat(np.arange(72) * tau / 72, 5)
        major = (np.arange(72) % 6 == 0)
        tl = np.where(np.repeat(major, 5), 0.075, 0.035)
        tr = 1.30 + np.tile(np.linspace(0, 1, 5), 72) * tl
        tick = np.stack([np.cos(ta) * tr, np.sin(ta) * tr, np.zeros_like(ta)], axis=1) @ M.T
        pts.append(tick.astype(np.float32)); wts.append(np.where(np.repeat(major, 5), 0.10, 0.05).astype(np.float32))
        hues.append(np.full(len(tick), 0.85, dtype=np.float32))
        # two satellites riding ring 1, each with a short trail
        for k in range(2):
            sa = rc * 0.9 + k * math.pi + np.linspace(-0.35, 0, 14)
            sat = np.stack([np.cos(sa), np.sin(sa), np.zeros(14)], axis=1) * 1.30 @ M.T
            pts.append(sat.astype(np.float32)); wts.append((np.linspace(0, 1, 14) ** 2 * 0.55).astype(np.float32))
            hues.append(np.full(14, 0.98, dtype=np.float32))
        # ring 2: three arcs turning the other way
        th, p, M = circle(1.16, 420, 1.05, 0.4, -0.25 * rc + 1.7, phase=-0.6 * rc)
        arcs = (np.mod(th - (-0.6 * rc), tau / 3) < tau / 3 * 0.62).astype(np.float32)
        pts.append(p); wts.append((0.10 * arcs + 0.012).astype(np.float32)); hues.append(np.full(len(p), 0.75, dtype=np.float32))
        # ring 3: a wide, slow, dotted data ring with a binary-looking pattern
        th, p, M = circle(1.46, 240, 1.45, -0.3, 0.07 * rc + 0.8, phase=0.12 * rc)
        bits = ((np.arange(240) * 7919 // 13) % 5 > 1).astype(np.float32)
        pts.append(p); wts.append((0.07 * bits).astype(np.float32)); hues.append(np.full(len(p), 0.70, dtype=np.float32))

        off = (view @ np.array([0.0, (self.Y_GT + self.Y_GB) / 2 * self.GROW + self.LIFT, 0.0])).astype(np.float32)
        for i in range(hud_from, len(pts)):
            pts[i] = pts[i] + off

        # --- wake ripple: octagons spreading out from the waist
        if shock > 0.01:
            th = np.linspace(0, tau, 320, endpoint=False)
            k8 = tau / self.SIDES
            for pr, strength in _ripple_steps(shock):
                rr = (0.85 + pr * 0.60) * math.cos(k8 / 2) / np.cos((th % k8) - k8 / 2)
                ripple = np.stack([np.cos(th) * rr, np.full(320, (self.Y_GT + self.Y_GB) / 2 * self.GROW + self.LIFT), np.sin(th) * rr], axis=1) @ view.T
                pts.append(ripple.astype(np.float32)); wts.append(np.full(320, 0.55 * strength, dtype=np.float32))
                hues.append(np.full(320, 0.95, dtype=np.float32))

        return self._draw(np.concatenate(pts), np.concatenate(wts), np.clip(np.concatenate(hues), 0, 1), scale, mix, fade,
                          tint, tint_amt, haze=0.06)


# ---------------------------------------------------------------- the constellation (Poppy's look)
_TAU = 2 * math.pi


def _circ(r, n):
    th = np.arange(n) / n * _TAU
    return np.stack([np.cos(th) * r, np.sin(th) * r, np.zeros(n)], 1).astype(np.float32)


class _PlayBase(Renderer):
    """Small helpers for the playful shapes: collect points, the swirling core, wake ripples."""

    def __init__(self, size=288, quality=1.0, seed=5):
        super().__init__(size, quality, seed)
        self.rng = np.random.default_rng(seed)
        self.pu = max(90, int(size * 0.62))
        self.rc, self.last_t = 0.0, 0.0

    def clock(self, t, mix, level):
        dt, self.last_t = min(0.2, max(0.0, t - self.last_t)), t
        self.rc += dt * (1 + 1.8 * mix + 2.5 * level)
        return dt

    def add(self, P, w, h, out):
        P = np.asarray(P, np.float32)
        out[0].append(P)
        out[1].append(np.broadcast_to(np.asarray(w, np.float32), (len(P),)).copy())
        out[2].append(np.full(len(P), h, np.float32))

    def core(self, t, view, level, out, scale=0.6, off=(0, 0, 0)):
        bloom = 1 + 0.9 * level
        a = t * 2.2 / (0.25 + self.core_r) + self.phase[: len(self.core_r)]
        cc = self.core_dir * self.core_r[:, None] * scale
        c = np.stack([cc[:, 0] * np.cos(a) - cc[:, 2] * np.sin(a), cc[:, 1], cc[:, 0] * np.sin(a) + cc[:, 2] * np.cos(a)], 1)
        out[0].append((c * bloom @ view.T + np.array(off, np.float32)).astype(np.float32))
        out[1].append(np.full(len(c), 0.55 + 1.4 * level, np.float32))
        out[2].append(self.core_hue)

    def ripple(self, shock, r, out):
        if shock > 0.01:
            for pr, s in _ripple_steps(shock):
                self.add(_circ(r + 0.05 + pr * 0.75, 360), 0.45 * s, 0.95, out)

    def finish(self, out, scale, mix, fade, tint, tint_amt):
        return self._draw(np.concatenate(out[0]), np.concatenate(out[1]), np.clip(np.concatenate(out[2]), 0, 1),
                          scale, mix, fade, tint, tint_amt, haze=0.06)


class ConstellationRenderer(_PlayBase):
    """A network globe: thin rings, constellation links between twinkling nodes, ring discs on its sides that pulse
    like speakers when she talks, quick bursts along the links while she thinks, and sparkles orbiting around it."""

    R = 0.66
    SIZE = 1.22     # drawn this much bigger than the other shapes
    GAIN = 1.55     # and this much brighter

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        rng, R, pu = self.rng, self.R, self.pu
        # nodes scattered on the surface, linked to their nearest neighbours
        n = 150
        v = rng.normal(0, 1, (n, 3))
        v /= np.linalg.norm(v, axis=1, keepdims=True)
        self.nodes = (v * R).astype(np.float32)
        self.n_ph = rng.uniform(0, _TAU, n).astype(np.float32)
        self.n_sz = rng.choice([2, 3, 5], n, p=[0.5, 0.35, 0.15])
        self.n_hue = rng.uniform(0.75, 1.0, n).astype(np.float32)
        d = np.linalg.norm(self.nodes[:, None] - self.nodes[None], axis=2)
        links = set()
        for i in range(n):
            for j in np.argsort(d[i])[1:3]:
                if d[i, j] < 0.42:
                    links.add((min(i, j), max(i, j)))
        self.links = np.array(sorted(links))
        A, B = self.nodes[self.links[:, 0]], self.nodes[self.links[:, 1]]
        lp = []
        for a_, b_ in zip(A, B):   # links follow the curve of the globe
            m = max(6, int(np.linalg.norm(b_ - a_) * pu * 0.8))
            s = (np.arange(m) + 0.5) / m
            p = a_ + (b_ - a_) * s[:, None]
            lp.append(p / np.linalg.norm(p, axis=1, keepdims=True) * R)
        self.link_pts = np.concatenate(lp).astype(np.float32)
        self.link_w = np.float32(0.05 * 120.0 / pu / 0.8)
        self.link_a, self.link_b = A, B
        # thin rings: latitudes, meridians and two tilted orbit lines on the surface
        rings = []
        for lat in (-0.95, -0.55, -0.2, 0.2, 0.55, 0.95):
            r, y = R * math.cos(lat), R * math.sin(lat)
            c = _circ(r, max(60, int(_TAU * r * pu)))
            rings.append(np.stack([c[:, 0], np.full(len(c), y), c[:, 1]], 1))
        for lon in np.arange(5) * math.pi / 5:
            c = _circ(R, int(_TAU * R * pu))
            rings.append(np.stack([c[:, 0], c[:, 1], np.zeros(len(c))], 1) @ _rot_y(lon).T)
        for tz in (0.5, -0.7):
            c = _circ(R * 1.002, int(_TAU * R * pu))
            rings.append(np.stack([c[:, 0], np.zeros(len(c)), c[:, 1]], 1) @ _rot_z(tz).T)
        self.grid = np.concatenate(rings).astype(np.float32)
        self.grid_w = np.float32(0.045 * 120.0 / pu)
        # polar caps: small rings at the top and bottom
        caps = []
        for y in (0.93, -0.93):
            for f in (0.30, 0.18):
                c = _circ(R * f, 120)
                caps.append(np.stack([c[:, 0], np.full(120, R * y), c[:, 1]], 1))
        self.caps = np.concatenate(caps).astype(np.float32)
        # sparkles orbiting on tilted paths
        self.orbits = [(1.05, 0.35, 0.0, 1.0), (0.95, -0.5, 2.1, -1.3), (1.15, 1.1, 4.0, 0.8)]
        self.bursts = []
        self.next_burst = 0.0
        self.bounce_v = self.bounce_y = 0.0
        self.last_shock = 0.0
        # personality: head tilt, ear (side disc) pose, idle tricks, sparkle bursts
        self.tilt, self.tilt_target, self.next_tilt = 0.0, 0.0, 0.0
        self.ear = 0.0            # -1 droopy .. 0 relaxed .. 1 perked
        self.twirl = 0.0          # extra spin from a twirl trick
        self.trick, self.trick_t, self.next_trick = None, 0.0, 4.0
        self.idle_since = 0.0
        self.pops = []            # (born, direction, speed)
        self.prev_level = 0.0
        # moving parts advance by small steps, so speed changes (thinking, speaking) never make them jump
        self.tw_clock = 0.0       # node twinkle
        self.sp_clock = 0.0       # orbiting sparkles
        self.ear_orbit = 0.0      # how far the ears have circled while thinking
        self.orbit_w = 0.0        # 0 = ears at the sides, 1 = circling

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0, tint=None, tint_amt=0.0):
        dt = self.clock(t, mix, level)
        rng, R = self.rng, self.R
        out = ([], [], [])
        idle = level < 0.03 and mix < 0.05 and shock < 0.05
        if not idle:
            self.idle_since = t
            self.next_trick = t + self.rng.uniform(0.7, 1.6)   # a little trick soon after she finishes talking
        if shock > 0.6 and self.last_shock <= 0.6:   # woken: a hop and a curious head tilt
            self.bounce_v += 2.2
            self.tilt_target = rng.choice([-0.22, 0.22])
            self.next_tilt = t + 1.2
        self.last_shock = shock
        if level - self.prev_level > 0.25:            # a loud word: a little hop and a pop of sparkles
            self.bounce_v += 0.9
            for _ in range(5):
                self.pops.append((t, rng.uniform(0, _TAU), rng.uniform(0.9, 1.6)))
        self.prev_level = level
        # head tilt: sways to the beat while talking, settles otherwise
        if level > 0.05:
            self.tilt_target = 0.12 * math.sin(t * 5.0)
        elif t > self.next_tilt:
            self.tilt_target = rng.uniform(-0.06, 0.06)
            self.next_tilt = t + rng.uniform(2, 4)
        # ears: perked when listening, relaxed when idle, droopy when she's bored for a while
        ear_target = 1.0 if (shock > 0.05 or (mix < 0.05 and level < 0.03 and t - self.idle_since < 1.5)) else 0.0
        if idle and t - self.idle_since > 20:
            ear_target = -0.6
        # idle tricks every so often
        if idle and self.trick is None and t > self.next_trick:
            self.trick, self.trick_t = rng.choice(["twirl", "hop", "droop", "peek"]), t
        if not idle and self.trick is not None:
            self.trick = None
        tk = t - self.trick_t
        if self.trick == "twirl":
            self.twirl = _TAU * (0.5 - 0.5 * math.cos(math.pi * min(1.0, tk / 0.9)))
            if tk > 0.9:
                self.trick = None
        elif self.trick == "hop":
            if tk < dt * 1.5:
                self.bounce_v += 2.4
                for _ in range(10):
                    self.pops.append((t, rng.uniform(0, _TAU), rng.uniform(1.0, 1.8)))
            if tk > 0.8:
                self.trick = None
        elif self.trick == "droop":
            ear_target = -1.0
            if tk > 1.8:            # ...then snaps back awake
                ear_target, self.trick = 1.0, None
                self.bounce_v += 1.5
        elif self.trick == "peek":
            self.tilt_target = 0.28 * (1 if int(self.trick_t) % 2 else -1)
            if tk > 1.5:
                self.trick, self.tilt_target = None, 0.0
        if self.trick is None and tk > 0.3 and t > self.next_trick:
            self.next_trick = t + rng.uniform(4, 8)
        if self.trick is None and self.twirl:
            self.twirl = 0.0
        self.tilt += (self.tilt_target - self.tilt) * min(1, dt * 6)
        self.ear += (ear_target - self.ear) * min(1, dt * 5)
        self.bounce_v += (-self.bounce_y * 70 - self.bounce_v * 8) * dt
        self.bounce_y += self.bounce_v * dt
        scale = scale * (1 + 0.06 * self.bounce_y + 0.04 * max(0.0, self.ear)) / (1 + 0.32 * level)
        view = _rot_z(self.tilt) @ _rot_x(0.28 + 0.04 * math.sin(t * 0.8))
        Rm = view @ _rot_y(spin * 0.6 + self.twirl)
        sag = -0.05 * max(0.0, -self.ear)
        lift = np.array([0, 0.04 * math.sin(t * 1.7) + 0.10 * self.bounce_y + sag, 0], np.float32)

        # globe: rim, rings, caps
        self.add(_circ(R, 460) + lift, 0.10, 0.85, out)
        self.add(self.grid @ Rm.T + lift, self.grid_w * (1 + 0.5 * mix), 0.72, out)
        self.add(self.caps @ Rm.T + lift, 0.06, 0.85, out)
        # constellation links (faint) and twinkling nodes (flash with the voice)
        self.add(self.link_pts @ Rm.T + lift, self.link_w * (1 + 0.8 * mix), 0.8, out)
        self.tw_clock += dt * (2.5 + 5 * level)
        tw = (0.5 + 0.5 * np.sin(self.tw_clock + self.n_ph)) ** 3
        flash = 1 + 2.5 * level * (np.sin(t * 13 + self.n_ph * 3) > 0.6)
        np_ = self.nodes @ Rm.T + lift
        front = 0.55 + 0.45 * (np_[:, 2] < 0)   # nodes on the far side a little dimmer
        w = (0.20 + 0.75 * tw) * flash * front
        self.add(np.repeat(np_, self.n_sz, 0), np.repeat(w / self.n_sz * 2, self.n_sz), 0, out)
        out[2][-1] = np.repeat(self.n_hue, self.n_sz)
        # bursts: pulses racing along random links (many while thinking)
        if t > self.next_burst:
            self.bursts.append((t, rng.integers(len(self.links))))
            self.next_burst = t + rng.uniform(0.05, 0.5) / (1 + 6 * mix + 2 * level)
        keep = []
        for born, li in self.bursts:
            f = (t - born) / 0.45
            if f > 1:
                continue
            keep.append((born, li))
            s = np.clip(f - np.arange(10) * 0.04, 0, 1)
            p = self.link_a[li] + (self.link_b[li] - self.link_a[li]) * s[:, None]
            p = p / np.linalg.norm(p, axis=1, keepdims=True) * R
            self.add(p @ Rm.T + lift, 0.35 * (1 - np.arange(10) / 10), 0.98, out)
        self.bursts = keep

        # ring discs on the sides ("ears"): perk up and forward when listening, droop when bored, spin around her
        # while thinking, wiggle and pulse like speakers while talking
        # thinking: the ears spin up into circling her; afterwards they glide back to their place at the sides
        self.orbit_w += ((1.0 if mix > 0.5 else 0.0) - self.orbit_w) * min(1.0, dt * 2.5)
        if self.orbit_w > 0.05 and mix > 0.5:
            self.ear_orbit += dt * 2.2 * self.orbit_w
        else:
            home = round(self.ear_orbit / math.pi) * math.pi   # the nearest resting spot (the two ears look alike)
            self.ear_orbit += (home - self.ear_orbit) * min(1.0, dt * 3.0)
        orbit = self.ear_orbit
        for side in (-1, 1):
            up = 0.10 * self.ear                                  # perked ears sit higher, droopy ones lower
            lean = 0.35 * self.ear * side                         # perked: turned a little toward you
            wig = 0.18 * level * math.sin(t * 14 + side)          # wiggle while talking
            Md = view @ _rot_y(math.pi / 2 + lean) @ _rot_x(wig) @ _rot_z(-0.5 * min(0.0, self.ear) * side)
            ang = math.atan2(up, 1.0) * side + orbit
            cx, cy = side * math.cos(ang) * (R + 0.04), math.sin(ang) * (R + 0.04) * side + up * (1 - self.orbit_w)
            for k, (r, base_w) in enumerate(((0.20, 0.16), (0.27, 0.10))):
                pulse = 1 + 0.25 * level * (0.6 + 0.4 * math.sin(t * 11 + k))
                c = _circ(r * pulse, 200) @ Md.T
                c += (view @ np.array([cx * (1 + 0.04 * k), cy, 0.0])).astype(np.float32)
                self.add(c + lift, base_w * (1 + 1.2 * level + 0.4 * max(0.0, self.ear)), 0.92, out)
            if level > 0.05:   # sound rings leaving the speaker
                ph = (t * 1.8) % 1.0
                c = _circ(0.27 + 0.18 * ph, 200) @ Md.T
                c += (view @ np.array([cx + side * 0.25 * ph, cy, 0.0])).astype(np.float32)
                self.add(c + lift, 0.10 * level * (1 - ph), 0.9, out)

        # sparkle pops flying out of the globe
        keep = []
        for born, ang, spd in self.pops:
            age = t - born
            if age > 0.7:
                continue
            keep.append((born, ang, spd))
            d = R + spd * age * 0.6
            life = 1 - age / 0.7
            c = np.array([math.cos(ang) * d, math.sin(ang) * d, 0], np.float32)
            sz = 0.03 * life + 0.01
            star = np.concatenate([np.stack([np.linspace(-sz, sz, 10), np.zeros(10), np.zeros(10)], 1),
                                   np.stack([np.zeros(10), np.linspace(-sz, sz, 10), np.zeros(10)], 1)])
            self.add(star + c + lift, 0.30 * life, 1.0, out)
        self.pops = keep

        # sparkles orbiting with short trails
        sp = 1 + 1.2 * mix + 0.6 * level
        self.sp_clock += dt * sp
        for r, tilt, ph, dirn in self.orbits:
            M = view @ _rot_z(tilt) @ _rot_x(0.35)
            a = self.sp_clock * 0.9 * dirn + ph
            ta = a - dirn * np.linspace(0.7, 0, 34) * min(sp, 1.6)
            tr = np.stack([np.cos(ta) * r, np.zeros(34), np.sin(ta) * r], 1) @ M.T
            self.add(tr + lift, np.linspace(0, 1, 34) ** 2 * 0.18, 0.92, out)
            head = tr[-1]
            s = 0.035 * (1 + 0.4 * math.sin(t * 9 + ph))
            star = np.concatenate([np.stack([np.linspace(-s, s, 12), np.zeros(12), np.zeros(12)], 1),
                                   np.stack([np.zeros(12), np.linspace(-s, s, 12), np.zeros(12)], 1)])
            self.add(star + head + lift, 0.30, 1.0, out)

        self.core(t, view, level * 0.6, out, 0.35, off=lift)
        self.ripple(shock, R, out)
        out[1][:] = [w * self.GAIN for w in out[1]]
        return self.finish(out, scale * self.SIZE, mix, fade, tint, tint_amt)


# ---------------------------------------------------------------- the dodecahedron (twelve five-sided faces)
def _polygon(th, r, n):
    """Points on a flat regular n-sided outline (z = 0) of corner radius r, at angles th."""
    k = 2 * math.pi / n
    rr = r * math.cos(k / 2) / np.cos((th % k) - k / 2)
    return np.stack([np.cos(th) * rr, np.sin(th) * rr, np.zeros_like(th)], axis=-1)


def _dodecahedron(radius):
    """(20 corners, 30 edges as index pairs, 12 faces as rings of 5 corner indices)"""
    p = (1 + 5 ** 0.5) / 2
    v = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    for a in (-1 / p, 1 / p):
        for b in (-p, p):
            v += [(0, a, b), (a, b, 0), (b, 0, a)]
    v = np.array(v, dtype=np.float64)
    d = np.linalg.norm(v[:, None] - v[None], axis=2)
    edges = [(i, j) for i in range(20) for j in range(i + 1, 20) if abs(d[i, j] - 2 / p) < 1e-6]
    faces = []
    for n in [(0, s1, s2 * p) for s1 in (-1, 1) for s2 in (-1, 1)] + [(s1, s2 * p, 0) for s1 in (-1, 1) for s2 in (-1, 1)] \
            + [(s2 * p, 0, s1) for s1 in (-1, 1) for s2 in (-1, 1)]:
        n = np.array(n) / np.linalg.norm(n)
        idx = np.argsort(v @ n)[-5:]
        c = v[idx].mean(0)
        u = v[idx[0]] - c
        u /= np.linalg.norm(u)
        w = np.cross(n, u)
        ang = np.arctan2((v[idx] - c) @ w, (v[idx] - c) @ u)
        faces.append(idx[np.argsort(ang)])
    return (v / math.sqrt(3) * radius).astype(np.float32), edges, np.array(faces)


class DodecaRenderer(Renderer):
    """A pentagonal dodecahedron made of light: streaks circle each five-sided face and run out along its spokes,
    a smaller one counter-rotates inside, and bands of nested hexagonal rings turn around it."""

    RAD = 0.97
    # ring bands: (radius, hexagons in the band, gap, tilt, spin speed, precession speed, dashes per hexagon)
    BANDS = [(1.15, 4, 0.028, 1.30, 0.55, 0.16, 160), (1.28, 6, 0.026, 0.50, -0.40, -0.22, 180), (1.40, 3, 0.026, -0.85, 0.30, 0.12, 190)]

    def __init__(self, size=288, quality=1.0, seed=5):
        super().__init__(size, quality, seed)
        rng = np.random.default_rng(seed)
        self.v, self.edges, self.faces = _dodecahedron(self.RAD)
        self.fv = self.v[self.faces]                      # (12, 5, 3) corners of each face, in order
        self.fc = self.fv.mean(1)                         # (12, 3) face centres
        n = int(950 * quality)  # streaks circling the faces
        self.c_f = rng.integers(0, 12, n)
        self.c_h = np.sqrt(rng.uniform(0.03, 1.0, n)).astype(np.float32)
        self.c_h[rng.random(n) < 0.14] = 1.0  # a good share run along the real edges
        self.c_q = rng.uniform(0, 5, n).astype(np.float32)
        self.c_om = (rng.uniform(0.12, 0.5, n) * np.where(self.c_f % 2 == 0, 1, -1) * np.where(rng.random(n) < 0.85, 1, -1)).astype(np.float32)
        self.c_len = rng.uniform(0.2, 0.9, n).astype(np.float32)
        self.c_hue = rng.beta(2.2, 1.6, n).astype(np.float32)
        self.c_gain = rng.uniform(0.6, 1.4, n).astype(np.float32)
        self.c_ph = rng.uniform(0, 2 * math.pi, n).astype(np.float32)
        m = int(130 * quality)  # streaks running along the spokes, centre of a face to a corner
        self.m_f = rng.integers(0, 12, m)
        self.m_q = rng.integers(0, 5, m).astype(np.float32)
        self.m_h = rng.uniform(0, 1, m).astype(np.float32)
        self.m_om = rng.uniform(-0.28, 0.28, m).astype(np.float32)
        self.m_len = rng.uniform(0.12, 0.34, m).astype(np.float32)
        self.m_hue = rng.beta(2.0, 1.4, m).astype(np.float32)
        self.m_gain = rng.uniform(0.6, 1.3, m).astype(np.float32)
        # the frame: all 30 edges as fine lines of dots
        e = np.linspace(0, 1, 24)[:, None]
        self.frame = np.concatenate([self.v[i] * (1 - e) + self.v[j] * e for i, j in self.edges]).astype(np.float32)
        # soft edges: each edge is a faint line with a loose haze of dots around it, not one hard bright line
        self.frame_soft = (np.tile(self.frame, (3, 1)) + rng.normal(0, 0.016, (len(self.frame) * 3, 3))).astype(np.float32)
        self.frame_ph = np.concatenate([np.linspace(0, 1, 24) * 2 * math.pi + k * 0.9 for k in range(len(self.edges))])
        # facet lines: an inner pentagon and five spokes on every face
        q = np.concatenate([i + np.linspace(0, 1, 9, endpoint=False) for i in range(5)])
        f = np.repeat(np.arange(12), len(q))
        self.g_in = self.surf(f, np.full(len(f), 0.5, dtype=np.float32), np.tile(q, 12)).astype(np.float32)
        hh = np.linspace(0.08, 0.95, 9)
        f = np.repeat(np.arange(12), 5 * len(hh))
        self.g_sp = self.surf(f, np.tile(hh, 60).astype(np.float32), np.tile(np.repeat(np.arange(5.0), len(hh)), 12)).astype(np.float32)
        self.g_ph = rng.uniform(0, 2 * math.pi, len(self.g_in))
        nm = int(170 * quality)  # motes drifting inside
        d = rng.normal(size=(nm, 3))
        self.mo = (d / np.linalg.norm(d, axis=1, keepdims=True) * rng.uniform(0.25, 0.8, (nm, 1))).astype(np.float32)
        self.mo_ph = rng.uniform(0, 2 * math.pi, nm)
        e = np.linspace(0, 1, 5)[:, None]
        self.sat = np.concatenate([self.v[i] * (1 - e) + self.v[j] * e for i, j in self.edges]).astype(np.float32)
        self.ring_clock, self.last_t = 0.0, 0.0

    def surf(self, f, h, q):
        """A point on face f: h = 0 at the middle of the face, 1 on its edge; q runs 0..5 around its five sides."""
        i = np.floor(q).astype(np.int64) % 5
        fr = (q - np.floor(q))[..., None]
        rim = self.fv[f, i] * (1 - fr) + self.fv[f, (i + 1) % 5] * fr
        c = self.fc[f]
        return c + (rim - c) * h[..., None]

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0, tint=None, tint_amt=0.0):
        K = self.K
        scale = scale / (1 + 0.32 * level)  # nothing swells with his voice except the inner one
        dt, self.last_t = min(0.2, max(0.0, t - self.last_t)), t
        self.ring_clock += dt * (1.0 + 1.6 * mix + 3.2 * level)
        rc = self.ring_clock
        tilt = 0.40 + 0.10 * math.sin(t * 0.31)
        view = _rot_x(tilt)
        R_body = view @ _rot_y(spin) @ _rot_z(0.32 + 0.12 * math.sin(t * 0.23))
        R_in = _rot_x(tilt * 0.6 + 0.5) @ _rot_y(-spin * 1.7)
        k = (np.arange(K) / (K - 1) - 0.5)[None, :]
        taper = np.sin(np.pi * (np.arange(K) + 0.5) / K)[None, :]
        pts, wts, hues = [], [], []

        q = (self.c_q + self.c_om * t)[:, None] + k * self.c_len[:, None]
        P = self.surf(np.repeat(self.c_f[:, None], K, 1), self.c_h[:, None] * np.ones_like(q), q)
        tw = 0.78 + 0.22 * np.sin(t * (2.0 + self.c_gain) + self.c_ph)
        bp, bw, bh = [P.reshape(-1, 3)], [((self.c_gain * tw)[:, None] * taper * 0.58).reshape(-1)], [np.repeat(self.c_hue, K)]
        h = np.clip(((self.m_h + self.m_om * t) % 1.0)[:, None] + k * self.m_len[:, None], 0.0, 1.0)
        P = self.surf(np.repeat(self.m_f[:, None], K, 1), h, self.m_q[:, None] * np.ones_like(h))
        bp.append(P.reshape(-1, 3)); bw.append((self.m_gain[:, None] * taper * 0.50).reshape(-1)); bh.append(np.repeat(self.m_hue, K))
        pulse = np.exp(2.0 * (np.cos(self.frame_ph - t * 1.3) - 1))  # a slow, wide swell of light along each edge
        bp.append(self.frame); bw.append(0.13 + 0.20 * pulse); bh.append(np.full(len(self.frame), 0.80))
        bp.append(self.frame_soft); bw.append(np.tile(0.050 + 0.075 * pulse, 3)); bh.append(np.full(len(self.frame_soft), 0.68))
        bp.append(self.g_in); bw.append(0.08 + 0.10 * np.exp(3.0 * (np.cos(self.g_ph - t * 0.9) - 1))); bh.append(np.full(len(self.g_in), 0.55))
        bp.append(self.g_sp); bw.append(np.full(len(self.g_sp), 0.035)); bh.append(np.full(len(self.g_sp), 0.5))
        bp, bw, bh = np.concatenate(bp).astype(np.float32), np.concatenate(bw).astype(np.float32), np.concatenate(bh).astype(np.float32)
        rot = bp @ R_body.T
        front = 0.16 + 0.84 * np.clip(rot[:, 2] / self.RAD * 0.75 + 0.5, 0, 1) ** 1.6  # the far side stays faint, so the near faces read clearly
        pts.append(rot); wts.append(bw * front); hues.append(bh)
        pts.append(np.repeat(self.v, 4, axis=0) @ R_body.T); wts.append(np.full(80, 0.26, dtype=np.float32)); hues.append(np.full(80, 0.90, dtype=np.float32))
        mo = self.mo @ _rot_y(t * 0.15).T
        pts.append((mo @ R_body.T).astype(np.float32)); wts.append((0.30 * (0.5 + 0.5 * np.sin(t * 2.3 + self.mo_ph * 3)) ** 2).astype(np.float32)); hues.append(np.full(len(mo), 0.85, dtype=np.float32))
        # the smaller one inside: this is the part that swells and brightens with his voice
        bloom = 1.0 + 0.62 * level
        sel = slice(0, len(bp), 3)
        rin = (bp[sel] * 0.42 * bloom) @ R_in.T
        fin = 0.25 + 0.75 * np.clip(rin[:, 2] / (self.RAD * 0.42 * bloom) * 0.75 + 0.5, 0, 1) ** 1.4
        pts.append(rin); wts.append(bw[sel] * 1.45 * fin * (1 + 1.5 * level)); hues.append(np.clip(bh[sel] + 0.1, 0, 1))

        for b, (rad, count, gap, tx, spd, prec, nd) in enumerate(self.BANDS):
            Rb = view @ _rot_y(prec * rc + b * 2.1) @ _rot_x(tx + 0.22 * math.sin(t * 0.7 + b * 1.7)) @ _rot_z(spd * rc)
            th = np.arange(nd) / nd * 2 * math.pi
            for j in range(count):
                rr = rad + (j - (count - 1) / 2) * gap
                thj = th + (j % 2) * math.pi / nd
                sp = t * (1.3 if b % 2 == 0 else -1.0) + j * 0.25
                glow = 0.21 + 0.70 * np.exp(2.6 * (np.cos(thj - sp) - 1)) + 0.35 * np.exp(2.6 * (np.cos(thj - sp - 2.6) - 1))
                dash = np.where((np.arange(nd) // 4 + j) % 5 == 0, 0.25, 1.0)
                pts.append((_polygon(thj, rr, 6) @ Rb.T).astype(np.float32)); wts.append((glow * dash).astype(np.float32))
                hues.append(np.full(nd, 0.70 + 0.08 * b + 0.03 * j, dtype=np.float32))
            ca = np.repeat(np.arange(6) * math.pi / 3, 9)
            cr = np.tile(np.linspace(rad - (count - 1) / 2 * gap - 0.02, rad + (count - 1) / 2 * gap + 0.02, 9), 6)
            strut = np.stack([np.cos(ca) * cr, np.sin(ca) * cr, np.zeros_like(ca)], axis=1)
            pts.append((strut @ Rb.T).astype(np.float32)); wts.append(np.full(54, 0.42, dtype=np.float32)); hues.append(np.full(54, 0.97, dtype=np.float32))
            sa = rc * (0.9 if b % 2 == 0 else -0.7) + b * 2.0
            centre = np.array([math.cos(sa) * rad, math.sin(sa) * rad, 0.0], dtype=np.float32)
            sat = (self.sat * 0.075) @ _rot_y(t * 2.0 + b).T + centre
            pts.append((sat @ Rb.T).astype(np.float32)); wts.append(np.full(len(sat), 0.42, dtype=np.float32)); hues.append(np.full(len(sat), 0.93, dtype=np.float32))

        if shock > 0.01:  # wake ripple: pentagons spreading out
            th = np.linspace(0, 2 * math.pi, 240, endpoint=False)
            for p, strength in _ripple_steps(shock):
                pts.append((_polygon(th + math.pi / 2, 1.0 + p * 0.45, 5) @ (_rot_x(0.25) @ _rot_z(math.pi / 2 - 0.0)).T).astype(np.float32))
                wts.append(np.full(240, 0.9 * strength, dtype=np.float32)); hues.append(np.full(240, 0.95, dtype=np.float32))

        a_core = t * 2.2 / (0.25 + self.core_r) + self.phase[: len(self.core_r)]
        cc = self.core_dir * self.core_r[:, None]
        core = np.stack([cc[:, 0] * np.cos(a_core) - cc[:, 2] * np.sin(a_core), cc[:, 1], cc[:, 0] * np.sin(a_core) + cc[:, 2] * np.cos(a_core)], axis=1)
        pts.append((core * bloom @ R_in.T).astype(np.float32)); wts.append(np.full(len(core), 0.8 + 1.6 * level, dtype=np.float32)); hues.append(self.core_hue)
        return self._draw(np.concatenate(pts), np.concatenate(wts), np.clip(np.concatenate(hues), 0, 1), scale, mix, fade, tint, tint_amt,
                          haze=0.12)


# ---------------------------------------------------------------- the video ball (your Jarvis clips, with the rings set moving)
OUT_LO, OUT_HI, OUT_R = 84, 104, 93  # where the outermost circle sits in the clip (pixels at 320 px)
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ball_assets")


class VideoRenderer:
    """Plays the moving light-network from your clips and rebuilds the still parts (outer circle, inner circles,
    equator ring) from measured profiles, so they can turn, tilt and shimmer instead of sitting there."""
    draws_scale = True  # the window does the zooming (cheap); render() just makes the picture

    def __init__(self, quality=1.0):
        import av
        with open(os.path.join(ASSETS, "rings.json")) as f:
            meta = json.load(f)
        self.N = N = meta["size"]
        self.px = N
        self.cb, self.cr, self.a, self.b = meta["sphere_centre"], meta["ring_centre"], meta["ring_a"], meta["ring_b"]
        yy, xx = np.mgrid[0:N, 0:N].astype(np.float32)
        self.xx, self.yy = xx, yy
        self.r = np.hypot(xx - self.cb[0], yy - self.cb[1])
        self.th_b = np.arctan2(yy - self.cb[1], xx - self.cb[0])
        self.vid, self.body, self.ringq, self.outq = {}, {}, {}, {}
        for tag in ("gold", "blue"):
            c = av.open(os.path.join(ASSETS, tag + ".mp4"))
            self.vid[tag] = np.stack([f.to_ndarray(format="rgb24") for f in c.decode(video=0)])
            c.close()
            if self.vid[tag].shape[1:3] != (N, N):
                raise RuntimeError(f"{tag}.mp4 is {self.vid[tag].shape[2]}x{self.vid[tag].shape[1]}, expected {N}x{N}: "
                                   "it looks like your original video; use the gold.mp4 / blue.mp4 sent with ball.py")
            self.body[tag] = np.array(meta[tag]["body"], np.float32)   # (3, R) radial profile
            self.ringq[tag] = np.array(meta[tag]["ring"], np.float32)  # (3, U) ring cross-section
            PB = self.body[tag]  # lift the sharp outline circle out of the body so it can move by itself
            lo, hi = OUT_LO, OUT_HI
            base = PB[:, lo][:, None] + (PB[:, hi] - PB[:, lo])[:, None] * np.linspace(0, 1, hi - lo + 1)[None, :]
            self.outq[tag] = np.clip(PB[:, lo:hi + 1] - base, 0, None)
            PB[:, lo:hi + 1] = base
        self.nf = len(self.vid["gold"])
        self.clock = 0.0
        self.ring_ang = 0.0
        self.out_ang = 0.0
        self.last_t = 0.0

    def _still(self, tag, t, ph):
        """sphere + nested circles + equator ring, animated"""
        PB, Q = self.body[tag], self.ringq[tag]
        R = PB.shape[1]
        breathe = 1.0 + 0.012 * math.sin(t * 1.7)
        ri = np.clip((self.r / breathe).astype(np.int32), 0, R - 1)
        # the circles shimmer: bright arcs travelling around them in opposite directions
        wob = (0.78 + 0.22 * np.cos(2 * self.th_b - ph * 1.3)) * (0.5 + 0.5 * np.clip((self.r - 45) / 60, 0, 1)) \
            + (0.5 - 0.5 * np.clip((self.r - 45) / 60, 0, 1))
        wob = wob * (0.9 + 0.1 * np.cos(3 * self.th_b + ph * 0.8))
        body = PB[:, ri].transpose(1, 2, 0) * wob[..., None]
        # the ring: tilts and wobbles like a gyroscope, with a bright spot orbiting it
        phi = self.ring_ang  # the ring spins on its own, independent of the sphere
        bb = self.b * (1.0 + 0.55 * math.sin(t * 0.8 + 0.6))  # and nods towards / away from you
        cs, sn = math.cos(phi), math.sin(phi)
        dx, dy = self.xx - self.cr[0], self.yy - self.cr[1]
        xp, yp = (dx * cs + dy * sn) / self.a, (-dx * sn + dy * cs) / bb
        u = np.hypot(xp, yp)
        th = np.arctan2(yp, xp)
        ui = np.clip((u * 100).astype(np.int32), 0, Q.shape[1] - 1)
        spot = np.exp(2.6 * (np.cos(th - ph * 1.6) - 1)) + 0.6 * np.exp(2.6 * (np.cos(th - ph * 1.6 - math.pi) - 1))
        ring = Q[:, ui].transpose(1, 2, 0) * (0.62 + 1.1 * spot)[..., None]
        # the outermost circle: its own ring, turning and tipping independently of everything else
        psi = self.out_ang
        tilt = 0.72 + 0.28 * math.cos(t * 0.6 + 1.0)
        c2, s2 = math.cos(psi), math.sin(psi)
        dx, dy = self.xx - self.cb[0], self.yy - self.cb[1]
        xo, yo = (dx * c2 + dy * s2) / OUT_R, (-dx * s2 + dy * c2) / (OUT_R * tilt)
        uo = np.hypot(xo, yo)
        idx = np.rint(uo * OUT_R - OUT_LO).astype(np.int32)
        ok = (idx >= 0) & (idx <= OUT_HI - OUT_LO)
        tho = np.arctan2(yo, xo)
        arcs = 0.45 + 0.9 * np.exp(2.2 * (np.cos(tho - ph * 0.9) - 1)) + 0.5 * np.exp(2.2 * (np.cos(tho - ph * 0.9 - 2.4) - 1))
        outer = self.outq[tag][:, np.clip(idx, 0, OUT_HI - OUT_LO)].transpose(1, 2, 0) * (arcs * ok)[..., None]
        return body + ring + outer

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0, tint=None, tint_amt=0.0):
        dt, self.last_t = max(0.0, t - self.last_t), t
        self.clock += dt * (1.0 + 1.1 * mix + 0.7 * level)
        self.ring_ang += dt * RING_SPIN * (1.0 + 1.2 * mix + 0.8 * level)
        self.out_ang += dt * OUT_SPIN * (1.0 + 1.2 * mix + 0.8 * level)
        fp = (self.clock * 30.0) % self.nf
        i0, w = int(fp), fp - int(fp)
        i1 = (i0 + 1) % self.nf
        ph = spin * 2.2
        out = None
        for tag, wt in (("gold", 1.0 - mix), ("blue", mix)):
            if wt < 0.01:
                continue
            dyn = self.vid[tag][i0].astype(np.float32) * (1 - w) + self.vid[tag][i1].astype(np.float32) * w
            layer = (dyn + self._still(tag, t, ph)) * wt
            out = layer if out is None else out + layer
        out *= (1.0 + 0.55 * level) * (1.0 / 255.0)
        burst = None
        if shock > 0.001:  # the wake ripple: rings spreading out from the ball
            burst = np.zeros_like(self.r)
            for p, strength in _ripple_steps(shock):
                burst += np.exp(-((self.r - (20.0 + p * 132.0)) / (4.0 + 3.0 * p)) ** 2) * strength * 0.9
        own = _rgb(RIPPLE_COLOR)
        if burst is not None and own is None:  # same colour as the ball: add it first so it is tinted with the rest
            col = np.array([1.0, 0.7, 0.25], np.float32) * (1 - mix) + np.array([0.35, 0.65, 1.0], np.float32) * mix
            out = out + burst[..., None] * col
        out = _recolor(np.clip(out * fade, 0, 1), tint, tint_amt)
        if burst is not None and own is not None:
            out = np.clip(out + burst[..., None] * own * fade, 0, 1)
        a = out.max(axis=2, keepdims=True)
        # soft glow falloff at the very edge of the picture so nothing gets cut off
        edge = np.clip((self.N / 2 - np.hypot(self.xx - self.N / 2, self.yy - self.N / 2)) / 18, 0, 1)[..., None]
        out, a = out * edge, a * edge
        return np.ascontiguousarray((np.concatenate([out, a], axis=2) * 255).astype(np.uint8))


# ---------------------------------------------------------------- the behaviour: when to show, how big, what colour
def _ease_out_back(p):
    c1, c3 = 1.35, 2.35
    return 1 + c3 * (p - 1) ** 3 + c1 * (p - 1) ** 2


class Controller:
    LINGER = float(os.environ.get("JARVIS_BALL_LINGER", "2.5"))

    def __init__(self):
        self.state, self.t = "idle", 0.0
        self.alpha, self.idle_for, self.pop, self.shock = 0.0, 99.0, 1.0, 0.0
        self.want_level = self.level = 0.0
        self.mix, self.spin = 0.0, 0.0
        self.tint, self.tint_amt = np.ones(3, dtype=np.float32), 0.0
        self.preview, self.preview_left = None, 0.0  # a state shown for a moment after its colour is changed

    def show_preview(self, state, seconds=2.5):
        if self.state in ("idle", "sleeping"):  # never interrupt him while he is busy
            if self.alpha < 0.08:
                self.pop = 0.0
            self.preview, self.preview_left = state, seconds

    def look(self):
        """The state the ball is dressed as: the real one, or the one being previewed."""
        return self.preview if self.preview_left > 0 and self.state in ("idle", "sleeping") else self.state

    def on_message(self, m):
        st = m.get("state")
        if st:
            if st in ("listening", "thinking", "speaking") and self.alpha < 0.08:
                self.pop = 0.0  # summoned: pop in
                self.shock = 1.0 if RIPPLE else 0.0
            elif st == "listening" and self.state != "listening" and RIPPLE:
                self.shock = 1.0  # heard his name while already on screen: ripple again
            if st == "idle" and self.state != "idle":
                self.idle_for = 0.0
            self.state = st
        if isinstance(m.get("mouth"), (int, float)):
            self.want_level = float(m["mouth"])

    def wants_visible(self):
        if self.state in ("listening", "thinking", "speaking"):
            return True
        if self.preview_left > 0 and self.state in ("idle", "sleeping"):
            return True
        return self.state == "idle" and self.idle_for < self.LINGER

    def active(self):
        return self.alpha > 0.003 or self.wants_visible()

    def step(self, dt):
        self.t += dt
        self.preview_left = max(0.0, self.preview_left - dt)
        if self.state == "idle":
            self.idle_for += dt
        want = 1.0 if self.wants_visible() else 0.0
        rate = 4.5 if want else (7.0 if self.state == "sleeping" and self.preview_left <= 0 else 2.0)
        self.alpha += max(-rate * dt, min(rate * dt, want - self.alpha))
        self.pop = min(1.0, self.pop + dt / 0.6)
        self.shock = max(0.0, self.shock - dt / max(0.2, RIPPLE_SECONDS))
        # colour: ease towards the colour set for this state in the colour panel
        target = _rgb(FORCE_COLOR or STATE_COLOR.get(self.look(), "original"))
        k = 1.0 if self.alpha < 0.08 else min(1.0, dt * COLOR_FADE)  # nothing on screen yet: no need to fade
        if target is None:
            self.tint_amt += (0.0 - self.tint_amt) * k
        else:
            if self.tint_amt < 0.02:
                self.tint = target.copy()
            else:
                self.tint += (target - self.tint) * k
            self.tint_amt += (1.0 - self.tint_amt) * k
        if self.state != "speaking":
            self.want_level = 0.0
        self.level += (self.want_level - self.level) * min(1.0, dt * (16 if self.want_level > self.level else 7))
        self.mix += ((1.0 if self.look() == "thinking" else 0.0) - self.mix) * min(1.0, dt * 4.5)
        self.listen_w = getattr(self, "listen_w", 0.0)
        self.listen_w += ((1.0 if self.look() == "listening" else 0.0) - self.listen_w) * min(1.0, dt * 5.0)
        speed = 0.38 + 1.5 * self.mix + 0.8 * self.level
        self.spin += speed * dt

    def frame_args(self):
        scale = _ease_out_back(self.pop) * (1 + 0.32 * self.level)
        scale *= (0.80 + 0.20 * self.alpha)  # shrinks a little as it fades away
        scale *= 1.0 - self.mix * (0.07 - 0.03 * math.sin(self.t * 3.2))       # eases in and out with thinking
        scale *= 1.0 + self.listen_w * LISTEN_PULSE * math.sin(self.t * 5.0)
        return dict(t=self.t, spin=self.spin, scale=scale, level=self.level, mix=self.mix,
                    fade=min(1.0, self.alpha * 1.15), shock=self.shock, tint=self.tint, tint_amt=self.tint_amt)


QUALITY = {"low": (0.7, 0.55), "medium": (1.0, 1.0), "high": (1.0, 1.35)}  # (picture size as a share of the window, how many light streaks)


# ---------------------------------------------------------------- the see-through window (PySide6)
def run_overlay(demo=False):
    from PySide6.QtCore import QObject, QRectF, Qt, QThread, QTimer, Signal
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    size = int(os.environ.get("JARVIS_BALL_SIZE", "420"))
    share, density = QUALITY.get(os.environ.get("JARVIS_BALL_QUALITY", "medium").lower(), QUALITY["medium"])
    gen_px = int(round(size * share / 2)) * 2  # the generated shapes are drawn at the size they are shown

    def build(shape):
        """(renderer, picture size in pixels) for a shape."""
        if shape == "crystal":
            return CrystalRenderer(gen_px, density), gen_px
        if shape == "dodecahedron":
            return DodecaRenderer(gen_px, density), gen_px
        if shape == "gem":
            return GemRenderer(gen_px, density), gen_px
        if shape == "constellation":
            return ConstellationRenderer(gen_px, density), gen_px
        if shape == "ball":
            try:
                r = VideoRenderer(density)
                return r, r.px
            except Exception as e:  # no clips / no PyAV: fall back to the generated ball
                print("ball: using the generated ball (", e, ")", file=sys.stderr)
        return Renderer(gen_px, density), gen_px

    cur = {"shape": SHAPE}
    cur["r"], cur["px"] = build(SHAPE)
    ctrl = Controller()

    class Overlay(QWidget):
        def __init__(self):
            flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput
            super().__init__(None, flags)
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WA_ShowWithoutActivating, True)
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.setFocusPolicy(Qt.NoFocus)
            self.resize(size, size)
            self.frame = None
            self.zoom = 1.0
            geo = QGuiApplication.primaryScreen().availableGeometry()
            pos, m = os.environ.get("JARVIS_BALL_POS", "bottom-right").lower(), 12
            x = geo.left() + m if "left" in pos else geo.right() - size - m + 1
            y = geo.top() + m if "top" in pos else geo.bottom() - size - m + 1
            if pos == "center":
                x, y = geo.center().x() - size // 2, geo.center().y() - size // 2
            self.move(x, y)

        def paintEvent(self, _):
            if self.frame is None:
                return
            p = QPainter(self)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            side = self.width() / 1.25 * self.zoom if getattr(cur["r"], "draws_scale", False) else self.width()
            c = self.width() / 2
            p.drawImage(QRectF(c - side / 2, c - side / 2, side, side), self.frame)
            p.end()

    panel = [None]
    if os.environ.get("JARVIS_TIMER_UI", "1") != "0":
        try:  # the timer panel is optional: if it can't start, the ball carries on without it
            from timerpanel import TimerPanel
            panel[0] = "pending"
        except Exception as e:
            print("ball: no timer panel (", e, ")", file=sys.stderr)

    class Reader(QThread):  # reads state changes sent by jarvis.py, one JSON line each
        message = Signal(dict)
        closed = Signal()

        def run(self):
            for line in sys.stdin:
                try:
                    self.message.emit(json.loads(line))
                except ValueError:
                    pass
            self.closed.emit()

    app = QApplication(sys.argv[:1])
    win = Overlay()
    if panel[0] == "pending":
        panel[0] = TimerPanel()

    def panel_color():  # the panel wears the ball's "idle" colour (gold when that is "original")
        return _rgb(FORCE_COLOR or STATE_COLOR.get("idle", "original"))
    last = [time.perf_counter()]

    def tick():
        now = time.perf_counter()
        dt, last[0] = min(0.1, now - last[0]), now
        ctrl.step(dt)
        if not ctrl.active():
            timer.stop()
            win.hide()
            return
        fa = ctrl.frame_args()
        renderer, render_px = cur["r"], cur["px"]
        win.zoom = fa["scale"] if getattr(renderer, "draws_scale", False) else 1.0
        if getattr(renderer, "draws_scale", False):
            fa["scale"] = 1.0
        arr = renderer.render(**fa)
        win.frame = QImage(arr.data, render_px, render_px, render_px * 4, QImage.Format_RGBA8888_Premultiplied).copy()
        win.update()
        dump = os.environ.get("JARVIS_BALL_DUMP")  # testing aid: save every 4th frame as a PNG
        if dump:
            tick.n = getattr(tick, "n", 0) + 1
            if tick.n % 4 == 0:
                win.frame.save(os.path.join(dump, f"frame_{tick.n:05d}.png"))

    timer = QTimer()
    timer.setTimerType(Qt.PreciseTimer)  # the default timer on Windows only ticks every ~15 ms, which made frames arrive unevenly
    timer.setInterval(16)  # as fast as the picture can be drawn, up to about 60 a second; the motion follows real time
    timer.timeout.connect(tick)

    def route(m):  # timer news goes to the panel, everything else to the ball
        p = panel[0]
        if p is not None:
            if "timers" in m:
                p.set_color(panel_color())
                p.set_timers(m["timers"])
            if "timer_done" in m:
                p.done(m["timer_done"])
            if "state" in m:
                p.set_hidden(m["state"] == "sleeping")  # a game is on: keep the screen clear
        if any(k in m for k in ("state", "mouth")) or not any(k in m for k in ("timers", "timer_done")):
            wake(m)

    def wake(m):
        ctrl.on_message(m)
        if ctrl.wants_visible() and not timer.isActive():
            last[0] = time.perf_counter()
            win.show()
            timer.start()

    seen = [os.path.getmtime(SETTINGS) if os.path.exists(SETTINGS) else 0.0]

    def watch_settings():  # a colour picked in the tray menu: apply it now and show it for a moment
        try:
            m = os.path.getmtime(SETTINGS)
        except OSError:
            return
        if m == seen[0]:
            return
        seen[0] = m
        changed = load_colors()
        if panel[0] is not None:
            panel[0].set_color(panel_color())
        if SHAPE != cur["shape"]:  # a new shape picked in the tray: swap it in
            try:
                cur["r"], cur["px"] = build(SHAPE)
                cur["shape"] = SHAPE
                changed = changed or ["speaking"]
            except Exception as e:
                print("ball: couldn't switch shape (", e, ")", file=sys.stderr)
        if changed:
            ctrl.show_preview("speaking" if len(changed) > 1 else changed[0])
            wake({})

    watcher = QTimer()
    watcher.setInterval(700)
    watcher.timeout.connect(watch_settings)
    watcher.start()

    if demo:
        reel = [("idle", 2.5), ("listening", 1.6), ("thinking", 2.6), ("speaking", 6.0), ("idle", 4.5)]
        class Feeder(QObject):
            msg = Signal(dict)

        feeder = Feeder()
        feeder.msg.connect(route)  # signals cross threads safely; QTimer.singleShot from a plain thread does not

        def run_demo():
            import random
            while True:
                for state, secs in reel:
                    feeder.msg.emit({"state": state})
                    t0, v = time.time(), 0.0
                    while time.time() - t0 < secs:
                        if state == "speaking":
                            v += ((random.uniform(0.2, 1.0) if random.random() < 0.8 else 0.05) - v) * 0.6
                            feeder.msg.emit({"mouth": v})
                        time.sleep(0.06)

        threading.Thread(target=run_demo, daemon=True).start()
    else:
        reader = Reader()
        reader.message.connect(route)
        reader.closed.connect(app.quit)
        reader.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    run_overlay(demo="--demo" in sys.argv)
