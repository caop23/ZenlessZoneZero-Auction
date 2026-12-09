"""Visible character banners and record panels on the in-game HUD."""

import base64

import numpy as np
from PIL import Image

from . import vision


# The two labeled banner crops used by the recording reader in ui/frame-picker.js.
BANNERS = {
    name: np.unpackbits(np.frombuffer(base64.b64decode(bits), dtype=np.uint8))[:340].reshape(10, 34)
    for name, bits in {
        "线索窃取": "AAAAAAAAAAACY+f38fn9zdRmNCN1GY4L3YZj5lcg+KiV/AEIIRgAAAAAAA==",
        "贵重检测": "AAAAAAfvxM/h+/vI+P7+fv4fP7gPhQfN5+DB+RroQP5eAgAAAAAAAAAAAA==",
    }.items()
}


def hud_crop(image, x, y, w, h):
    sx, sy = image.width / 640, image.height / 360
    box = (round(x*sx), round(y*sy), round((x+w)*sx), round((y+h)*sy))
    return np.asarray(image.crop(box).resize((w,h), Image.Resampling.BILINEAR), dtype=np.int16)


def banner_name(image):
    rgb = hud_crop(image, 15, 79, 92, 15)
    ink = (rgb.min(axis=2) > 155) & (np.ptp(rgb, axis=2) < 41)
    if not 78 <= ink.sum() <= 440:
        return ""
    windows = np.lib.stride_tricks.sliding_window_view(ink, (10,34))
    areas = windows.sum(axis=(-1,-2))
    scores = []
    for name, mask in BANNERS.items():
        overlap = (windows & mask).sum(axis=(-1,-2))
        score = np.where(overlap >= 53, overlap / (areas + mask.sum() - overlap), 0)
        scores.append((score.max(), name))
    (best, name), (runner, _) = sorted(scores, reverse=True)
    threshold = .68 if name == "贵重检测" else .48
    return name if best >= threshold and best-runner >= .045 else ""


def records_visible(image):
    r,g,b = hud_crop(image, 345,13,70,15).transpose(2,0,1)
    if ((r >= 111) & (g >= 131) & (g-b >= 55)).mean() <= .5:
        return False
    r,g,b = hud_crop(image, 576,11,29,20).transpose(2,0,1)
    return ((r >= 119) & (r-g >= 67) & (r-b >= 65)).mean() > .15


class AbilityObservation:
    def __init__(self):
        self.name = ""
        self.last_seen = self.next_read = float("-inf")
        self.recorded = False
        self.previous = None

    def banner(self, name, elapsed):
        if not name:
            return None
        fresh = name != self.name or elapsed-self.last_seen > 12
        self.name, self.last_seen = name, elapsed
        if fresh:
            self.recorded, self.previous, self.next_read = False, None, elapsed+.4
            return {"phase":"ability", "phase_text":"角色能力", "ability":{"name":name,"rows":[]},
                    "clues":[], "raw":"", "warnings":[]}
        return None

    def records(self, image, elapsed, profile):
        if self.name != "线索窃取" or self.recorded or elapsed-self.last_seen > 12:
            return None
        if not records_visible(image):
            self.previous = None
            return None
        if elapsed < self.next_read:
            return None
        self.next_read = elapsed + .4
        reading = vision.scan_ability_record(image, profile, self.name)
        previous, self.previous = self.previous, reading
        rows = reading["ability"]["rows"]
        if rows and previous and previous["ability"]["rows"] == rows:
            self.recorded = True
            reading["phase_text"] = "角色能力记录"
            return previous, reading
        return None
