#!/usr/bin/env python3
"""Bakes every Wire Room sprite into playdate/source/images and playdate/source/launcher.

Outputs are committed, so ./playdate/build.sh never needs this script or its
dependencies. Rerun it only after changing the art:
    pip install -r playdate/art/requirements.txt && python playdate/art/build_art.py
Coordinates here are screen coordinates; the Lua scenes draw the sprites back at
the same places, so the constants in both must agree.
"""
import glob
import math
import os

import numpy as np
from PIL import Image

from ink import FONTS, H, HERE, MAP, W, Frame, xx, yy

SRC = os.path.normpath(HERE + "/../source")
IMG, LAUNCH = SRC + "/images", SRC + "/launcher"
TOPICS = ["World", "Politics", "Tech", "Business", "Science", "Local"]
CHROME = [255, 60, 200, 20, 255, 90, 30, 180, 255]
total = 0


# ---------------------------------------------------------------- output
def _save(im, path):
    global total
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if im.getextrema()[3][0] == 255:
        im = im.convert("L").convert("1")
    else:
        im = im.convert("LA")
    im.save(path, optimize=True)
    total += ((im.width + 31) // 32 * 4) * im.height * (1 if im.mode == "1" else 2)


def image(name, f, box=(0, 0, W, H), root=IMG):
    _save(f.crop(*box), f"{root}/{name}.png")


def table(name, crops, cols=12):
    w, h = crops[0].size
    cols = min(cols, len(crops))
    o = Image.new("RGBA", (w * cols, h * -(-len(crops) // cols)))
    for i, c in enumerate(crops):
        o.paste(c, (i % cols * w, i // cols * h))
    _save(o, f"{IMG}/{name}-table-{w}-{h}.png")


# ---------------------------------------------------------------- topic icons
def icon(c, n, tone):
    """48x48 icon centred on 0,0: tone=True paints fills, False paints outlines."""
    k = dict(sw=2.4, cap=True)
    if n == "World":
        if tone:
            c.circ(0, -2, 19, ("rad", -6, -9, 26, [255, 235, 150, 90]))
            return
        c.circ(0, -2, 19, 0, sw=2.6)
        for p in ([(-13, -11), (-6, -17), (2, -16), (4, -11), (-1, -8), (-3, -3), (-8, -4), (-12, -7)],
                  [(-7, 0), (0, 1), (2, 5), (-2, 13), (-5, 11), (-8, 4)],
                  [(7, -12), (14, -10), (17, -3), (15, 4), (10, 7), (7, 2), (5, -5)]):
            c.poly(p, 0)
        c.arc(0, -2, 23, -60, 70, 0, sw=2)
        c.line(0, 20, 0, 23, 0, 2.4)
        c.line(-9, 23, 9, 23, 0, 3)
    elif n == "Politics":
        if tone:
            c.arc(0, -2, 13, 180, 360, ("lin", -13, 0, 13, 0, [255, 250, 140]), wedge=True)
            c.rect(-15, 0, 30, 5, 255)
            c.rect(-15, 5, 30, 11, 255)
            c.rect(-20, 16, 40, 5, ("lin", -20, 0, 20, 0, [255, 255, 130]))
            for x in (-9, -1, 7):
                c.rect(x + 3, 5, 3, 11, 110)
            return
        c.arc(0, -2, 13, 180, 360, 0, sw=2.4)
        c.rect(-15, -1, 30, 6, 0, sw=2.2)
        c.rect(-20, 16, 40, 6, 0, sw=2.4)
        for x in (-13, -5, 3, 11):
            c.rect(x - 1, 6, 3, 10, 0)
        c.rect(-3, -19, 6, 5, 0)
        c.line(0, -24, 0, -15, 0, 2)
        c.poly([(0, -25), (8, -22.5), (0, -20)], 0)
        for x in (-5, 0, 5):
            c.line(x * .5, -13, x * 1.4, -4, 0, 1.2)
    elif n == "Tech":
        if tone:
            c.rect(-15, -15, 30, 30, ("lin", -15, -15, 15, 15, [255, 230, 120]), r=3)
            return
        c.rect(-15, -15, 30, 30, 0, r=3, sw=2.6)
        c.rect(-8, -8, 16, 16, 0, r=1)
        c.line(-5, -4, 1, -4, 255, 2)
        for q in (-10, -3.3, 3.3, 10):
            for a in (-22, 15.5):
                c.rect(q - 1.3, a, 2.8, 6.5, 0)
                c.rect(a, q - 1.3, 6.5, 2.8, 0)
    elif n == "Business":
        for x, y, h in ((-19, 4, 15), (-7, -4, 23), (5, -13, 32)):
            if tone:
                c.rect(x, y, 9, h, ("lin", x, 0, x + 9, 0, [255, 240, 110]))
            else:
                c.rect(x, y, 9, h, 0, sw=2.2)
        if not tone:
            c.line(-22, 20, 22, 20, 0, 3)
            c.poly([(-19, -5), (-6, -14), (0, -11), (13, -22)], 0, close=False, sw=2.6)
            c.poly([(19, -25), (9, -24), (16, -15)], 0)
    elif n == "Science":
        p = [(-5, -19), (5, -19), (5, -6), (18, 17), (15, 21), (-15, 21), (-18, 17), (-5, -6)]
        if tone:
            c.poly(p, ("lin", -14, 0, 16, 0, [255, 255, 190]))
            c.poly([(-10.5, 4), (10.5, 4), (18, 17), (15, 21), (-15, 21), (-18, 17)],
                   ("lin", -14, 0, 16, 0, [120, 70, 20]))
            return
        c.poly(p, 0, **k)
        c.rect(-8, -23, 16, 5, 0, r=2)
        for x, y, r in ((-6, 12, 2.6), (3, 9, 2), (7, 15, 2.8), (1, -2, 1.6)):
            c.circ(x, y, r, 255 if y > 4 else 0)
    elif n == "Local":
        b = [(-21, 0, 10, 20, 1), (-10, -9, 11, 29, 0), (3, -3, 8, 23, 1), (12, 5, 9, 15, 0)]
        for x, y, w, h, d in b:
            if tone:
                c.rect(x, y, w, h, 70 if d else 235)
            else:
                c.rect(x, y, w, h, 0, sw=2)
        if not tone:
            c.line(-4.5, -23, -4.5, -9, 0, 2)
            c.poly([(-8, -9), (-4.5, -16), (-1, -9)], 0)
            for x, y, v in ((-18, 4, 255), (-18, 10, 255), (-14.5, 7, 255), (-7, -5, 0), (-7, 1, 0), (-3, -2, 0),
                            (-3, 7, 0), (-7, 10, 0), (6, 2, 255), (6, 9, 255), (15, 9, 0), (15, 14, 0)):
                c.rect(x - 1, y - 1, 2.6, 3.2, v)
            c.line(-23, 20.5, 23, 20.5, 0, 3)


def put_icon(f, n, x, y, s=1.0, sy=None, rot=0):
    def pas(tone):
        def d(c):
            c.at(x, y, rot, s, sy)
            icon(c, n, tone)
        return d
    f.tone(pas(True))
    f.ink(pas(False))


# ---------------------------------------------------------------- shared parts
def rays(f, cx, cy, step, fill=(150, 70, 15), start=0.0, width=None, reach=330):
    width = width or step / 2

    def d(c):
        a = start
        while a < start + 360:
            p, q = math.radians(a), math.radians(a + width)
            c.poly([(cx, cy), (cx + 470 * math.cos(p), cy + 470 * math.sin(p)),
                    (cx + 470 * math.cos(q), cy + 470 * math.sin(q))], ("rad", cx, cy, reach, list(fill)))
            a += step
    f.tone(d)


def bulbs(f, pts, phase, r=2.7, halo=7, every=3, allon=False):
    for i, (x, y) in enumerate(pts):
        on = allon or (i - phase) % every == 0
        if on and halo:
            f.glow(lambda c: c.circ(x, y, halo, ("rad", x, y, halo, [(255, 170), (255, 0)])))

        def d(c):
            c.circ(x, y, r + 1, 0)
            c.circ(x, y, r, 255 if on else 0)
            if not on:
                c.circ(x, y, r, 255, sw=.9)
        f.ink(d)


def around(x, y, w, h, n):
    """n points evenly spaced clockwise round a rectangle."""
    out, per = [], 2 * (w + h)
    for i in range(n):
        d = per * i / n
        out.append((x + d, y) if d < w else (x + w, y + d - w) if d < w + h
                   else (x + 2 * w + h - d, y + h) if d < 2 * w + h else (x, y + per - d))
    return out


def plaque(f, x, y, w, h, lit=False):
    """Black lacquer plate with a thin inset rule."""
    f.ink(lambda c: (c.rect(x, y, w, h, 255, r=2), c.rect(x + 2, y + 2, w - 4, h - 4, 255 if lit else 0, r=1),
                     c.rect(x + 4.5, y + 4.5, w - 9, h - 9, 0 if lit else 255, sw=1)))


def key_tag(f, key, label, x, y):
    """Round button cap plus a label, on a small black plate."""
    w = FONTS["bold"].width(label) + 27
    f.ink(lambda c: (c.rect(x - 1, y - 1, w + 2, 20, 255, r=4), c.rect(x, y, w, 18, 0, r=3),
                     c.circ(x + 10, y + 9, 7.4, 255)))
    f.bt(key, x + 10.5, y + 4, "bold", 0, 1)
    f.bt(label, x + 20, y + 4, "bold", 1)


# ---------------------------------------------------------------- dice
def _rot(a, b, c):
    ca, sa, cb, sb, cc, sc = (math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c))
    return (np.array([[1, 0, 0], [0, ca, -sa], [0, sa, ca]]) @ np.array([[cb, 0, sb], [0, 1, 0], [-sb, 0, cb]])
            @ np.array([[cc, -sc, 0], [sc, cc, 0], [0, 0, 1]]))


PIPS = {1: [(0, 0)], 2: [(-.5, -.5), (.5, .5)], 3: [(-.52, -.52), (0, 0), (.52, .52)],
        4: [(-.48, -.48), (.48, -.48), (-.48, .48), (.48, .48)],
        5: [(-.52, -.52), (.52, -.52), (0, 0), (-.52, .52), (.52, .52)],
        6: [(-.46, -.55), (-.46, 0), (-.46, .55), (.46, -.55), (.46, 0), (.46, .55)]}
FRONT = {1: 2, 2: 3, 3: 1, 4: 5, 5: 6, 6: 4}
RIGHT = {1: 3, 2: 1, 3: 2, 4: 6, 5: 4, 6: 5}
CAMERA = _rot(-.92, 0, 0).T
LIGHT = np.array([-.45, .75, .5]) / np.linalg.norm([-.45, .75, .5])


def die(f, x, y, s, top, tumble=(0, 0), yaw=0.0):
    fr, rt = FRONT[top], RIGHT[top]
    faces = [((0, 1, 0), (1, 0, 0), (0, 0, 1), top), ((0, -1, 0), (1, 0, 0), (0, 0, -1), 7 - top),
             ((0, 0, 1), (1, 0, 0), (0, -1, 0), fr), ((0, 0, -1), (-1, 0, 0), (0, -1, 0), 7 - fr),
             ((1, 0, 0), (0, 0, -1), (0, -1, 0), rt), ((-1, 0, 0), (0, 0, 1), (0, -1, 0), 7 - rt)]
    m = CAMERA @ _rot(0, yaw, 0) @ _rot(tumble[0], 0, tumble[1])
    vis = []
    for n, u, v, val in faces:
        n, u, v = (m @ np.array(q, float) for q in (n, u, v))
        if n[2] > .04:
            vis.append((n, u, v, val))

    def at(p):
        return x + p[0] * s, y - p[1] * s

    def quad(n, u, v, k, e):
        return [at(n * k + (u * a + v * b) * e) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]

    for col, extra in ((255, 8.5), (0, 5)):  # white halo, then black outline
        f.ink(lambda c: [c.poly(quad(n, u, v, .9, .9), col, sw=s * .2 + extra, cap=True) for n, u, v, _ in vis]
              + [c.poly(quad(n, u, v, .9, .9), col) for n, u, v, _ in vis])
    for n, u, v, _ in vis:
        lum = min(255, 62 + 215 * max(0, float(n @ LIGHT)))
        f.tone(lambda c: (c.poly(quad(n, u, v, 1, .84), lum), c.poly(quad(n, u, v, 1, .84), lum, sw=s * .2, cap=True)))
    for n, u, v, val in vis:
        r = .2 if val != 1 else .3
        f.ink(lambda c: [c.poly([at(n + u * (a + r * math.cos(k * math.pi / 6)) + v * (b + r * math.sin(k * math.pi / 6)))
                                 for k in range(12)], 0) for a, b in PIPS[val]])


# ---------------------------------------------------------------- roulette
WCX, WCY, WR = 121, 124, 97
PATTERNS = dict(World=[0xEE, 0xDD, 0xBB, 0x77] * 2, Politics=[0xCC, 0xCC, 0x33, 0x33] * 2, Tech=[0xAA, 0x55] * 4,
                Business=[0xFF, 0x00, 0xFF, 0xFF] * 2, Science=[0xFF, 0xDF, 0xFF, 0xFD] * 2, Local=[0xDB] * 8)
COUNTS = dict(World=7, Business=5, Politics=6, Science=4, Tech=5, Local=3)


def rim(f, cx, cy, r):
    k = r / WR
    f.ink(lambda c: c.circ(cx, cy, r + 14.5 * k, 0))
    f.tone(lambda c: c.circ(cx, cy, r + 13 * k, ("sweep", cx, cy, CHROME)))
    f.ink(lambda c: (c.circ(cx, cy, r + 13.5 * k, 255, sw=1.3), c.circ(cx, cy, r + 2, 0), c.circ(cx, cy, r + 3.8, 255, sw=1)))


def wheel_shade(f, cx, cy, r):
    f.shade(lambda c: c.circ(cx, cy, r * .44, ("rad", cx, cy, r * .44, [(0, 255), (0, 150), (0, 0)], [0, .6, 1])))
    f.ink(lambda c: c.circ(cx, cy, r - 9 * r / WR, 0, sw=1))


def hub(f, cx, cy, r, rot):
    f.tone(lambda c: (c.circ(cx, cy, r * .27, 0), c.circ(cx, cy, r * .25, ("sweep", cx, cy, CHROME)),
                      c.circ(cx, cy, r * .17, 0), c.circ(cx, cy, r * .155, ("rad", cx - 4, cy - 5, r * .24, [255, 190, 40]))))

    def d(c):
        c.circ(cx, cy, r * .265, 0, sw=2)
        for i in range(4):
            a = math.radians(i * 90 + rot)
            x, y = cx + r * .25 * math.cos(a), cy + r * .25 * math.sin(a)
            c.line(cx, cy, x, y, 0, 5)
            c.line(cx, cy, x, y, 255, 2)
            c.circ(x, y, 4.6 * r / WR, 0)
            c.circ(x, y, 3.2 * r / WR, 255)
        c.circ(cx, cy, r * .1, 0)
        c.circ(cx, cy, r * .075, 255)
        c.circ(cx + 1, cy + 1, r * .035, 0)
    f.ink(d)


def peg(f, x, y, k=1.0):
    f.ink(lambda c: (c.circ(x, y, 3.9 * k, 0), c.circ(x, y, 2.6 * k, 255)))


def chip(f, n, x, y, rot, k=1.0):
    f.ink(lambda c: (c.circ(x, y, 17 * k, 255), c.circ(x, y, 15.8 * k, 0), c.circ(x, y, 14.2 * k, 255)))
    put_icon(f, n, x, y, .5 * k, rot=rot)


def flapper(f, cx, y, lean, length=24, k=1.0):
    t = cx + lean
    f.ink(lambda c: (c.poly([(cx - 11 * k, y - 2), (cx + 11 * k, y - 2), (t + 1.5, y + length + 2), (t - 1.5, y + length + 2)], 255, sw=3),
                     c.poly([(cx - 10 * k, y - 1), (cx + 10 * k, y - 1), (t, y + length)], 0),
                     c.poly([(cx - 5 * k, y + 3), (cx, y + 3), (t - 1, y + length - 7)], 255),
                     c.circ(cx, y + 1, 6 * k, 0), c.circ(cx, y + 1, 4 * k, 255), c.circ(cx, y + 1, 1.6 * k, 0)))


def full_wheel(f, cx, cy, r, angle, chips=True):
    """Complete wheel with sample wedges, for the lobby and launcher."""
    k = r / WR
    rim(f, cx, cy, r)
    a, spokes = angle - 90, []
    for n, cnt in COUNTS.items():
        f.pat(lambda c: c.arc(cx, cy, r, a, a + cnt * 12, 255, wedge=True), PATTERNS[n])
        spokes.append((n, a, cnt * 12))
        a += cnt * 12
    wheel_shade(f, cx, cy, r)
    for v, sw in ((0, 4.5), (255, 1.6)):
        f.ink(lambda c: [c.line(cx, cy, cx + r * math.cos(math.radians(q)), cy + r * math.sin(math.radians(q)), v, sw)
                         for _, q, _ in spokes])
    for p in range(24):
        q = math.radians(p * 15 + angle - 90)
        peg(f, cx + (r - 4.5 * k) * math.cos(q), cy + (r - 4.5 * k) * math.sin(q), k)
    if chips:
        for n, q, span in spokes:
            m = math.radians(q + span / 2)
            chip(f, n, cx + r * .66 * math.cos(m), cy + r * .66 * math.sin(m), q + span / 2 + 90, k)
    hub(f, cx, cy, r, angle + 20)


def build_roulette():
    f = Frame(0)
    rays(f, WCX, WCY, 9, (130, 80, 20), width=4.5)
    rim(f, WCX, WCY, WR)
    f.ink(lambda c: (c.poly([(WCX - 34, 0), (WCX + 34, 0), (WCX + 22, 13), (WCX - 22, 13)], 0),
                     c.poly([(WCX - 34, 0), (WCX + 34, 0), (WCX + 22, 13), (WCX - 22, 13)], 255, sw=1.4)))
    f.ink(lambda c: (c.rect(248, 6, 146, 228, 0, r=2), c.rect(250, 8, 142, 224, 255, sw=1.2, r=1),
                     c.rect(253, 11, 136, 218, 255, sw=1), c.text("NEWS", 321, 25, 13, 255, 1, sp=5),
                     c.text("ROULETTE", 321, 45, 21, 255, 1, sp=1)))
    key_tag(f, "B", "LOBBY", 4, 219)
    image("roulette/table", f)
    f = Frame()
    wheel_shade(f, WCX, WCY, WR)
    image("roulette/shade", f, (WCX - 92, WCY - 92, 184, 184))
    f = Frame()
    peg(f, 105, 105)
    image("roulette/peg", f, (100, 100, 10, 10))
    f = Frame()
    f.ink(lambda c: (c.circ(107, 107, 6.9, 0), c.circ(107, 107, 5.4, 255), c.arc(107, 107, 3.6, 10, 90, 0, sw=1)))
    image("roulette/ball", f, (100, 100, 14, 14))
    out = []
    for n in TOPICS:
        for i in range(90):
            f = Frame()
            chip(f, n, 120, 120, i * 4)
            out.append(f.crop(102, 102, 36, 36))
    table("roulette/chips", out, 30)
    out = []
    for i in range(30):
        f = Frame()
        hub(f, 120, 120, WR, i * 3)
        out.append(f.crop(90, 90, 60, 60))
    table("roulette/hub", out)
    out = []
    for i in range(-10, 11, 2):
        f = Frame()
        flapper(f, 120, 109, i)
        out.append(f.crop(100, 100, 40, 40))
    table("roulette/flapper", out)
    out = []
    for a in (70, 110, 150):  # the room dims, leaving a spotlight on the winning wedge
        f = Frame()
        d2 = np.hypot(xx - WCX, yy - 46)
        k = (d2 > 52) & (xx < 246) & (a > MAP["b4"])
        f.a |= k
        f.ink(lambda c: c.circ(WCX, 46, 52, 255, sw=1.6))
        out.append(f.crop(0, 0, 248, 240))
    table("roulette/spot", out)


# ---------------------------------------------------------------- slots
DRUMS = [(61 + r * 82, 72) for r in range(3)]
DW, DH = 72, 92
DRUM_SHADE = ([30, 120, 225, 255, 255, 255, 225, 120, 30], [0, .08, .24, .38, .5, .62, .76, .92, 1])
STEP, PHASES = math.radians(52), 12


def drum(c, x, y):
    c.rect(x, y, DW, DH, ("lin", 0, y, 0, y + DH, *DRUM_SHADE))


def cabinet(phase, lit=False, turn=0.0):
    f = Frame(0)
    rays(f, 190, 236, 7.5, (120, 70, 20), start=turn)
    steps = ((26, 64, 308), (38, 46, 284), (56, 28, 248), (78, 10, 204))

    def body(c):
        for x, y, w in steps:
            c.rect(x - 2, y - 2, w + 4, 240, 0)
            c.rect(x, y, w, 240, ("lin", x, 0, x + w, 0, [150, 255, 200, 90, 70, 70, 90, 200, 255, 120],
                                  [0, .02, .05, .09, .2, .8, .91, .95, .98, 1]))
        c.rect(26, 206, 308, 40, ("lin", 0, 206, 0, 240, [255, 90, 30, 170, 60]))
    f.tone(body)

    def trim(c):
        for x in (30, 34, 38, 42, 46):
            for q in (x, 360 - x):
                c.line(q, 70, q, 203, 0, 1.6)
        for x, y, w in steps:
            c.rect(x, y, w, 240, 255, sw=1)
        c.rect(24, 206, 312, 2, 0)
        c.rect(24, 203, 312, 1.2, 255)
        c.rect(50, 62, 260, 112, 0, r=4)
        c.rect(52.5, 64.5, 255, 107, 255, r=3, sw=1.3)
        c.rect(72, 180, 216, 20, 0, r=2)
        c.rect(74, 182, 212, 16, 255, sw=1, r=1)
        for x, _ in DRUMS:
            c.rect(x - 3, 69, 78, 98, 255, r=3)
            c.rect(x - 1.5, 70.5, 75, 95, 0, r=2)
        for x, d in ((55, 1), (305, -1)):
            c.poly([(x - 5 * d, 111), (x - 5 * d, 125), (x + 5 * d, 118)], 255)
    f.ink(trim)
    for x, y in DRUMS:
        f.tone(lambda c: drum(c, x, y))
    bulbs(f, [(91 + i * 12.7, 10) for i in range(15)], phase, 2.6, allon=lit)
    for s in (-1, 1):
        bulbs(f, [(180 + s * 142, 78 + i * 14) for i in range(9)], phase, 2.6, 6, allon=lit)
    f.ink(lambda c: (c.ell(180, 223, 64, 9, 0), c.ell(180, 223, 64, 9, 255, sw=1.2)))
    key_tag(f, "B", "LOBBY", 4, 219)
    return f


def lever(p):
    """p 0 upright .. 1 fully pulled."""
    f = Frame()
    px, py, a = 350, 140, math.radians(-90 + p * 128)
    hx, hy = px + math.cos(a) * 27.6 + 4, py + math.sin(a) * 92
    f.tone(lambda c: (c.rect(px - 17, py - 14, 15, 28, ("lin", 0, py - 14, 0, py + 14, [255, 160, 60, 200]), r=2),
                      c.circ(px, py, 11, ("rad", px - 3, py - 4, 13, [255, 200, 70]))))
    f.ink(lambda c: (c.circ(px, py, 11, 0, sw=1.5), c.rect(px - 17, py - 14, 15, 28, 0, r=2, sw=1.5),
                     c.circ(px, py, 12.3, 255, sw=1), c.line(px, py, hx, hy, 255, 9, cap=True),
                     c.line(px, py, hx, hy, 0, 7, cap=True), c.line(px - .8, py, hx - .8, hy, 255, 2.6, cap=True),
                     c.circ(hx, hy, 13, 255)))
    f.tone(lambda c: c.circ(hx, hy, 11, ("rad", hx - 4, hy - 5, 18.7, [255, 255, 90, 0, 30], [0, .14, .32, .7, 1])))
    f.ink(lambda c: c.circ(hx, hy, 11.3, 0, sw=1.3))
    return f.crop(328, 32, 72, 196)


def build_slots():
    table("slots/cabinet", [cabinet(p).crop(0, 0, W, H) for p in range(3)]
          + [cabinet(0, i % 2 == 0, i * 1.875).crop(0, 0, W, H) for i in range(4)], 4)
    out = []
    for t, size, sp in (("SLOTS", 33, 8), ("MATCH!", 33, 2), ("JACKPOT", 33, 1), ("PICK ONE", 28, 1)):
        f = Frame(0)
        f.ink(lambda c: (c.rect(84, 15, 192, 37, 0), c.rect(86.5, 17.5, 187, 32, 255, r=1, sw=1),
                         c.text(t, 180, 45 if size > 30 else 43, size, 255, 1, sp=sp)))
        out.append(f.crop(84, 15, 192, 37))
    table("slots/sign", out)
    cx, cy, rad = 200, 120, DH * .6
    out = []
    for n in TOPICS:
        for i in range(-19, 20):
            f, th = Frame(), i / PHASES * STEP
            s = max(.05, math.cos(th))
            put_icon(f, n, cx, cy + rad * math.sin(th), 1.12 * (.94 + .06 * s), 1.12 * s)
            out.append(f.crop(cx - DW // 2, cy - DH // 2, DW, DH))
    table("slots/symbols", out, 39)
    out = []
    for b in range(6):  # streaks: several exposures of the strip averaged, then dithered
        acc = np.zeros((H, W))
        for e in range(8):
            f, pos = Frame(0), b * 1.37 + e / 8 * .62
            f.b[:], lum = True, None

            def strip(c):
                c.clip(cx - DW // 2, cy - DH // 2, DW, DH)
                drum(c, cx - DW // 2, cy - DH // 2)
                for j in range(int(pos) - 2, int(pos) + 4):
                    th = (pos - j) * STEP
                    if abs(th) < 1.45:
                        for tone in (True, False):
                            c.save()
                            c.at(cx, cy + rad * math.sin(th), 0, 1.12, 1.12 * max(.05, math.cos(th)))
                            icon(c, TOPICS[(j * 5) % 6], tone)
                            c.rest()
            acc += f._raster(strip)[0] / 8.0
        f.b = acc > MAP["b4"]
        out.append(f.crop(cx - DW // 2, cy - DH // 2, DW, DH))
    table("slots/blur", out)
    table("slots/lever", [lever(i / 15) for i in range(16)], 8)
    out = []
    for i in range(8):
        f, w = Frame(), abs(math.cos(i * math.pi / 8)) * 7 + 1.2
        f.ink(lambda c: (c.ell(110, 110, w + 1.3, 8.3, 0), c.ell(110, 110, w, 7, 255),
                         c.ell(110, 110, w - 2.2, 4.6, 0, sw=1) if w > 4 else None))
        out.append(f.crop(100, 100, 20, 20))
    table("common/coin", out)


# ---------------------------------------------------------------- craps
BOXES = [("4", "Local"), ("5", "Science"), ("6/11", "Tech"), ("7/3", "World"), ("8/10", "Politics"), ("9", "Business")]
THROW = 30


def box(i):
    def a(k):
        return 10 + k * 63.4

    def b(k):
        return -4 + k * 68
    return [(a(i) + 2, 26), (a(i + 1) - 2, 26), (b(i + 1) - 2, 92), (b(i) + 2, 92)]


def build_craps():
    f = Frame(0)
    f.tone(lambda c: c.rect(0, 0, W, H, ("rad", 195, 160, 250, [60, 30, 10, 0])))
    f.ink(lambda c: c.poly([(0, 20), (400, 20), (408, 96), (-8, 96)], 0))
    for i, (rolls, n) in enumerate(BOXES):
        q = box(i)
        cx = sum(p[0] for p in q) / 4
        f.ink(lambda c: (c.poly(q, 255, sw=1.3), c.circ(cx, 60, 14.5, 255)))
        put_icon(f, n, cx, 60.5, .45)
        f.bt(rolls, cx, 31, "bold", 1, 1)
        print(f"  craps box {i + 1} {n}: centre x {cx:.1f}")
    f.ink(lambda c: (c.poly([(-20, 112), (8, 106), (392, 106), (420, 112)], 255, close=False, sw=1.4),
                     c.arc(200, 104, 230, 0, 180, 255, sw=1.6, ry=102), c.arc(200, 104, 218, 0, 180, 255, sw=1, ry=94),
                     c.rect(98, 113, 192, 19, 0),
                     c.text("2 & 12  WILD JACKPOT", 194, 128, 15, 255, 1, sp=1.2)))
    f.tone(lambda c: c.rect(0, 217, 400, 23, ("lin", 0, 217, 0, 240, [230, 150, 90, 60, 30])))
    f.ink(lambda c: (c.rect(0, 216, 400, 2, 0), c.rect(0, 214.5, 400, 1.4, 255)))
    for k in range(9):
        x = 304 + k * 10
        f.ink(lambda c: (c.rect(x, 221, 9, 16, 0, r=1), c.rect(x + 1, 222, 7, 14, 255, r=1),
                         c.rect(x + 1, 226, 7, 2, 0), c.rect(x + 1, 231, 7, 2, 0)))
    key_tag(f, "B", "LOBBY", 4, 219)
    image("craps/table", f)
    out = []
    for p in range(4):
        g = Frame(0)
        g.tone(lambda c: c.rect(0, 0, 400, 20, ("lin", 0, 0, 0, 20, [200, 90, 30, 10])))
        g.ink(lambda c: (c.rect(0, 18, 400, 2, 255), c.rect(112, 0, 176, 20, 0),
                         c.text("HEADLINE CRAPS", 200, 15, 15, 255, 1, sp=1.5)))
        bulbs(g, [(8 + i * 13.2, 9) for i in range(8)] + [(300 + i * 13.2, 9) for i in range(8)], p, 2.8, allon=p == 3)
        out.append(g.crop(0, 0, 400, 20))
    table("craps/rail", out, 1)
    for d in (1, 2):
        for v in range(1, 7):
            out = []
            for i in range(THROW):
                u = (1 - i / (THROW - 1)) ** 2.1
                g = Frame()
                die(g, 120, 120, 22, v, (-u * 13.0, u * (9.4 if d == 1 else -9.4)), (.42, -.3)[d - 1])
                out.append(g.crop(77, 77, 86, 86))
            table(f"craps/die{d}-{v}", out, 10)
    out = []
    for i in range(5):  # shadow shrinks as the die rises
        k = 1 - i * .13
        g = Frame()
        g.shade(lambda c: c.ell(150, 120, 31 * k + 4, 13 * k + 2, ("rad", 150, 120, 36 * k, [(0, 255), (0, 230), (0, 0)], [0, .55, 1])))
        out.append(g.crop(110, 102, 80, 36))
    table("craps/shadow", out)
    g = Frame()
    g.ink(lambda c: (c.ell(115, 117, 14, 12, 0), c.ell(115, 113, 14, 11.5, 0), c.ell(115, 113, 12.5, 10, 255)))
    g.bt("ON", 115, 108, "small", 0, 1)
    image("craps/puck", g, (100, 100, 30, 30))
    g = Frame()
    plaque(g, 100, 100, 132, 60)
    image("craps/plate", g, (100, 100, 132, 60))
    out = []
    for v in range(2, 13):
        g = Frame()
        g.ink(lambda c: c.text(str(v), 124, 138, 42 if v < 10 else 32, 255, 1, sp=-1))
        out.append(g.crop(100, 100, 48, 46))
    table("craps/numbers", out)


# ---------------------------------------------------------------- lobby
BAYS = [70, 200, 330]


def bay_shell(f, x, on):
    p = [(x - 59, 178), (x - 59, 66), (x - 46, 66), (x - 46, 58), (x - 28, 58), (x - 28, 51), (x + 28, 51),
         (x + 28, 58), (x + 46, 58), (x + 46, 66), (x + 59, 66), (x + 59, 178)]
    f.ink(lambda c: (c.poly(p, 0), c.poly(p, 255, sw=3 if on else 1.2)))
    if on:
        f.tone(lambda c: c.poly([(x - 12, 54), (x + 12, 54), (x + 54, 156), (x - 54, 156)], ("lin", 0, 54, 0, 156, [255, 120, 50])))


def mini_slots(f, x, y, t, on):
    f.ink(lambda c: c.rect(x - 38, y - 36, 76, 80, 0, r=2))
    f.tone(lambda c: c.rect(x - 36, y - 34, 72, 78, ("lin", x - 36, 0, x + 36, 0, [255, 110, 60, 60, 110, 255]), r=1))
    f.ink(lambda c: (c.rect(x - 32, y - 20, 64, 34, 0, r=2), [c.rect(x - 30 + k * 20.5, y - 18, 19, 30, 255, r=1) for k in range(3)]))
    stops = (.35, .55, .75)
    for k in range(3):
        cx = x - 20.5 + k * 20.5
        if on and t < stops[k]:  # spinning
            f.pat(lambda c: c.rect(cx - 7, y - 17, 15, 28, 255), [0x6B, 0xDB, 0x6D, 0xB6, 0xDB, 0x6B, 0xB6, 0x6D])
        else:
            dy = 3 * math.exp(-(t - stops[k]) * 20) if on else 0
            put_icon(f, "World" if on or k < 2 else "Tech", cx, y - 3 + dy, .36)
    f.ink(lambda c: (c.rect(x - 24, y + 20, 48, 8, 0, r=2), c.rect(x - 22, y + 22, 44, 1.4, 255), c.rect(x - 30, y - 31, 60, 7, 0),
                     [c.circ(x - 26 + k * 7.4, y - 27.5, 1.9, 255) for k in range(8)
                      if (k + int(t * 12 if on else 0)) % 2 == 0 or (on and t > .78 and int(t * 24) % 2)]))
    a = math.radians(-72 + (110 * max(0, 1 - abs(t - .09) / .09) if on else 0))
    hx, hy = x + 38 + 31 * math.cos(a) * .6, y + 8 + 31 * math.sin(a)
    f.ink(lambda c: (c.line(x + 38, y + 8, hx, hy, 255, 5, cap=True), c.line(x + 38, y + 8, hx, hy, 0, 3, cap=True),
                     c.circ(hx, hy, 5.5, 255), c.circ(hx, hy, 4.5, 0), c.circ(hx - 1.4, hy - 1.5, 1.3, 255)))


def mini_dice(f, x, y, t, on):
    f.tone(lambda c: c.ell(x, y + 28, 44, 13, 70))
    f.ink(lambda c: c.ell(x, y + 28, 44, 13, 255, sw=1.4))
    for dx, dy, s, v, yaw, ph in ((-16, 4, 16, 6, .5, 0), (19, 11, 15, 5, -.35, .12)):
        u = (t - ph) % 1.0
        hop = math.sin(min(1, u / .55) * math.pi) if on else 0
        spin = (u / .55 if u < .55 else 0) if on else 0
        f.ink(lambda c: c.ell(x + dx, y + 27 + (dx > 0) * 3, 17 - 6 * hop, 6 - 2 * hop, 0))
        die(f, x + dx, y + dy - 26 * hop, s, v, (spin * math.pi * 2, 0), yaw)


def mini_wheel(f, x, y, t, on):
    full_wheel(f, x, y + 2, 38, t * 360 if on else 20, chips=False)
    flapper(f, x, y - 46, (3 if int(t * 36) % 2 else -1) if on else 0, 11, .55)


MINIS = [("ROULETTE", mini_wheel, 36), ("CRAPS", mini_dice, 24), ("SLOTS", mini_slots, 36)]


def lobby_floor():
    f = Frame(0)
    rays(f, 200, 40, 10, start=-3, width=5, reach=300)
    f.tone(lambda c: (c.poly([(40, 0), (360, 0), (346, 46), (54, 46)], 0),
                      c.poly([(44, 0), (356, 0), (343, 43), (57, 43)], ("lin", 50, 0, 350, 0, [230, 90, 40, 30, 40, 90, 230]))))
    f.ink(lambda c: (c.rect(70, 3, 260, 35, 0), c.rect(72, 5, 256, 31, 255, sw=1.2), c.text("NEWS CASINO", 200, 31, 30, 255, 1, sp=3)))
    for i, x in enumerate(BAYS):
        bay_shell(f, x, False)
        MINIS[i][1](f, x, 104 - (i == 2) * 2, 0, False)
        k = f.area(lambda c: c.rect(x - 55, 60, 110, 98, 255)) & (MAP["b4"] < 110)
        f.b[k] = False
        f.ink(lambda c: (c.rect(x - 48, 157, 96, 17, 0), c.rect(x - 48, 157, 96, 17, 255, sw=1)))
        f.bt(MINIS[i][0], x, 161, "bold", 1, 1)
    f.ink(lambda c: (c.rect(0, 188, 400, 52, 0), c.rect(0, 188, 400, 1.5, 255)))
    return f


def sign_bulbs(f, p):
    bulbs(f, [(64 + i * 13.6, 43) for i in range(21)], p)


def build_lobby():
    floor = lobby_floor()
    image("lobby/floor", floor)
    out = []
    for p in range(3):
        f = Frame()
        sign_bulbs(f, p)
        out.append(f.crop(56, 35, 288, 16))
    table("lobby/signbulbs", out, 1)
    for i, x in enumerate(BAYS):
        name, mini, n = MINIS[i]
        out = []
        for j in range(n):
            f = Frame(0)
            f.b[:] = floor.b
            bay_shell(f, x, True)
            mini(f, x, 104 - (i == 2) * 2, j / n, True)
            f.ink(lambda c: c.rect(x - 48, 157, 96, 17, 255))
            f.bt(name, x, 161, "bold", 0, 1)
            bulbs(f, around(x - 62, 50, 124, 131, 33), j // 2, 2.4, 6)
            out.append(f.crop(x - 66, 45, 132, 142))
        table(f"lobby/bay{i + 1}", out, 12)
    for on in (True, False):
        f = Frame()
        f.ink(lambda c: (c.rect(8, 193, 188, 28, 255 if on else 0), c.rect(8.5, 193.5, 187, 27, 255, sw=1.4),
                         [(c.rect(17 + j * 3, 197.5 + j * .6, 13, 18, 255, r=1.5),
                           c.rect(17 + j * 3, 197.5 + j * .6, 13, 18, 0, sw=1.2, r=1.5)) for j in range(4)]))
        image("lobby/tab-" + ("on" if on else "off"), f, (8, 193, 188, 28))
    for name, title in (("closed", "TABLE'S CLOSED"), ("nowire", "NO WIRE YET")):
        f = Frame()
        f.ink(lambda c: [(c.line(x, 40, x, 66, 0, 5), c.line(x, 40, x, 66, 255, 2), c.circ(x, 64, 4, 255), c.circ(x, 64, 2, 0))
                         for x in (96, 304)])
        f.ink(lambda c: (c.rect(38, 64, 324, 116, 0), c.rect(40, 66, 320, 112, 255), c.rect(43, 69, 314, 106, 0),
                         c.rect(46.5, 72.5, 307, 99, 255, sw=1.2), c.text(title, 200, 103, 30, 255, 1, sp=1),
                         c.rect(70, 111, 260, 1.5, 255),
                         c.poly([(200, 107), (205, 111.7), (200, 116), (195, 111.7)], 255)))
        for x, y in ((53, 79), (347, 79), (53, 165), (347, 165)):
            f.ink(lambda c: (c.circ(x, y, 3, 255), c.line(x - 1.5, y + 1.5, x + 1.5, y - 1.5, 0, 1)))
        image("lobby/" + name, f, (36, 38, 328, 144))


# ---------------------------------------------------------------- reader
def build_reader():
    f = Frame()
    f.ink(lambda c: (c.rect(0, 0, 400, 27, 0), c.rect(3, 3, 394, 21, 255, sw=1),
                     c.poly([(118, 27), (282, 27), (270, 33), (130, 33)], 0), c.text("THE WIRE", 200, 22, 20, 255, 1, sp=5)))
    image("reader/head", f, (0, 0, 400, 33))
    f = Frame(0)
    for key, label, x, al in ((">", "QR", 12, 0), ("B", "KEEP", 238, 1), ("A", "DONE", 388, 2)):
        w = FONTS["bold"].width(label) + 20
        x0 = x - w * al / 2
        f.ink(lambda c: c.circ(x0 + 7, 228, 7.5, 255))
        f.bt(key, x0 + 7.5, 224, "bold", 0, 1)
        f.bt(label, x0 + 19, 224, "bold", 1)
    image("reader/keys", f, (0, 216, 400, 24))
    out, rng = [], np.random.default_rng(7)
    for k in (1.5, 1.2, 1.0):
        f = Frame()

        def face(c):
            c.at(200, 120, -13, k)
            c.rect(-62, -25, 124, 50, 0, r=5, sw=4)
            c.rect(-56, -19, 112, 38, 0, r=3, sw=1.4)
            c.text("DONE", 0, 13, 34, 0, 1, sp=3)

        def pad(c):
            c.at(200, 120, -13, k)
            c.rect(-66, -29, 132, 58, 255, r=7)
        if k == 1.0:  # inked impression: clear the text under it, drop a few specks
            f.ink(pad)
            ink = f.area(lambda c: (c.at(200, 120, -13), c.rect(-62, -25, 124, 50, 255, r=5, sw=4),
                                    c.rect(-56, -19, 112, 38, 255, r=3, sw=1.4), c.text("DONE", 0, 13, 34, 255, 1, sp=3)))
            f.b[ink & (rng.random((H, W)) > .08)] = False
        else:
            f.ink(face)
        out.append(f.crop(92, 62, 216, 116))
    table("reader/stamp", out, 1)
    f = Frame(0)
    f.ink(lambda c: (c.rect(244, 0, 156, 240, 0), c.rect(249, 5, 146, 230, 255, sw=1.2), c.rect(252, 8, 140, 224, 255, sw=1),
                     c.text("SCAN", 322, 42, 30, 255, 1, sp=2), c.rect(268, 51, 108, 1.5, 255),
                     c.poly([(322, 47), (327, 51.7), (322, 56), (317, 51.7)], 255)))
    image("reader/scan", f, (244, 0, 156, 240))


# ---------------------------------------------------------------- shared plates, doors
def doors(gap=0):
    """Elevator doors that close at launch and open onto the lobby."""
    f = Frame(0)
    for s in (-1, 1):
        x0 = 0 if s < 0 else 200
        f.tone(lambda c: c.rect(x0, 0, 200, 240, ("lin", x0, 0, x0 + 200, 0, [70, 30, 10, 30, 70] if s < 0 else [70, 30, 10, 30, 70])))
        f.ink(lambda c: (c.rect(x0 + 6, 6, 188, 228, 255, sw=1.4), c.rect(x0 + 10, 10, 180, 220, 255, sw=1)))

    def fan(c):
        for cy, d in ((231, 1), (9, -1)):
            for i in range(19):
                a = math.radians(180 + i * 10)
                c.line(200 + 40 * math.cos(a), cy + d * 40 * math.sin(a), 200 + 188 * math.cos(a), cy + d * 66 * math.sin(a) - d * 22, 255, 1.4)
    f.ink(fan)
    f.ink(lambda c: (c.rect(44, 78, 312, 84, 0), c.rect(46, 80, 308, 80, 255), c.rect(49, 83, 302, 74, 0),
                     c.rect(53.5, 87.5, 293, 65, 255, sw=1.2), c.text("NEWS CASINO", 200, 126, 37, 255, 1, sp=3),
                     c.rect(110, 136, 180, 1.5, 255)))
    f.bt("ALL THE NEWS THAT PAYS", 200, 141, "small", 1, 1)
    f.ink(lambda c: (c.rect(199, 0, 2, 240, 0), c.rect(197.6, 0, 1.2, 240, 255), c.rect(201.2, 0, 1.2, 240, 255)))
    return f


def build_common():
    out = []
    for t in [n.upper() for n in TOPICS] + ["WILD!"]:
        f = Frame()
        plaque(f, 100, 100, 156, 44)
        size = 30 if len(t) < 7 else 25
        f.ink(lambda c: c.text(t, 178, 133 if size == 30 else 131, size, 255, 1, sp=2 if size == 30 else 1))
        out.append(f.crop(100, 100, 156, 44))
    table("common/plates", out, 1)
    d = doors()
    image("common/door-left", d, (0, 0, 200, 240))
    image("common/door-right", d, (200, 0, 200, 240))


# ---------------------------------------------------------------- launcher
def card(angle, phase, pressed=False):
    """350x155 card art placed where the launcher shows it: x 25, y 43."""
    f = Frame(0)
    rays(f, 290, 200, 8, (190, 100, 25), start=178, width=4, reach=340)
    full_wheel(f, 292, 186, 92, angle)
    for v, sw in ((0, 8), (255, 0)):
        f.ink(lambda c: (c.text("NEWS", 40, 98, 46, v, 0, sp=2, sw=sw), c.text("CASINO", 40, 146, 46, v, 0, sw=sw)))
    f.ink(lambda c: (c.rect(40, 154, 150, 3, 255), c.rect(40, 159, 150, 1, 255), c.rect(40, 166, 162, 18, 255, r=3)))
    f.bt("ALL THE NEWS THAT PAYS", 121, 170, "small", 0, 1)
    bulbs(f, around(31, 49, 338, 143, 60), phase, allon=pressed)
    return f


def app_icon(angle, lit=False):
    f = Frame(0)
    cx, cy = 116, 117
    f.tone(lambda c: c.circ(cx, cy, 14.5, ("sweep", cx, cy, CHROME)))
    f.ink(lambda c: (c.circ(cx, cy, 14.8, 255, sw=1), c.circ(cx, cy, 12, 0)))
    for i in range(8):
        f.ink(lambda c: c.arc(cx, cy, 11.4, i * 45 + angle, i * 45 + angle + 45, 255 if i % 2 else 0, wedge=True))
    f.ink(lambda c: (c.circ(cx, cy, 11.4, 255, sw=1), c.circ(cx, cy, 4.4, 0), c.circ(cx, cy, 3.1, 255), c.circ(cx, cy, 1.2, 0),
                     c.poly([(110.5, 100), (121.5, 100), (116, 110.5)], 255, sw=2), c.poly([(111.5, 100), (120.5, 100), (116, 109)], 255 if lit else 0)))
    return f


def build_launcher():
    at = (25, 43, 350, 155)
    image("card", card(0, 0), at, LAUNCH)
    n = 24
    for i in range(n):
        image(f"card-highlighted/{i + 1}", card(i * 15.0, i // 2), at, LAUNCH)
    with open(LAUNCH + "/card-highlighted/animation.txt", "w") as fh:
        fh.write("loopCount = 0\nframes = " + ", ".join(f"{i + 1}x2" for i in range(n)) + "\n")
    image("card-pressed", card(0, 0, True), at, LAUNCH)
    image("icon", app_icon(0), (100, 101, 32, 32), LAUNCH)
    for i in range(6):
        image(f"icon-highlighted/{i + 1}", app_icon(i * 15), (100, 101, 32, 32), LAUNCH)
    with open(LAUNCH + "/icon-highlighted/animation.txt", "w") as fh:
        fh.write("loopCount = 0\nframes = " + ", ".join(f"{i + 1}x3" for i in range(6)) + "\n")
    image("icon-pressed", app_icon(0, True), (100, 101, 32, 32), LAUNCH)
    d = doors()
    image("launchImage", d, root=LAUNCH)
    # Launch transition, 20fps: bulbs flash, then the doors slide shut over the card.
    frames = 22
    for i in range(frames):
        if i < 6:
            f = card(0, 0, i % 2 == 0)
            f.a &= f.area(lambda c: c.rect(25, 43, 350, 155, 255, r=7))
        else:
            f = card(0, 0, True)
            f.a &= f.area(lambda c: c.rect(25, 43, 350, 155, 255, r=7))
        u = max(0.0, (i - 4) / (frames - 5 - 4))
        w = int(round(200 * min(1, u * u)))
        if w:
            f.b[:, :w], f.a[:, :w] = d.b[:, 200 - w:200], True
            f.b[:, 400 - w:], f.a[:, 400 - w:] = d.b[:, 200:200 + w], True
        image(f"launchImages/{i + 1}", f, root=LAUNCH)
    f = Frame(0)  # wrapping paper: fans and chips
    for r in range(-1, 7):
        for q in range(-1, 11):
            x, y = q * 44 + (r % 2) * 22, r * 44 + 30

            def fan(c):
                c.circ(x, y, 42, 0)
                for rr in (42, 34, 26):
                    c.circ(x, y, rr, 255, sw=1.4)
                for a in range(0, 360, 20):
                    c.line(x + 12 * math.cos(math.radians(a)), y + 12 * math.sin(math.radians(a)),
                           x + 26 * math.cos(math.radians(a)), y + 26 * math.sin(math.radians(a)), 255, 1.4)
            f.ink(fan)
    image("wrapping-pattern", f, root=LAUNCH)


JOBS = [build_common, build_lobby, build_roulette, build_slots, build_craps, build_reader, build_launcher]


def run(job):
    job()
    return job.__name__, total


if __name__ == "__main__":
    from multiprocessing import Pool
    for old in glob.glob(IMG + "/**/*.png", recursive=True) + glob.glob(LAUNCH + "/**/*.png", recursive=True):
        os.remove(old)
    with Pool(4) as pool:
        for name, size in pool.imap_unordered(run, JOBS, chunksize=1):
            print(f"{name}: about {size // 1024} KB in memory so far in this worker")
