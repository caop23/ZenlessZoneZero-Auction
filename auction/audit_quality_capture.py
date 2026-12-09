"""Replay archived game pixels through the Windows monitor into a temporary library.

Print only the acquisition clock, delivered clues and board marks. No in-game
observations, estimates or settlement answers from the archive enter the monitor.
"""
import argparse
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from . import audit_rounds, live, purchase_buffer, vision, ye_capture


def pictures(replay, until):
    frames = replay["frames"]
    settlement = min((f["time"] for f in frames if f.get("phase") == "settlement"), default=float("inf"))
    shots = {}
    seen = set()
    for frame in frames:
        wire = frame.get("image")
        if not wire or frame.get("phase") == "settlement":
            continue
        evidence = frame.get("stageEvidence") or frame.get("purchaseEvidence") or {}
        change = evidence.get("boardChange") or {}
        at = frame.get("evidenceTime", evidence.get("textTime", frame["time"]))
        if change.get("status") == "bound" and change.get("after"):
            at = change["after"][-1]
        at = round(at, 3)
        if at > until or at >= settlement:
            continue
        digest = sha256(wire.encode()).digest()
        if digest not in seen:
            shots.setdefault(at, wire)
            seen.add(digest)
    evidence = replay.get("eventEvidence", {})
    for event in evidence.get("events", []):
        for sample in event.get("samples", []):
            at = round(sample["time"], 3)
            wire = evidence["images"].get(sample.get("imageId"))
            if wire and at <= until and at < settlement:
                shots[at] = wire
    return sorted(shots.items())


def play(payload, until=float("inf")):
    source = payload["replay"]
    shots = pictures(source, until)
    settings = {k:v for k,v in source["settings"].items() if k in ("rows","cols","min_items","prefix","exclude")}
    config = {"profile":payload["profile"], "templates":payload.get("templates", {}),
              "replay":{"settings":settings, "catalog":source["catalog"]}, "character":"auto", "window":1}
    stop = Event()
    messages = Queue()
    rounds = []
    now = 1000.
    sent = 0
    revisions = {}
    states = []
    timeline = []

    def snapshot():
        if not sent or not rounds:
            return
        order = []
        for frame in rounds[0].replay["frames"]:
            payload = {k:frame[k] for k in ("id","time","marks","clues","phase") if k in frame}
            frozen = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            if frozen not in revisions:
                revisions[frozen] = len(states)
                states.append(json.loads(frozen))
            order.append(revisions[frozen])
        if not timeline or timeline[-1][1] != order:
            timeline.append([shots[sent-1][0], order])

    class FilmBuffer(ye_capture.ScreenBuffer):
        def _capture(self):
            pass

        def get(self, after):
            nonlocal now, sent
            snapshot()
            if sent == len(shots):
                stop.set()
                return sent, now, None
            at, wire = shots[sent]
            now = 1000. + at
            image = vision.decode_image(wire)
            small = image if image.width<=1600 else image.resize(
                (1600, round(1600*image.height/image.width)), Image.Resampling.BILINEAR)
            card = purchase_buffer.sample(small, now, self.profile, image, all_stages=True)
            consumed = Event()

            class SampleQueue(deque):
                def __bool__(queue):
                    if not len(queue):
                        consumed.set()
                    return bool(len(queue))

            with self.condition:
                self.purchases.observe(card)
                self.samples = SampleQueue([(self.match, now, small, card is not None)])
                self.condition.notify_all()
            if not consumed.wait(25) or self.error:
                raise RuntimeError(str(self.error or "棋盘识别等待超时"))
            sent += 1
            return sent, now, image

    class RecordedRound(live.LiveRound):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            rounds.append(self)

    with TemporaryDirectory() as temp, patch.object(ye_capture, "ScreenBuffer", FilmBuffer), \
            patch.object(live, "LiveRound", RecordedRound), patch.object(live, "monotonic", lambda: now), \
            patch.object(live.capture, "win32", lambda: SimpleNamespace(IsWindow=lambda hwnd: True)):
        live.monitor(config, Path(temp)/"blank.sqlite3", Path(temp)/"round.json",
                     stop, messages, Queue(), Event(), Queue())
        while not messages.empty():
            kind, value = messages.get()
            if kind == "done":
                raise RuntimeError(value)
    if sent != len(shots) or len(rounds) != 1:
        raise RuntimeError("保存画面未能全部送入同一空白对局")
    snapshot()
    return {"times":[at for at,_ in shots], "states":states, "timeline":timeline}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--match", required=True, help="库内完整的对局 ID")
    parser.add_argument("--until", type=float, default=float("inf"), help="最后允许输入的原图时刻（秒）")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    for key, _, payload in audit_rounds.complete_records(args.library):
        if key == args.match:
            output = play(payload, args.until)
            args.output.write_text(json.dumps(output, ensure_ascii=False), encoding="utf8")
            return
    parser.error("没有找到该对局 ID")


if __name__ == "__main__":
    main()
