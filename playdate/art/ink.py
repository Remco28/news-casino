"""1-bit ink kit: draws vector shapes with Skia, then turns them into Playdate pixels.

A Frame is a 400x240 bitmap plus a coverage mask, so the same calls make opaque
screens and transparent sprites. Layers go on in order:
  tone()  grey shapes, ordered-dithered     ink()   hard black/white shapes
  glow()  dithered light                    shade() dithered shadow
  pat()   fixed 8x8 patterns                bt()    Playdate bitmap-font text
"""
import glob
import math
import os
import re

import numpy as np
import skia
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
SDK = os.environ.get("PLAYDATE_SDK_PATH", os.path.expanduser("~/Developer/PlaydateSDK-3.1.2"))
W, H = 400, 240
DECO = skia.Typeface.MakeFromFile(f"{HERE}/fonts/Limelight-Regular.ttf")


def grey(v, a=255):
    v = int(max(0, min(255, v)))
    return skia.Color(v, v, v, int(a))


def paint(fill, a=255, sw=0, cap=False):
    """fill: 0-255, ('lin',x0,y0,x1,y1,stops,pos), ('rad',cx,cy,r,stops,pos) or ('sweep',cx,cy,stops,pos)."""
    p = skia.Paint(AntiAlias=True)
    if isinstance(fill, (int, float)):
        p.setColor(grey(fill, a))
    else:
        k = fill[0]
        n = {"lin": 5, "rad": 4, "sweep": 3}[k]
        cols = [grey(*v) if isinstance(v, tuple) else grey(v) for v in fill[n]]
        pos = fill[n + 1] if len(fill) > n + 1 else None
        if k == "lin":
            p.setShader(skia.GradientShader.MakeLinear([fill[1:3], fill[3:5]], cols, pos))
        elif k == "rad":
            p.setShader(skia.GradientShader.MakeRadial(fill[1:3], fill[3], cols, pos))
        else:
            p.setShader(skia.GradientShader.MakeSweep(fill[1], fill[2], cols, pos))
    if sw:
        p.setStyle(skia.Paint.kStroke_Style)
        p.setStrokeWidth(sw)
        if cap:
            p.setStrokeJoin(skia.Paint.kRound_Join)
            p.setStrokeCap(skia.Paint.kRound_Cap)
    return p


class Pen:
    """Short drawing verbs over a Skia canvas."""

    def __init__(self, canvas):
        self.c = canvas

    def rect(self, x, y, w, h, f, r=0, **k):
        q = skia.Rect.MakeXYWH(x, y, w, h)
        self.c.drawRoundRect(q, r, r, paint(f, **k)) if r else self.c.drawRect(q, paint(f, **k))

    def circ(self, x, y, r, f, **k):
        self.c.drawCircle(x, y, r, paint(f, **k))

    def ell(self, x, y, rx, ry, f, **k):
        self.c.drawOval(skia.Rect.MakeLTRB(x - rx, y - ry, x + rx, y + ry), paint(f, **k))

    def line(self, x0, y0, x1, y1, f, sw=1, **k):
        self.c.drawLine(x0, y0, x1, y1, paint(f, sw=sw, **k))

    def poly(self, pts, f, close=True, **k):
        p = skia.Path()
        p.moveTo(*pts[0])
        for q in pts[1:]:
            p.lineTo(*q)
        if close:
            p.close()
        self.c.drawPath(p, paint(f, **k))

    def arc(self, x, y, r, a0, a1, f, sw=0, ry=None, wedge=False, **k):
        ry = ry or r
        self.c.drawArc(skia.Rect.MakeLTRB(x - r, y - ry, x + r, y + ry), a0, a1 - a0, wedge, paint(f, sw=sw, **k))

    def text(self, t, x, y, size, f, align=0, sx=1, sp=0, **k):
        """Limelight display lettering. align 0 left, 1 centre, 2 right."""
        font = skia.Font(DECO, size)
        font.setScaleX(sx)
        font.setSubpixel(True)
        ws = [font.measureText(ch) + sp for ch in t]
        x -= (sum(ws) - sp) * align / 2
        p = paint(f, **k)
        for ch, cw in zip(t, ws):
            self.c.drawString(ch, x, y, font, p)
            x += cw

    def clip(self, x, y, w, h):
        self.c.clipRect(skia.Rect.MakeXYWH(x, y, w, h))

    def at(self, x, y, rot=0, sx=1, sy=None):
        self.c.translate(x, y)
        self.c.scale(sx, sx if sy is None else sy)
        self.c.rotate(rot)

    def save(self):
        self.c.save()

    def rest(self):
        self.c.restore()


yy, xx = np.mgrid[0:H, 0:W]


