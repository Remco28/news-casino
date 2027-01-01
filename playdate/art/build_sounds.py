#!/usr/bin/env python3
"""Synthesizes the iron-and-ivory sound kit into playdate/source/sounds.

Everything is modal synthesis (struck metal, ivory and wood) plus filtered noise,
written as 22.05 kHz mono IMA ADPCM. Energy is kept above ~300 Hz because the
Playdate speaker reproduces very little below that. Outputs are committed.
"""
import math
import os
import subprocess

import numpy as np
from scipy.signal import butter, fftconvolve, sosfilt

SR = 44100
OUT = os.path.normpath(os.path.dirname(os.path.abspath(__file__)) + "/../source/sounds")
rng = np.random.default_rng(1)


def secs(d):
    return np.arange(int(d * SR)) / SR


def band(x, lo, hi):
    return sosfilt(butter(2, [lo, hi], "band", fs=SR, output="sos"), x)


def norm(x, p=1.0):
    return x / np.abs(x).max() * p


def noise(d, lo, hi, dec):
    t = secs(d)
    return norm(band(rng.normal(size=t.size), lo, hi) * np.exp(-t / dec))


def modes(d, *parts):
    """parts: (freq, decay, amp)"""
    t = secs(d)
    return norm(sum(a * np.sin(2 * np.pi * f * t + i) * np.exp(-t / k) for i, (f, k, a) in enumerate(parts)))


def thump(d, f0, f1, dec):
    t = secs(d)
    return np.sin(2 * np.pi * np.cumsum(f1 + (f0 - f1) * np.exp(-t / .018)) / SR) * np.exp(-t / dec)


class Mix:
    def __init__(self, d):
        self.x = np.zeros(int(d * SR))

    def add(self, s, at=0.0, g=1.0):
        i = int(at * SR)
        n = min(s.size, self.x.size - i)
        if n > 0:
            self.x[i:i + n] += s[:n] * g
        return self


def click(p=1.0):
    return Mix(.06).add(modes(.06, (1900 * p, .006, 1), (3150 * p, .004, .7), (5200 * p, .002, .5))).add(noise(.05, 1500, 8000, .0025), 0, .5).x


def clunk(p=1.0):
    return Mix(.32).add(thump(.3, 230 * p, 105 * p, .045), 0, .8).add(
        modes(.3, (410 * p, .05, 1), (733 * p, .035, .9), (1190 * p, .02, .6), (2210 * p, .01, .5)), 0, .8).add(
        noise(.06, 400, 5000, .008), 0, .7).x


def bell(f, dec=.5, d=1.5):
    return modes(d, (f * .5, dec * 1.2, .3), (f, dec, 1), (f * 1.19, dec * .8, .35), (f * 1.5, dec * .6, .3),
                 (f * 2, dec * .5, .4), (f * 2.74, dec * .3, .3), (f * 3.76, dec * .2, .15))


def ivory(p=1.0):
    return Mix(.1).add(modes(.09, (1480 * p, .014, 1), (2420 * p, .01, .8), (3700 * p, .006, .6))).add(noise(.06, 2000, 7000, .002), 0, .3).x


def coin(p=1.0):
    return modes(.3, (4100 * p, .06, 1), (6350 * p, .045, .7), (8900 * p, .03, .4), (2600 * p, .02, .3))


def coins(mix, at, n, span, g=.2, seed=3):
    r = np.random.default_rng(seed)
    for _ in range(n):
        mix.add(coin(r.uniform(.8, 1.25)), at + r.uniform(0, 1) ** 1.2 * span, r.uniform(.4, 1) * g)
    return mix


