from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from auction.live import LiveRound, archive_round, live_source, review_result, screenshot_uri
from auction.server import latest_live_board, save_json
from auction.replay_library import ReplayLibrary
from auction.settlement_capture import CAPTIONS, locate_final_value, locate_value, parse_amount
from tests.bench_valuation import archive_cases, pre_settlement_indices


class SettlementTests(unittest.TestCase):
    def test_buffer_keeps_end_frames_after_the_window_returns_to_lobby(self):
        from collections import deque
        from threading import Condition
        from auction.ye_capture import ScreenBuffer
        buf = ScreenBuffer.__new__(ScreenBuffer)
        buf.condition,buf.stop,buf.error = Condition(),Event(),None
        buf.settlements=deque([(21,1.2,"final A"),(22,1.4,"final B")],maxlen=2)
        buf.latest=(27,2.4,"lobby")
        self.assertEqual(buf.settlement_image(20),"final B")
        self.assertEqual(buf.get(20),(21,1.2,"final A"))
        self.assertEqual(buf.get(21),(22,1.4,"final B"))
        self.assertEqual(buf.get(22),buf.latest)
        self.assertIsNone(buf.settlement_image(27))

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = ReplayLibrary(Path(temp.name)/"test.sqlite3")
        self.source = live_source(Path("20261207-103500-abcdef1.json"))
        self.game = LiveRound({"profile": {}, "replay": {"catalog": []}}, {})
        self.game.replay["frames"].append({"id": "clue", "time": 4, "clues": [], "marks": []})
        self.game.results[0] = {"estimate": {"value": 451}}
        self.evidence = {"time": 4, "value": 400, "raw": ["400", "400"], "image": "picture", "tile": ""}

    def test_accept_corrected_value_and_keep_pre_settlement_frames(self):
        saved = archive_round(self.db, self.source, self.game, self.evidence, "405")
        second = archive_round(self.db, self.source, self.game, self.evidence, "405")
        self.assertFalse(second["created"])
        record = self.db.get(saved["id"])
        self.assertEqual(record["meta"]["settlement_value"], 405)
        self.assertEqual(record["payload"]["results"]["0"]["estimate"]["value"], 451)
        replay = record["payload"]["replay"]
        self.assertEqual(replay["settlement"]["ocr_value"], 400)
        self.assertEqual(replay["frames"][-1]["image"], "picture")
        self.assertEqual(list(pre_settlement_indices(replay)), [(0, self.game.replay["frames"][0])])
        self.assertEqual(next(archive_cases(self.db.path))[2], 405)
        self.assertFalse(self.db.valuation_samples())

    def test_board_proposals_survive_archive_without_becoming_confirmed_clues(self):
        folder = self.db.path.parent / "live"
        path = folder / "20261207-103500-abcdef123456.json"
        source = live_source(path)
        payload = {"replay": self.game.replay}
        self.assertIsNone(latest_live_board(folder, self.db))
        save_json(path, payload)
        self.assertEqual(latest_live_board(folder, self.db), payload)
        layout = {"region":[10,10,60,60],"grid":[10,12],"reference":[1280,720]}
        suggestion = {"row":1,"col":1,"width":2,"height":1}
        evidence = {**self.evidence, "image":screenshot_uri(Image.new("RGB",(1280,720)))}
        proposed = {"boardLayout":layout, "marks":[suggestion], "warnings":[], "detectedOccupied":2}
        with patch("auction.board_image.read_board", return_value=proposed):
            saved = archive_round(self.db, source, self.game, evidence, "405")
        self.assertEqual(latest_live_board(folder, self.db), {"archiveId": saved["id"]})
        last = self.db.get(saved["id"])["payload"]["replay"]["frames"][-1]
        self.assertEqual(last["boardLayout"], layout)
        self.assertEqual(last["boardSuggestions"], [suggestion])
        self.assertEqual(last["marks"], [])
        self.assertEqual(last["detectedOccupied"], 2)
        self.assertEqual(last["clues"], [])

    def test_dismiss_and_retry(self):
        messages, commands = Queue(), Queue()
        commands.put(("resume", None))
        self.assertFalse(review_result(self.db, self.source, self.game, self.evidence, Event(), messages, commands))
        self.assertFalse(self.db.list())
        commands.put(("confirm", "4-50"))
        commands.put(("confirm", "450"))
        self.assertTrue(review_result(self.db, self.source, self.game, self.evidence, Event(), messages, commands))
        self.assertIn("retry", [event for event, _ in messages.queue])
        self.assertEqual(self.db.list()[0]["settlement_value"], 450)

    def test_numbers_and_non_settlement_screen(self):
        self.assertEqual(parse_amount("９，１３３，５５０"), 9133550)
        for value in ("+3,421,550", "-100", "5,71,2000", "1.25", ""):
            with self.assertRaises(ValueError):
                parse_amount(value)
        self.assertIsNone(locate_value(Image.new("RGB", (1280, 720), "grey")))

    def test_value_rollup_waits_for_all_three_player_results(self):
        # Both the caption and the Next button are already present while values roll.
        for bar, paper in ((4, 116), (53, 246)):
            with self.subTest(bar=bar):
                image = Image.new("RGB", (1280, 720), "#343434")
                draw = ImageDraw.Draw(image)
                for x, caption in zip((345, 490), CAPTIONS):
                    draw.rectangle((x-62, 296, x+62, 318), fill=(bar,)*3)
                    draw.rectangle((x-62, 319, x+62, 345), fill=(paper,)*3)
                    glyph = Image.fromarray(caption).convert("L")
                    image.paste((216,)*3, (x-32,300,x+32,316), glyph)
                boxes = locate_value(image)
                self.assertTrue(boxes)
                self.assertIsNone(locate_final_value(image))
                top = boxes[0][1] + 191
                for x in (327, 417, 507):
                    self.assertIsNone(locate_final_value(image))
                    for i in range(5):
                        draw.rectangle((x-14+i*6,top,x-12+i*6,top+8), fill=(239,82,49))
                self.assertEqual(locate_final_value(image), boxes)