def _bayer(n):
    m = np.array([[0]])
    while m.shape[0] < n:
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / m.size * 255


def _tile(m):
    return np.tile(m, (H // m.shape[0] + 1, W // m.shape[1] + 1))[:H, :W]


MAP = {"b2": _tile(_bayer(2)), "b4": _tile(_bayer(4))}


class Frame:
    _surf = skia.Surface(W, H)

    def __init__(self, bg=None):
        """bg None: transparent. 0/1: opaque black/white."""
        self.b = np.full((H, W), bool(bg))
        self.a = np.full((H, W), bg is not None)

    def _raster(self, fn):
        cv = Frame._surf.getCanvas()
        cv.clear(0)
        cv.save()
        fn(Pen(cv))
        cv.restoreToCount(1)
        px = Frame._surf.toarray(colorType=skia.kRGBA_8888_ColorType)
        return px[..., 0], px[..., 3]

    def _put(self, k, v):
        self.b[k] = v[k] if isinstance(v, np.ndarray) else v
        self.a |= k
        return self

    def tone(self, fn, m="b4"):
        lum, al = self._raster(fn)
        return self._put(al > 127, lum > MAP[m])

    def ink(self, fn):
        lum, al = self._raster(fn)
        return self._put(al > 120, lum > 127)

    def glow(self, fn):
        return self._put(self._raster(fn)[1] > MAP["b4"], True)

    def shade(self, fn):
        return self._put(self._raster(fn)[1] > MAP["b4"], False)

    def pat(self, fn, rows):
        p = _tile(np.unpackbits(np.array(rows, np.uint8)[:, None], axis=1).astype(bool))
        return self._put(self._raster(fn)[1] > 127, p)

    def area(self, fn):
        return self._raster(fn)[1] > 127

    def erase(self, k):
        self.a &= ~k
        return self

    def bt(self, t, x, y, font, v=0, align=0):
        f = FONTS[font]
        x = int(round(x - f.width(t) * align / 2))
        f.draw(self.b, t, x, y, v)
        f.draw(self.a, t, x, y, 1)
        return self

    def crop(self, x, y, w, h):
        """RGBA image of a region, which may run past the screen edge."""
        o = np.zeros((h, w, 4), np.uint8)
        sx0, sy0, sx1, sy1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
        v = self.b[sy0:sy1, sx0:sx1] * 255
        a = self.a[sy0:sy1, sx0:sx1] * 255
        o[sy0 - y:sy1 - y, sx0 - x:sx1 - x] = np.dstack([v, v, v, a]).astype(np.uint8)
        o[o[..., 3] == 0] = 0
        return Image.fromarray(o)


class BitmapFont:
    def __init__(self, path):
        sheet = glob.glob(glob.escape(path[:-4]) + "-table-*.png")[0]
        gw, gh = map(int, re.search(r"-table-(\d+)-(\d+)\.png$", sheet).groups())
        im = Image.open(sheet).convert("RGBA")
        px, cols = np.array(im), im.width // gw
        self.g, self.track, i = {}, 0, 0
        for ln in open(path, encoding="utf8"):
            ln = ln.rstrip("\n")
            if ln.startswith("tracking="):
                self.track = int(ln[9:])
                continue
            m = re.match(r"^(\S+)\s+(-?\d+)$", ln)
            if not m or "=" in ln[1:]:
                continue
            n, w = m.groups()
            if len(n) == 2 and n.isascii():  # kerning pair
                continue
            r, c = divmod(i, cols)
            i += 1
            cell = px[r * gh:(r + 1) * gh, c * gw:(c + 1) * gw]
            if cell.shape[:2] == (gh, gw):
                self.g[" " if n == "space" else n] = (cell[..., 3] > 127, int(w))
        caps = self.g["H"][0].any(1)
        self.top, self.cap = int(np.argmax(caps)), int(caps.sum())

    def width(self, t):
        return sum(self.g.get(c, self.g[" "])[1] + self.track for c in t) - self.track

    def draw(self, b, t, x, y, v):
        """y is the top of the capitals."""
        y = int(round(y)) - self.top
        for c in t:
            m, w = self.g.get(c, self.g[" "])
            ys, xs = np.nonzero(m)
            ys, xs = ys + y, xs + x
            k = (ys >= 0) & (ys < b.shape[0]) & (xs >= 0) & (xs < b.shape[1])
            b[ys[k], xs[k]] = bool(v)
            x += w + self.track


_F = HERE + "/../source/fonts/"
FONTS = {n: BitmapFont(_F + p + ".fnt") for n, p in
         dict(bold="Roobert-10-Bold", small="Nontendo-Bold").items()}
