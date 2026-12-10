import json
from contextlib import closing
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from queue import Queue
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
from auction import live, server as server_module
from auction.server import bind_workspace, Handler, LiveFeed, LoopbackServer


def feed_config():
    return {"window": 17, "profile": {"reference": [1280, 720]}, "templates": {},
            "replay": {"catalog": [{"id": "图鉴项目"}], "settings": {"cols": 12}}}


def start_round(feed, name="局一"):
    feed.publish({"type": "round", "round": name, "title": name})


def publish_clue(feed, name, image):
    feed.publish({"type": "frame", "round": name, "frame": {"id": image, "image": image},
                  "result": {"estimate": {"value": 100}}})


class FeedTests(unittest.TestCase):
    def test_capture_progress_without_analysis_frames(self):
        feed = LiveFeed(feed_config())
        start_round(feed)
        cursor = feed.poll(None, 0)["seq"]
        for samples, available in ((1, True), (8, True), (8, False), (9, True)):
            progress = {"samples":samples, "available":available, "phase":"purchase" if available else ""}
            feed.publish({"type":"capture", **progress})
            latest = feed.poll(feed.run, cursor)
            self.assertFalse(latest["changed"])
            self.assertEqual(latest["capture"], progress)
            self.assertNotIn("frames", latest)
            self.assertNotIn("results", latest)

    def test_missed_settlement_resumes_in_a_separate_draft(self):
        window = Mock()
        window.GetForegroundWindow.return_value = 17
        window.IsIconic.return_value = False
        sequence = ["purchase","purchase","final","final","purchase","purchase"]
        pictures = [Image.new("RGB", (160, 90), (n,0,0)) for n in range(len(sequence))]
        phase_of = lambda image: sequence[image.getpixel((0,0))[0]]
        def scan(image, *_):
            value = 1 if image.getpixel((0,0))[0] < 2 else 2
            return {"phase":"purchase", "phase_text":"线索购买", "raw":str(value), "warnings":[],
                    "clues":[{"kind":"count","value":value,"source":{"card":1}}]}
        stop = Mock()
        stop.wait.side_effect = [False]*len(sequence) + [True]
        wire = BytesIO()
        with (TemporaryDirectory() as directory,
              patch.object(live.sys,"stdout",SimpleNamespace(buffer=wire)),
              patch.object(live.capture,"win32",return_value=window),
              patch.object(live.capture,"capture",side_effect=pictures),
              patch.object(live,"check_ocr"),
              patch.object(live,"title_crop",side_effect=lambda im:im),
              patch.object(live.vision,"pictured_phase",side_effect=phase_of),
              patch.object(live,"card_signature",side_effect=lambda im,*_:np.ones(4,dtype=bool) if phase_of(im)=="purchase" else None),
              patch.object(live.vision,"scan_stage_cards",side_effect=scan),
              patch.object(live.settlement_capture,"locate_final_value",return_value=None)):
            root = Path(directory)
            config = feed_config()
            config["web_feed"] = True
            config["replay"]["catalog"] = [{"id":"one","rarity":"C","category":"工业物资","width":1,"height":1,"value":100}]
            config["replay"]["settings"] = {"rows":1, "cols":2, "min_items":0}
            messages = Queue()
            live.monitor(config,root/"db",root/"first.json",stop,messages,Queue(),Mock(is_set=lambda:False))
            self.assertFalse([msg for kind,msg in messages.queue if kind=="done"], list(messages.queue))
            packets = [json.loads(row) for row in wire.getvalue().splitlines()]
            rounds = [e["round"] for e in packets if e["type"]=="round"]
            self.assertEqual(len(rounds), 2)
            for name,expected in zip(rounds,(1,2)):
                replay = json.loads((root/(name+".json")).read_bytes())["replay"]
                self.assertEqual([c["value"] for f in replay["frames"] for c in f["clues"] if c["enabled"]],[expected])
                self.assertNotIn("settlement", replay)

    def test_background_evidence_keeps_prior_result_and_status(self):
        feed = LiveFeed(feed_config())
        start_round(feed)
        evidence = {"id":"底图","analysisChanged":False,"image":"原图"}
        feed.publish({"type":"frame","round":"局一","frame":evidence,"result":{"estimate":{"value":100}}})
        initial = feed.poll(None,0)
        self.assertEqual(initial["frames"],[evidence])
        self.assertEqual(initial["results"],{})
        self.assertEqual(initial["status"],"waiting")
        publish_clue(feed,"局一","线索")
        active = feed.poll(None,0)
        feed.publish({"type":"frame","round":"局一","frame":{**evidence,"id":"复核"}})
        update = feed.poll(feed.run,active["seq"])
        self.assertEqual(update["results"],{})
        self.assertEqual(update["message"],active["message"])
        self.assertEqual(list(feed.poll(None,0)["results"]),[1])

    def test_first_attach_and_incremental_cursors_are_independent(self):
        feed = LiveFeed(feed_config())
        start_round(feed)
        publish_clue(feed, "局一", "第一张")
        first = feed.poll(None, 0)
        self.assertTrue(first["reset"])
        self.assertNotIn("window", first["config"])
        self.assertEqual(first["frames"][0]["image"], "第一张")
        cursor = first["seq"]
        self.assertFalse(feed.poll(feed.run, cursor)["changed"])
        self.assertNotIn("frames", feed.poll(feed.run, cursor))
        self.assertNotIn("config", feed.poll(None, 0, probe=True))
        publish_clue(feed, "局一", "第二张")
        for _ in range(2):
            delta = feed.poll(feed.run, cursor)
            self.assertFalse(delta["reset"])
            self.assertEqual(delta["from"], 1)
            self.assertEqual(list(delta["results"]), [1])
            wire = json.dumps(delta, ensure_ascii=False)
            self.assertIn("第二张", wire)
            self.assertNotIn("第一张", wire)
            self.assertNotIn("图鉴项目", wire)
        feed.publish({"type": "status", "status": "review", "message": "核对结算"})
        status = feed.poll(feed.run, delta["seq"])
        self.assertEqual((status["status"], status["frames"], status["from"]), ("review", [], 2))

    def test_round_reset_confirmed_settlement_and_resume(self):
        feed = LiveFeed(feed_config())
        start_round(feed)
        publish_clue(feed, "局一", "第一张")
        first = feed.poll(None, 0)
        feed.publish({"type": "settled", "round": "局一", "frame": {"id":"end"},
                      "settlement": {"value": 88}, "archiveId": "archive"})
        end = feed.poll(feed.run, first["seq"])
        self.assertEqual(end["status"], "settled")
        self.assertEqual((end["from"], end["settlement"], end["archiveId"]), (1, {"value":88}, "archive"))
        start_round(feed, "局二")
        publish_clue(feed, "局一", "不能串局")
        publish_clue(feed, "局二", "新局截图")
        next_round = feed.poll(feed.run, end["seq"])
        self.assertEqual((next_round["reset"], next_round["from"], next_round["round"]), (True, 0, "局二"))
        self.assertEqual([f["id"] for f in next_round["frames"]], ["新局截图"])
        self.assertIsNone(next_round["settlement"])
        self.assertNotIn("config", next_round)
        self.assertIn("config", feed.poll("expired capture", first["seq"]))
        feed.consume(BytesIO())
        stopped = feed.poll(feed.run, next_round["seq"])
        self.assertEqual((stopped["status"], stopped["frames"]), ("stopped", []))
        self.assertEqual(feed.poll(None, 0)["frames"], next_round["frames"])

    def test_monitor_publishes_stable_clues_and_waits_for_settlement_confirmation(self):
        window = Mock()
        window.GetForegroundWindow.return_value = 17
        window.IsIconic.return_value = False
        card = Image.new("RGB", (160, 90))
        final = Image.new("RGB", (160, 90), "gray")
        board = {"rows": 1, "cols": 2}
        cfg = {"window":17, "profile":{"reference":[1280,720]}, "web_feed":True, "templates":{},
               "replay":{"settings":board, "catalog":[{"id":"one", "value":100, "height":1, "width":1,
                                                       "rarity":"C", "category":"工业物资"}]}}
        text = {"phase":"purchase", "phase_text":"个人线索购买", "raw":"2", "warnings":[],
                "clues":[{"kind":"count", "value":2, "source":{"card":1}}]}
        stop, manual, messages, commands = Mock(), Mock(), Queue(), Queue()
        stop.wait.side_effect = [False]*6 + [True]
        stop.is_set.return_value = manual.is_set.return_value = False
        commands.put(("confirm", "200"))
        output = BytesIO()
        with (
            TemporaryDirectory() as directory,
            patch.object(live.sys, "stdout", SimpleNamespace(buffer=output)),
            patch.object(live.capture, "win32", return_value=window),
            patch.object(live.capture, "capture", side_effect=[card, card, final, final, card, card]),
            patch.object(live, "check_ocr"),
            patch.object(live, "card_signature", return_value=np.ones(4, dtype=bool)),
            patch.object(live.vision, "scan_stage_cards", return_value=text),
            patch.object(live.settlement_capture, "locate_final_value", side_effect=lambda image: image is final),
            patch.object(live.settlement_capture, "read_value", return_value={"value":200,"raw":["200"],"tile":""}),
        ):
            folder = Path(directory)
            live.monitor(cfg, folder/"db.sqlite3", folder/"draft.json", stop, messages, commands, manual)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([e["type"] for e in events if e["type"] != "status"],
                         ["round", "frame", "settled", "round", "frame"], events)
        self.assertEqual([e["status"] for e in events if e.get("status") in ("review","stopped")], ["review","stopped"])
        frames = [e for e in events if e["type"] == "frame"]
        self.assertNotEqual(frames[0]["round"], frames[1]["round"])
        self.assertTrue(frames[0]["frame"]["clues"][0]["enabled"])
        self.assertEqual(frames[0]["result"]["estimate"]["value"], 200)
        self.assertEqual(next(e["settlement"]["value"] for e in events if e["type"] == "settled"), 200)

    def test_http_feed_is_read_only_and_only_live_view_can_be_embedded(self):
        class QuietHandler(Handler):
            def log_message(self, *_):
                pass

        with LoopbackServer(("127.0.0.1", 0), QuietHandler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as client:
                    client.request("GET", "/api/live-feed")
                    self.assertEqual(json.load(client.getresponse())["status"], "idle")
                    server.live_feed = LiveFeed(feed_config())
                    start_round(server.live_feed)
                    publish_clue(server.live_feed, "局一", "完整图")
                    client.request("GET", "/api/live-feed?probe=1")
                    probe = json.load(client.getresponse())
                    self.assertNotIn("frames", probe)
                    self.assertEqual(probe["build"], server_module.BACKEND_BUILD)
                    client.request("GET", "/api/live-feed")
                    snap = json.load(client.getresponse())
                    self.assertEqual(snap["results"]["0"]["estimate"]["value"], 100)
                    client.request("GET", f"/api/live-feed?run={snap['run']}&after={snap['seq']}")
                    self.assertFalse(json.load(client.getresponse())["changed"])
                    for path, policy in (("/", "'none'"), ("/?view=live", "'self'")):
                        client.request("GET", path)
                        response = client.getresponse()
                        self.assertIn("frame-ancestors " + policy, response.headers["Content-Security-Policy"])
                        response.read()
            finally:
                server.shutdown()
                thread.join(3)

    def test_reuse_preserves_legacy_server_and_reuses_its_live_successor(self):
        instance = b"this-workbench"

        class QuietHandler(Handler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path.startswith("/api/live-feed"):
                    self.json_reply({"error":"missing"}, 404)
                else:
                    super().do_GET()

        for _ in range(20):
            old = LoopbackServer(("127.0.0.1", 0), QuietHandler)
            port = old.server_port
            try:
                if port < 65535:
                    with socket.socket() as probe:
                        probe.bind(("127.0.0.1", port + 1))
                    break
            except OSError:
                pass
            old.server_close()
        else:
            self.skipTest("无法分配相邻的本机测试端口")
        old.instance_id = instance
        thread = Thread(target=old.serve_forever, daemon=True)
        thread.start()
        state = Path("test-unused-feed-session.json")
        try:
            with self.assertRaises(OSError):
                bind_workspace(port, state, b"another-workbench", True)
            new, adjacent = bind_workspace(port, state, instance, True)
            self.assertEqual(adjacent, port + 1)
            self.assertIsNotNone(new)
            new.instance_id = instance
            new_thread = Thread(target=new.serve_forever, daemon=True)
            new_thread.start()
            try:
                self.assertEqual(bind_workspace(port, state, instance, True), (None, adjacent))
                old.shutdown()
                old.server_close()
                self.assertEqual(bind_workspace(port, state, instance, True), (None, adjacent))
            finally:
                new.shutdown()
                new.server_close()
                new_thread.join(3)
        finally:
            old.shutdown()
            old.server_close()
            thread.join(3)

    def test_concurrent_launcher_rechecks_instance_before_rejecting_port(self):
        with (patch.object(server_module, "LoopbackServer", side_effect=OSError("bound")),
              patch.object(server_module, "running_workspace", side_effect=[False, True]),
              patch.object(server_module, "can_reuse_backend", return_value=True),
              patch.object(server_module, "sleep")):
            self.assertEqual(bind_workspace(12345, Path("state.json"), b"workspace", True), (None, 12345))

    def test_old_feed_or_old_build_does_not_reuse_stale_python(self):
        class PreviousFeed(Handler):
            def do_GET(self):
                self.json_reply(self.server.payload)

            def log_message(self, *_):
                pass

        with LoopbackServer(("127.0.0.1", 0), PreviousFeed) as server:
            server.payload = {"run": None, "seq": 0, "status": "idle", "changed": False}
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertFalse(server_module.can_reuse_backend(server.server_port))
                server.payload["build"] = "outdated"
                self.assertFalse(server_module.can_reuse_backend(server.server_port))
                server.payload.update(run="existing-game",status="live")
                self.assertFalse(server_module.can_reuse_backend(server.server_port))
                server.payload["status"] = "stopped"
                self.assertFalse(server_module.can_reuse_backend(server.server_port))
                server.payload["build"] = server_module.BACKEND_BUILD
                self.assertTrue(server_module.can_reuse_backend(server.server_port))
            finally:
                server.shutdown()
                thread.join(3)

    def test_updated_workbench_follows_only_the_existing_capture(self):
        class Quiet(Handler):
            def log_message(self, *_):
                pass

        with LoopbackServer(("127.0.0.1",0), Quiet) as original:
            original.instance_id = b"workspace"
            feed = original.live_feed = LiveFeed(feed_config())
            start_round(feed)
            publish_clue(feed,"局一","第一帧")
            thread = Thread(target=original.serve_forever,daemon=True)
            thread.start()
            try:
                peer = server_module.RunningCapture(original.server_port,b"workspace",feed.run)
                first = peer.poll("",0)
                self.assertEqual(first["frames"][0]["id"],"第一帧")
                publish_clue(feed,"局一","下一帧")
                self.assertEqual([f["id"] for f in peer.poll(feed.run,first["seq"])["frames"]],["下一帧"])
                with self.assertRaisesRegex(ValueError,"切换"):
                    peer.send_ability(None,{"run":"other"})
                original.instance_id = b"another-workspace"
                self.assertIsNone(peer.poll("",0,probe=True)["run"])
                original.instance_id = b"workspace"
                original.live_feed = LiveFeed(feed_config())
                self.assertIsNone(peer.poll("",0,probe=True)["run"])
            finally:
                original.shutdown()
                thread.join(3)

    def test_two_older_instances_and_reuse_after_older_ports_close(self):
        fresh = Mock()
        with (patch.object(server_module, "LoopbackServer", side_effect=[OSError(), OSError(), fresh]),
              patch.object(server_module, "running_workspace", side_effect=[True, True]),
              patch.object(server_module, "port_in_use", return_value=False),
              patch.object(server_module, "can_reuse_backend", return_value=False)):
            self.assertEqual(bind_workspace(18768, Path("state.json"), b"workspace", True), (fresh, 18770))
        with (patch.object(server_module, "LoopbackServer", return_value=fresh),
              patch.object(server_module, "port_in_use", side_effect=[False, True]),
              patch.object(server_module, "running_workspace", return_value=True),
              patch.object(server_module, "can_reuse_backend", return_value=True)):
            self.assertEqual(bind_workspace(18768, Path("state.json"), b"workspace", True), (None, 18770))
            fresh.server_close.assert_called_once_with()
