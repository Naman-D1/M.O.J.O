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
    JARVIS_BALL_QUALITY   low, medium (default) or high: fewer or more light streaks
"""

import json
import math
import os
import sys
import threading
import time

import numpy as np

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

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0):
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
            ring = np.stack([np.cos(th), np.sin(th), np.zeros_like(th)], axis=-1) * (1.0 + (1 - shock) * 0.55)
            ring = (ring @ _rot_x(1.25).T).astype(np.float32)
            pts.append(ring)
            wts.append(np.full(len(ring), 0.9 * shock, dtype=np.float32))
            hues.append(np.full(len(ring), 0.95, dtype=np.float32))

        # --- core: points spiral faster the closer they are to the centre
        a_core = t * 2.2 / (0.25 + self.core_r) + self.phase[: len(self.core_r)]
        cc = self.core_dir * self.core_r[:, None]
        core = np.stack([cc[:, 0] * np.cos(a_core) - cc[:, 2] * np.sin(a_core), cc[:, 1], cc[:, 0] * np.sin(a_core) + cc[:, 2] * np.cos(a_core)], axis=1)
        pts.append((core @ R_in.T).astype(np.float32))
        wts.append(np.full(len(core), 0.8 + 0.8 * level, dtype=np.float32))
        hues.append(self.core_hue)

        pos = np.concatenate(pts)
        w = np.concatenate(wts)
        hue = np.concatenate(hues)

        # --- project with a little perspective
        z = pos[:, 2]
        persp = 3.2 / (3.2 - z * 0.85)
        radius_px = 0.30 * S * scale
        X = S / 2 + pos[:, 0] * persp * radius_px
        Y = S / 2 - pos[:, 1] * persp * radius_px
        depth = np.clip((z + 1.2) / 2.4, 0, 1)
        w = w * (0.20 + 0.80 * depth ** 1.25) * (1 + 0.9 * level)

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

        tight = _box_blur(_box_blur(img, 1), 1)
        wide = _box_blur(_box_blur(img, max(2, S // 40)), max(2, S // 40))
        tint = (1 - mix) * np.array([1.0, 0.45, 0.06], dtype=np.float32) + mix * np.array([0.1, 0.45, 1.0], dtype=np.float32)
        acc = 0.70 * img + 1.05 * tight + 1.70 * wide + 0.16 * self.haze * tint
        rgb = 1.0 - np.exp(-1.75 * acc)
        alpha = rgb.max(axis=2, keepdims=True)
        out = np.concatenate([rgb, alpha], axis=2) * float(fade)
        return np.ascontiguousarray((out * 255).astype(np.uint8))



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

    def render(self, t, spin, scale=1.0, level=0.0, mix=0.0, fade=1.0, shock=0.0):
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
        if shock > 0.001:  # summon shock ring
            rr = (1.0 - shock) * 150.0 + 20
            ring = np.exp(-((self.r - rr) / 5.0) ** 2) * shock * 0.9
            col = np.array([1.0, 0.7, 0.25], np.float32) * (1 - mix) + np.array([0.35, 0.65, 1.0], np.float32) * mix
            out = out + ring[..., None] * col
        out = np.clip(out * fade, 0, 1)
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

    def on_message(self, m):
        st = m.get("state")
        if st:
            if st in ("listening", "thinking", "speaking") and self.alpha < 0.08:
                self.pop, self.shock = 0.0, 1.0  # summoned: pop in with a burst
            if st == "idle" and self.state != "idle":
                self.idle_for = 0.0
            self.state = st
        if isinstance(m.get("mouth"), (int, float)):
            self.want_level = float(m["mouth"])

    def wants_visible(self):
        if self.state in ("listening", "thinking", "speaking"):
            return True
        return self.state == "idle" and self.idle_for < self.LINGER

    def active(self):
        return self.alpha > 0.003 or self.wants_visible()

    def step(self, dt):
        self.t += dt
        if self.state == "idle":
            self.idle_for += dt
        want = 1.0 if self.wants_visible() else 0.0
        rate = 4.5 if want else (7.0 if self.state == "sleeping" else 2.0)
        self.alpha += max(-rate * dt, min(rate * dt, want - self.alpha))
        self.pop = min(1.0, self.pop + dt / 0.6)
        self.shock = max(0.0, self.shock - dt / 1.1)
        if self.state != "speaking":
            self.want_level = 0.0
        self.level += (self.want_level - self.level) * min(1.0, dt * (16 if self.want_level > self.level else 7))
        self.mix += ((1.0 if self.state == "thinking" else 0.0) - self.mix) * min(1.0, dt * 4.5)
        speed = 0.38 + 1.5 * self.mix + 0.8 * self.level
        self.spin += speed * dt

    def frame_args(self):
        scale = _ease_out_back(self.pop) * (1 + 0.32 * self.level)
        scale *= (0.80 + 0.20 * self.alpha)  # shrinks a little as it fades away
        if self.state == "thinking":
            scale *= 0.93 + 0.03 * math.sin(self.t * 3.2)
        return dict(t=self.t, spin=self.spin, scale=scale, level=self.level, mix=self.mix,
                    fade=min(1.0, self.alpha * 1.15), shock=self.shock)


QUALITY = {"low": (208, 0.55), "medium": (288, 1.0), "high": (352, 1.35)}


# ---------------------------------------------------------------- the see-through window (PySide6)
def run_overlay(demo=False):
    from PySide6.QtCore import QObject, QRectF, Qt, QThread, QTimer, Signal
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    size = int(os.environ.get("JARVIS_BALL_SIZE", "420"))
    render_px, density = QUALITY.get(os.environ.get("JARVIS_BALL_QUALITY", "medium").lower(), QUALITY["medium"])
    try:
        renderer = VideoRenderer(density)
        render_px = renderer.px
    except Exception as e:  # no clips / no PyAV: fall back to the generated ball
        print("ball: using the generated ball (", e, ")", file=sys.stderr)
        renderer = Renderer(render_px, density)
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
            side = self.width() / 1.25 * self.zoom if getattr(renderer, "draws_scale", False) else self.width()
            c = self.width() / 2
            p.drawImage(QRectF(c - side / 2, c - side / 2, side, side), self.frame)
            p.end()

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
    timer.setInterval(33)
    timer.timeout.connect(tick)

    def wake(m):
        ctrl.on_message(m)
        if ctrl.wants_visible() and not timer.isActive():
            last[0] = time.perf_counter()
            win.show()
            timer.start()

    if demo:
        reel = [("idle", 2.5), ("listening", 1.6), ("thinking", 2.6), ("speaking", 6.0), ("idle", 4.5)]
        class Feeder(QObject):
            msg = Signal(dict)

        feeder = Feeder()
        feeder.msg.connect(wake)  # signals cross threads safely; QTimer.singleShot from a plain thread does not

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
        reader.message.connect(wake)
        reader.closed.connect(app.quit)
        reader.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    run_overlay(demo="--demo" in sys.argv)