def loop(d, lo, hi, wobble, depth):
    """Seamless noise loop: the tail is crossfaded under the head."""
    n, f = int(d * SR), int(.05 * SR)
    x = norm(band(rng.normal(size=n + f + SR // 4), lo, hi)[SR // 4:])
    w = np.linspace(0, 1, f)
    x[:f] = x[:f] * np.sqrt(w) + x[n:n + f] * np.sqrt(1 - w)
    t = secs(d)
    return x[:n] * (1 - depth + depth * np.sin(2 * np.pi * round(wobble * d) / d * t))


def kit():
    k = {}
    k["peg"] = Mix(.07).add(click(1.05), 0, .9).add(noise(.03, 300, 900, .006), 0, .5).x
    k["ratchet"] = click(.85)
    k["reeltick"] = click(.6)
    k["release"] = Mix(.34).add(clunk(.95)).add(noise(.14, 600, 3500, .03), .02, .3).x
    k["lock"] = Mix(.45).add(clunk(1.05)).add(click(1.3), .035, .3).add(clunk(1.5), .115, .22).x
    k["lockfinal"] = Mix(.5).add(clunk(.86)).add(clunk(1.1), .004, .4).add(click(1.3), .035, .3).add(clunk(1.5), .115, .25).x
    k["whirr"] = loop(.6, 300, 1300, 30, .4)
    k["roll"] = loop(.8, 900, 2600, 7, .35)
    k["ball"] = modes(.12, (1250, .022, 1), (2300, .014, .8), (3900, .008, .5))
    k["rattle1"] = ivory(.86)
    k["rattle2"] = ivory(1.0)
    k["rattle3"] = ivory(1.17)
    k["throw"] = noise(.26, 400, 1900, .09) * np.sin(np.pi * secs(.26) / .26)
    k["felt"] = Mix(.18).add(thump(.15, 230, 130, .028), 0, .7).add(ivory(.9), 0, .8).add(noise(.1, 300, 1500, .018), 0, .7).x
    k["spot"] = Mix(.3).add(clunk(1.3), 0, .7).x
    k["win"] = Mix(1.5).add(bell(1650, .45), 0, .9).add(bell(1650, .45), .17, .8).x
    m = Mix(2.0)
    for i in range(4):
        m.add(bell(1650, .45), i * .17, .7)
    k["jackpot"] = coins(m, .12, 30, 1.1, .32).x
    k["coins"] = coins(Mix(1.1), 0, 16, .7, .6, 9).x
    k["stamp"] = Mix(.34).add(thump(.3, 260, 110, .045), 0, .6).add(noise(.14, 450, 2600, .022), 0, .9).add(
        modes(.25, (430, .045, 1), (790, .03, .8), (1350, .015, .5)), 0, .7).add(noise(.16, 2500, 7000, .04), .1, .06).x
    k["type"] = Mix(.08).add(click(.9), 0, .8).add(modes(.06, (620, .012, 1), (980, .008, .6)), 0, .6).x
    k["paper"] = noise(.22, 2200, 7500, .07)
    k["nav"] = Mix(.1).add(ivory(1.25), 0, .8).add(click(1.5), .012, .3).x
    k["select"] = Mix(.3).add(clunk(1.35), 0, .8).add(click(1.2), .05, .5).x
    k["back"] = Mix(.14).add(click(.7), 0, .8).add(click(.55), .055, .6).x
    k["ding"] = bell(1980, .3, .9)
    d = Mix(.75).add(clunk(.9), 0, .8)
    t = secs(.6)
    d.add(norm(band(rng.normal(size=t.size), 350, 1500)) * np.sin(np.pi * np.minimum(1, t / .6)) * (.7 + .3 * np.sin(2 * np.pi * 26 * t)), .05, .35)
    k["doors"] = d.add(clunk(1.25), .56, .35).x
    s = Mix(1.9)  # launch stinger: bulbs clack, doors roll shut and slam, bell
    for i in range(3):
        s.add(clunk(1.5), i * .1, .4)
    t = secs(.7)
    s.add(norm(band(rng.normal(size=t.size), 350, 1700)) * (t / .7) ** 1.5 * (.7 + .3 * np.sin(2 * np.pi * (14 + 20 * t) * t)), .22, .45)
    k["launch"] = s.add(clunk(.82), .92, 1.1).add(clunk(1.1), .925, .5).add(bell(1650, .45), 1.0, .5).x
    return k


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.endswith(".wav"):
            os.remove(f"{OUT}/{f}")
    room = rng.normal(size=int(.2 * SR)) * np.exp(-secs(.2) / .04)
    room = sosfilt(butter(1, 5000, "low", fs=SR, output="sos"), room)
    room /= np.sqrt((room ** 2).sum())
    size = 0
    for name, x in kit().items():
        looped = name in ("whirr", "roll")
        if not looped:
            x = np.concatenate([x, np.zeros(int(.05 * SR))])
            x = x + .08 * fftconvolve(x, room)[:x.size]
            n = int(.012 * SR)
            x[-n:] *= np.linspace(1, 0, n)
        x = sosfilt(butter(2, 140, "high", fs=SR, output="sos"), x)
        x = np.tanh(norm(x) * 1.15)
        x = norm(x, .89)
        path = f"{OUT}/{name}.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(SR), "-ac", "1", "-i", "-",
                        "-ar", "22050", "-c:a", "adpcm_ima_wav", "-fflags", "+bitexact", path],
                       input=(x * 32767).astype("<i2").tobytes(), check=True)
        power, fr = np.abs(np.fft.rfft(x)) ** 2, np.fft.rfftfreq(x.size, 1 / SR)
        size += os.path.getsize(path)
        print(f"{name:10} {x.size / SR:4.2f}s  below 300 Hz {100 * power[fr < 300].sum() / power.sum():3.0f}%")
    print(f"total {size // 1024} KB")
