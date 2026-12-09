from collections import deque
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from auction import live, ye_capture
from auction.replay_library import ReplayLibrary
from auction.server import LiveFeed


def config():
    return {"profile": {}, "templates": {}, "replay": {"catalog": []}}


def reading(turn, category, **fields):
    return {"hero": "ye_shunguang", "role_evidence": "hud", "round": turn,
            "notice_round": turn, "category": category, "source": "announcement",
            "raw": f"叶瞬光 · 品类揭示 · {category}", **fields}


def capture_fixture():
    """A real stdin/stdout child, with no Windows game or Tk window required."""
    game = live.LiveRound(config(), {})
    for line in sys.stdin.buffer:
        packet = json.loads(line)
        if packet["type"] != "ye_skill":
            raise ValueError("unexpected protocol")
        event = {"type": "ability_reply", "request": packet["request"]}
        try:
            game.manual_ye(packet, 1)
            event["yeSkill"] = game.ye.snapshot()
        except ValueError as error:
            event["error"] = str(error)
        sys.stdout.buffer.write(json.dumps(event).encode("utf8") + b"\n")
        sys.stdout.buffer.flush()


class YeLiveTests(unittest.TestCase):
    def test_board_crosscheck_requires_the_same_positions_twice(self):
        signals = ye_capture.SkillSignals()
        notice = reading(2, "日用服饰", source="board_activation", activation=True, anchors=((1,5),(4,1)))
        self.assertFalse(signals.observe(notice,7)["confirmed"])
        different = dict(notice, anchors=((1,5),(4,11)))
        self.assertNotIn("confirmed",signals.observe(different,7.2))
        self.assertTrue(signals.observe(different,7.4)["confirmed"])
        self.assertFalse(signals.observe(different,7.6))

    def test_early_end_needs_a_stable_numbered_rush_before_final_bidding(self):
        game = live.LiveRound(config(),{})
        for phase,turn,final in [("rush",2,0),("purchase",2,0),("final",None,2)]:
            game.observe_bid_stage(phase,turn,final)
        self.assertFalse(game.ended_after)
        for phase,turn,final in [("rush",2,0),("rush",2,0),("final",None,1),("final",None,2)]:
            game.observe_bid_stage(phase,turn,final)
        self.assertEqual(game.ended_after,2)

    def test_two_distinct_captures_interruption_and_repeated_notices(self):
        signals = ye_capture.SkillSignals()
        notice = reading(1, "收藏纪念")
        single = signals.observe(notice, 1)
        self.assertFalse(single["confirmed"])
        self.assertNotIn("hero", single)
        self.assertEqual(signals.observe({}, 1.1), {})
        self.assertEqual(signals.observe(notice, 1.2), {})
        self.assertEqual(signals.observe(notice, 1.2), {})  # one capture delivered twice
        self.assertEqual(signals.observe(notice, 4.0), {})  # acquisition paused
        confirmed = signals.observe(notice, 4.2)
        self.assertEqual((confirmed["hero"], confirmed["round"], confirmed["category"], confirmed["confirmed"]),
                         (True, 1, "收藏纪念", True))
        self.assertEqual(signals.observe(notice, 4.4), {})
        foreign = reading(2, "珠宝饰品", source="public")
        signals.observe(foreign, 4.6)
        self.assertEqual(signals.observe(foreign, 4.8), {"round": 2})
        fresh = ye_capture.SkillSignals()
        select_screen = {"hero": "ye_shunguang", "role_evidence": "selection"}
        self.assertFalse(fresh.observe(select_screen, 5))
        self.assertFalse(fresh.observe(select_screen, 5.2))

    def test_manual_advancement_and_correction_are_one_transaction(self):
        game = live.LiveRound(config(), {})
        with self.assertRaises(ValueError):
            game.manual_ye({"skillRound": 1, "category": "珠宝饰品", "advance": True}, 1)
        game.ye_turn = 1
        self.assertTrue(game.manual_ye({"character": "ye_shunguang"}, 2))
        self.assertEqual(game.ye.snapshot()["currentRound"], 1)
        pick = {"skillRound": 1, "category": "收藏纪念"}
        self.assertTrue(game.manual_ye(pick, 3))
        original = game.ye.snapshot()
        for invalid in [{"skillRound": 2, "category": "珠宝饰品"},
                        {"skillRound": 2, "category": "收藏纪念", "advance": True},
                        {"skillRound": 3, "category": "无此品类", "advance": True}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                game.manual_ye(invalid, 3.1)
            self.assertEqual(game.ye.snapshot(), original)
        self.assertFalse(game.manual_ye(pick, 4))
        self.assertEqual(game.ye.snapshot(), original)
        self.assertTrue(game.manual_ye({"skillRound": 3, "category": "珠宝饰品", "advance": True}, 6))
        rows = game.ye.snapshot()["rounds"]
        self.assertEqual([r["status"] for r in rows], ["confirmed", "missing", "confirmed"])
        self.assertEqual((rows[2]["source"], rows[2]["time"]), ("manual", 6))

    def test_child_reply_and_wrong_match_review_and_archive_rejection(self):
        feed = LiveFeed(config())
        def start(match):
            feed.publish({"type": "round", "round": match, "title": match})
        start("first")
        process = subprocess.Popen([sys.executable, "-B", "-m", "tests.test_ye_live", "--capture-fixture"],
                                   cwd=Path(__file__).resolve().parents[1],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        consumer = Thread(target=feed.consume, args=(process.stdout,), daemon=True)
        consumer.start()
        try:
            base = {"run": feed.run, "round": "first"}
            state = feed.send_ability(process, {**base, "character": "ye_shunguang"})
            self.assertTrue(state["yeSkill"]["active"])
            pick = {**base, "skillRound": 1, "advance": True, "category": "收藏纪念"}
            self.assertEqual(feed.send_ability(process, pick)["yeSkill"]["rounds"][0]["category"], "收藏纪念")
            with self.assertRaisesRegex(ValueError, "不重复"):
                feed.send_ability(process, {**pick, "skillRound": 2})
            self.assertFalse(feed.replies)
            for stale in [{**pick, "run": "previous"}, {**pick, "round": "previous"}]:
                with self.assertRaises(ValueError):
                    feed.send_ability(process, stale)
            feed.publish({"type": "status", "status": "review", "message": "结算"})
            with self.assertRaises(ValueError):
                feed.send_ability(process, pick)
            feed.publish({"type": "settled", "round": "first", "frame": {}, "settlement": {}, "archiveId": "saved"})
            with self.assertRaises(ValueError):
                feed.send_ability(process, pick)
            start("second")
            with self.assertRaises(ValueError):
                feed.send_ability(process, pick)
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=4)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                consumer.join(3)
        self.assertEqual(process.returncode, 0)

    def test_monitor_archives_three_turns_and_keeps_early_notice_in_the_next_match(self):
        board = Image.new("RGB", (160, 90), "blue")
        notice_screen = Image.new("RGB", (160, 90), "green")
        settlement = Image.new("RGB", (160, 90), "orange")
        events = deque()
        for turn, category in enumerate(("收藏纪念", "珠宝饰品", "音像文件"), 1):
            events.extend([(board, reading(turn, category))] * 3)
        events.extend([(settlement, {})] * 2)
        # Both distinct notice captures, and the role/round confirmation, precede
        # the purchase screen that establishes a new match. The card disappears.
        events.extend([(notice_screen, reading(1, "工业物资"))] * 2)
        events.extend([(board, {})] * 3)
        now = [100.]
        messages, decisions, actions = Queue(), Queue(), Queue()
        decisions.put(("confirm", 205))
        old_round = "20261207-121000-0123456789abcdef"

        class BufferedScreens:
            def __init__(self, *args, **kwargs):
                self.tracker = ye_capture.SkillSignals()

            def reset(self, new_match):
                self.tracker = ye_capture.SkillSignals()
                actions.put({"run": "test", "round": old_round, "character": "ye_shunguang", "request": "late"})

            def get(self, seq):
                image, data = events.popleft()
                now[0] += .3
                event = self.tracker.observe(data, now[0])
                self.observations = [(now[0], event, image)] if event else []
                return seq + 1, now[0], image

            def signals(self, _):
                return self.observations

            def purchase_events(self, _, *, flush=False):
                return []

            def close(self):
                pass

        stop = SimpleNamespace(wait=lambda _: not events, is_set=lambda: not events)
        wire = BytesIO()
        with TemporaryDirectory() as directory, ExitStack() as mocks:
            root = Path(directory)
            for obj, name, replacement in (
                    (live, "check_ocr", lambda _: None),
                    (live, "monotonic", lambda: now[0]),
                    (live, "title_crop", lambda image: image),
                    (live, "card_signature", lambda *_: None),
                    (live.capture, "win32", Mock),
                    (live.ye_capture, "ScreenBuffer", BufferedScreens),
                    (live.vision, "pictured_phase", lambda image: "" if image is notice_screen else "purchase"),
                    (live.opening_capture, "banner_name", lambda _: ""),
                    (live.opening_capture.AbilityObservation, "records", lambda *_: None),
                    (live.live_board.BoardObservations, "pair", lambda *_: None),
                    (live.LiveRound, "suggest_board", lambda *_: None),
                    (live.settlement_capture, "locate_final_value", lambda img: img is settlement),
                    (live.settlement_capture, "read_value", lambda *_: {"value": 200, "raw": ["200"], "tile": ""}),
                    (live.sys, "stdout", SimpleNamespace(buffer=wire))):
                mocks.enter_context(patch.object(obj, name, replacement))
            live.monitor({**config(), "window": 42, "web_feed": True, "control_run": "test"}, root/"db",
                         root/(old_round + ".json"), stop, messages, decisions, Event(), actions)
            self.assertFalse([msg for kind,msg in messages.queue if kind == "done"], list(messages.queue))
            packets = [json.loads(line) for line in wire.getvalue().splitlines()]
            saved = next(packet for packet in packets if packet["type"] == "settled")
            archive = ReplayLibrary(root/"db").get(saved["archiveId"])["payload"]["replay"]
            self.assertEqual(archive["settlement"]["value"], 205)
            self.assertEqual([row["category"] for row in archive["yeSkill"]["rounds"]],
                             ["收藏纪念", "珠宝饰品", "音像文件"])
            self.assertEqual([row["source"] for row in archive["yeSkill"]["rounds"]], ["announcement"] * 3)
            self.assertEqual(archive["frames"][-1]["phase"], "settlement")
            frames = archive["frames"][:-1]
            self.assertTrue(all(f["image"].startswith("data:image/jpeg;") for f in frames))
            self.assertEqual([f["time"] for f in frames], sorted(f["time"] for f in frames))
            self.assertTrue(any(p["type"] == "ability_reply" and p["request"] == "late" and "error" in p
                                for p in packets))
            start = [p for p in packets if p["type"] == "round"]
            self.assertEqual(len(start), 2)
            second = json.loads((root/(start[-1]["round"] + ".json")).read_bytes())["replay"]
            self.assertEqual([row["category"] for row in second["yeSkill"]["rounds"]], ["工业物资", "", ""])
            self.assertTrue(all(f["phase"] == "ability" for f in second["frames"]))


if __name__ == "__main__":
    if "--capture-fixture" in sys.argv:
        capture_fixture()
    else:
        unittest.main()
