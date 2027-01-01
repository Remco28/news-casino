"""Guards the Playdate launcher suite and asset references: a wrong size or missing file is only
noticed on the device, because pdc compiles without complaint."""

import re
import struct
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "playdate" / "source"
LAUNCHER = SOURCE / "launcher"


def png_header(path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    width, height, _depth, color_type = struct.unpack(">IIBB", data[16:26])
    has_alpha = color_type in (4, 6) or b"tRNS" in data
    return (width, height), has_alpha


@pytest.mark.parametrize(
    "name, size",
    [
        ("card", (350, 155)),
        ("card-pressed", (350, 155)),
        ("icon", (32, 32)),
        ("icon-pressed", (32, 32)),
        ("launchImage", (400, 240)),
        ("wrapping-pattern", (400, 240)),
    ],
)
def test_launcher_image_size(name, size):
    assert png_header(LAUNCHER / f"{name}.png")[0] == size


@pytest.mark.parametrize(
    "folder, size",
    [("card-highlighted", (350, 155)), ("icon-highlighted", (32, 32)), ("launchImages", (400, 240))],
)
def test_launcher_animation_frames_are_contiguous(folder, size):
    frames = sorted(int(p.stem) for p in (LAUNCHER / folder).glob("*.png"))
    assert frames == list(range(1, len(frames) + 1)) and frames
    assert all(png_header(LAUNCHER / folder / f"{n}.png")[0] == size for n in frames)


def test_launch_image_is_opaque():
    # Transition frames may be see-through over the launcher; the loading screen may not.
    assert png_header(LAUNCHER / "launchImage.png")[1] is False


def test_every_asset_named_in_lua_exists():
    missing = []
    for lua in SOURCE.rglob("*.lua"):
        code = lua.read_text()
        for name in re.findall(r'UI\.image\("([^"]+)"\)', code):
            if not (SOURCE / "images" / f"{name}.png").exists():
                missing.append(name)
        for name in re.findall(r'UI\.table\("([^"]+)"\)', code):
            if not list((SOURCE / "images").glob(f"{name}-table-*.png")):
                missing.append(name)
        for name in re.findall(r'Audio\.(?:play|loop)\("([^"]+)"[,)]', code):
            if not (SOURCE / "sounds" / f"{name}.wav").exists():
                missing.append(name)
    assert not missing
