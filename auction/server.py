"""Loopback-only application server. Videos remain in the browser."""

import argparse
import base64
from bisect import bisect_right
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread, Timer
from time import sleep
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4
import webbrowser

from PIL import UnidentifiedImageError

from . import capture, catalog_walk, item_art, solver, valuation, vision, ye_skill
from .replay_library import ReplayLibrary
from .valuation_samples import verified_sample


ROOT = Path(__file__).resolve().parents[1]
# Freeze the Python source revision once, while this interpreter is loading it.
# The browser assets are read at request time and do not require a new server.
BACKEND_BUILD = sha256(b"".join(sha256(path.read_bytes()).digest()
                                for path in sorted((ROOT / "auction").glob("*.py")))).hexdigest()
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/board-source.js": ("board-source.js", "text/javascript"),
          "/live-follow.js": ("live-follow.js", "text/javascript"),
          "/calibration.js": ("calibration.js", "text/javascript"),
          "/frame-picker.js": ("frame-picker.js", "text/javascript"),
          "/styles.css": ("styles.css", "text/css")}
for name in ("tactical", "industrial", "jewelry", "media", "memorabilia", "apparel"):
    asset = f"icons/{name}.png"
    ASSETS[f"/{asset}"] = (asset, "image/png")
MAX_BODY = 96 * 1024 * 1024
CAPTURE_LOCK = Lock()
SAVE_LOCK = Lock()
WHEEL_STOP = Event()
LIVE_LOCK = Lock()


class LoopbackServer(ThreadingHTTPServer):
    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with SAVE_LOCK:
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False, mode="w", encoding="utf-8") as file:
                temporary = Path(file.name)
                json.dump(value, file, ensure_ascii=False, separators=(",", ":"))
            temporary.replace(path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()


def validate_replay(replay):
    if not isinstance(replay, dict) or not isinstance(replay.get("catalog"), list) or not isinstance(replay.get("frames"), list):
        raise ValueError("回放文件须包含 catalog 和 frames 列表")
    if not isinstance(replay.get("settings", {}), dict):
        raise ValueError("settings 须为对象")
    if len(replay["frames"]) > 300 or len(replay["catalog"]) > 5000:
        raise ValueError("单局至多支持 300 个定帧和 5,000 条图鉴记录")
    return replay


def inspection_replay(replay, index):
    """A verified settlement can constrain inspections from its frame onward."""
    settlement = replay.get("settlement")
    actual = settlement.get("value") if isinstance(settlement, dict) else None
    if type(actual) is not int or actual < 0 or index < 0:
        return replay
    frames = replay["frames"]
    end_id, end_time = settlement.get("frame_id"), settlement.get("time")
    for i, frame in enumerate(frames[:index + 1]):
        at_time = (not end_id and isinstance(end_time, (float, int)) and
                   isinstance(frame.get("time"), (float, int)) and frame["time"] >= end_time)
        at_settlement = frame.get("id") == end_id if end_id else frame.get("phase") == "settlement" or at_time
        if at_settlement:
            total = {"kind": "value", "value": actual, "text": "已确认的结算盲盒价值"}
            return {**replay, "frames": [*frames[:i], {**frame, "clues": [*frame.get("clues", []), total]},
                                        *frames[i + 1:]]}
    return replay


@lru_cache(maxsize=1)
def _load_live_draft(path, revision, library):
    from .review_draft import refresh
    payload = read_json(path)
    replay = payload.get("replay") or {}
    if replay.get("catalog") and replay.get("frames") and replay.get("boardEvidenceVersion",0)<2:
        try:
            return refresh(review_outlines(payload),library.reference_samples())
        except (KeyError,ValueError,TypeError,OSError):
            # Older drafts may include screenshots or edits unsuitable for
            # reanalysis. They must still open with their original evidence.
            original = read_json(path)
            original["replay"]["frames"][-1].setdefault("warnings",[]).append("部分历史画面无法复核，已载入原草稿。")
            return original
    return review_outlines(payload)


def review_outlines(payload):
    reader = ye_skill.SavedSkillReview()
    from .archive_outline import OutlineEvidence
    legacy = OutlineEvidence() if payload["replay"].get("boardEvidenceVersion",0)<2 else None
    for frame in payload["replay"]["frames"]:
        if legacy and frame.get("boardLayout"):
            try:
                picture = vision.decode_image(frame.get("image"))
            except (OSError,ValueError):
                picture = None
            legacy.observe(frame,picture)
        rules = reader.observe(frame,payload.get("profile",{}))
        if rules:
            frame["clues"] = [*frame.get("clues",()),*rules]
            frame["analysisChanged"] = True
    return payload


def latest_live_board(folder, library):
    latest = max(folder.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, default=None)
    archived = max((row for row in library.list() if row["source"]["name"].startswith("实时采集 · ")),
                   key=lambda row: row["source"]["modified"], default=None)
    if archived and (latest is None or archived["source"]["name"].endswith(" · " + latest.stem.rsplit("-", 1)[-1][:8]) or
                     archived["source"]["modified"] >= latest.stat().st_mtime * 1000):
        return {"archiveId": archived["id"]}
    return _load_live_draft(latest,latest.stat().st_mtime_ns,library) if latest else None


class LiveFeed:
    """A per-capture, in-memory view. Browsers independently advance their cursors."""

    def __init__(self, config):
        self.run = uuid4().hex
        self.config = {key: config[key] for key in ("replay", "profile", "templates")}
        self.lock = Lock()
        self.seq = self.began = 1
        self.round = self.archive = self.settlement = None
        self.status, self.message, self.title = "waiting", "正在启动采集", "实时对局"
        self.frames, self.frame_seqs, self.results = [], [], {}
        self.ye_skill = None
        self.capture = None
        self.replies = {}

    def publish(self, event):
        kind = event["type"]
        with self.lock:
            if kind == "capture":
                self.capture = {key:event[key] for key in ("samples", "available", "phase")}
                return
            if kind == "round":
                self.round, self.title = event["round"], event["title"]
                self.began = self.seq + 1
                self.frames, self.frame_seqs, self.results = [], [], {}
                self.archive = self.settlement = None
                self.ye_skill = event.get("yeSkill")
                self.status, self.message = "waiting", "等待本局线索"
            elif kind == "ability_reply":
                item = self.replies.get(event.get("request"))
                if item:
                    item[1].update(event)
                    item[0].set()
                return
            elif kind == "ye_skill":
                if event["round"] != self.round or self.ye_skill == event["yeSkill"]:
                    return
                self.ye_skill = event["yeSkill"]
            elif kind in ("frame", "settled"):
                if event["round"] != self.round:
                    return
                index = len(self.frames)
                self.frames.append(event["frame"])
                if "yeSkill" in event["frame"]:
                    self.ye_skill = event["frame"]["yeSkill"]
                self.frame_seqs.append(self.seq + 1)
                changed = event["frame"].get("analysisChanged") is not False
                if changed and event.get("result") is not None:
                    self.results[index] = event["result"]
                if kind == "settled":
                    self.archive, self.settlement = event["archiveId"], event["settlement"]
                    self.status, self.message = "settled", "已确认结算，等待下一局"
                elif changed:
                    self.status, self.message = "live", "已同步最新线索"
            elif kind == "status":
                status = event.get("status", self.status)
                if self.status == "stopped" or (status, event["message"]) == (self.status, self.message):
                    return
                self.status, self.message = status, event["message"]
                if status in ("stopped","review"):
                    for ready, result in self.replies.values():
                        if not ready.is_set():
                            result["error"] = "采集已结束或正在结算，请核对当前对局。"
                            ready.set()
            else:
                return
            self.seq += 1

    def consume(self, stream):
        try:
            with stream:
                for line in stream:
                    self.publish(json.loads(line))
        except (ValueError, KeyError, OSError):
            self.publish({"type":"status", "status":"stopped", "message":"实时连接已断开"})
        finally:
            self.publish({"type":"status", "status":"stopped", "message":"采集已停止"})

    def poll(self, run, after, *, probe=False):
        with self.lock:
            full = run != self.run or after <= 0 or after > self.seq
            changed = full or after != self.seq
            view = {"run": self.run, "seq": self.seq, "round": self.round, "status": self.status, "changed": changed}
            if self.capture is not None:
                view["capture"] = dict(self.capture)
            if changed and not probe:
                reset = full or after < self.began
                start = 0 if reset else bisect_right(self.frame_seqs, after)
                view.update({"reset": reset, "from": start, "frames": self.frames[start:],
                             "yeSkill": self.ye_skill,
                             "results": {i: result for i, result in self.results.items() if i >= start},
                             "title": self.title, "settlement": self.settlement, "archiveId": self.archive,
                             "message": self.message})
                if full:
                    view["config"] = self.config
            return view

    def send_ability(self, process, data):
        request = uuid4().hex
        ready, reply = Event(), {}
        with self.lock:
            if (self.status not in ("waiting","live") or not self.round or
                    self.run != data.get("run") or self.round != data.get("round")):
                raise ValueError("当前对局已经切换或结束，请刷新实时棋盘。")
            self.replies[request] = (ready,reply)
            try:
                wire = {**data, "type":"ye_skill", "request":request}
                process.stdin.write((json.dumps(wire,ensure_ascii=False)+"\n").encode("utf8"))
                process.stdin.flush()
            except (OSError, ValueError):
                self.replies.pop(request,None)
                raise ValueError("实时采集进程已关闭") from None
        try:
            if not ready.wait(7):
                raise ValueError("采集端尚未确认，请查看最新状态后重试。")
            if "error" in reply:
                raise ValueError(reply["error"])
            return {"ok":True,"yeSkill":reply["yeSkill"]}
        finally:
            with self.lock:
                self.replies.pop(request,None)


class RunningCapture:
    """Keep the existing overlay as capture owner while this process serves current solvers."""
    def __init__(self, port, instance, run):
        self.port, self.instance, self.run = port, instance, run
        self.review_lock = Lock()
        self.review_round = None
        self.review_rules = []
        self.profile = {}

    def request(self, path, data=None):
        with closing(HTTPConnection("127.0.0.1",self.port,timeout=10)) as client:
            try:
                client.request("GET","/api/instance")
            except ConnectionRefusedError:
                return None
            with client.getresponse() as response:
                if response.status != 200 or response.read(129) != self.instance:
                    return None
            body = json.dumps(data).encode() if data is not None else None
            client.request("POST" if body else "GET",path,body,{"Content-Type":"application/json"})
            with client.getresponse() as response:
                result = json.load(response)
                if response.status != 200:
                    raise ValueError(result.get("error","读取已有采集失败"))
                return result

    def poll(self, run, after, *, probe=False):
        query = urlencode({"run":run,"after":after,"probe":int(probe)})
        result = self.request("/api/live-feed?"+query)
        if result and result.get("run") == self.run:
            if result.get("frames") and not probe:
                with self.review_lock:
                    start = result["from"]
                    if result.get("config"):
                        self.profile = result["config"]["profile"]
                    if self.review_round != result["round"] or start > len(self.review_rules) or not self.profile:
                        if start or not self.profile:
                            result = self.request("/api/live-feed")
                            if not result or result.get("run")!=self.run:
                                return {"run":None,"round":None,"seq":0,"status":"idle","changed":False}
                            self.profile = result["config"]["profile"]
                            start = 0
                        self.review_round = result["round"]
                        self.review_reader = ye_skill.SavedSkillReview()
                        self.review_rules = []
                    for index,frame in enumerate(result["frames"],start):
                        if index == len(self.review_rules):
                            self.review_rules.append(self.review_reader.observe(frame,self.profile))
                        rules = self.review_rules[index]
                        if rules:
                            frame["clues"] = [*frame.get("clues",()),*rules]
                            frame["analysisChanged"] = True
            return result
        return {"run":None,"round":None,"seq":0,"status":"idle","changed":False}

    def send_ability(self, process, data):
        if data.get("run") != self.run:
            raise ValueError("这次采集已经切换，请刷新棋盘。")
        answer = self.request("/api/live-ability",data)
        if answer is None:
            raise ValueError("原采集窗口已经关闭。")
        return answer


class Handler(BaseHTTPRequestHandler):
    wheel_status = ""

    def is_local_origin(self):
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        return self.headers.get("Host") == host and (origin is None or origin == f"http://{host}")

    def reply(self, body, media="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", f"{media}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        url = urlsplit(self.path)
        frame_origin = "'self'" if url.path == "/" and parse_qs(url.query).get("view") == ["live"] else "'none'"
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: blob:; media-src blob:; "
                         f"style-src 'self' 'unsafe-inline'; frame-ancestors {frame_origin}")
        self.end_headers()
        self.wfile.write(body)

    def json_reply(self, data, status=200):
        self.reply(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"), status=status)

    def do_GET(self):
        if not self.is_local_origin():
            return self.json_reply({"error": "仅接受本机请求"}, 403)
        path = urlsplit(self.path).path
        try:
            if path in ASSETS:
                name, media = ASSETS[path]
                return self.reply((ROOT / "ui" / name).read_bytes(), media)
            if path == "/api/instance":
                return self.reply(self.server.instance_id, "text/plain")
            if path == "/api/config":
                return self.json_reply(read_json(ROOT / "profile.json"))
            if path == "/api/clue-templates":
                return self.json_reply(vision.CLUE_TERMS)
            if path == "/api/demo":
                return self.json_reply(read_json(ROOT / "examples" / "demo.json"))
            if path == "/api/windows":
                return self.json_reply(capture.list_windows())
            if path == "/api/live-feed":
                params = parse_qs(urlsplit(self.path).query)
                after = int(params.get("after", ["0"])[0])
                feed = getattr(self.server, "live_feed", None)
                probe = params.get("probe") == ["1"]
                view = feed.poll(params.get("run", [""])[0], after, probe=probe) if feed else {
                    "run":None, "seq":0, "round":None, "status":"idle", "changed":False}
                if probe:
                    view["build"] = BACKEND_BUILD
                    view["sharedCapture"] = isinstance(feed,RunningCapture)
                    view["qualityOrigins"] = True
                return self.json_reply(view)
            if path == "/api/catalog-progress":
                return self.json_reply({"message":type(self).wheel_status})
            if path == "/api/live-event-evidence":
                feed = getattr(self.server, "live_feed", None)
                current = feed.poll("", 0, probe=True).get("round") if feed else None
                wanted = parse_qs(urlsplit(self.path).query).get("round", [""])[0]
                if not current or current != wanted or Path(current).name != current:
                    return self.json_reply({"error": "这局采集已经切换。"}, 409)
                draft = self.server.session_file.parent / "live" / (current + ".json")
                evidence = read_json(draft).get("replay", {}).get("eventEvidence") if draft.is_file() else None
                return self.json_reply({"round": current, "eventEvidence": evidence})
            if path == "/api/last-catalog-scan":
                stored = self.server.session_file.with_name("auction-lab-last-catalog.json")
                return self.json_reply(read_json(stored) if stored.exists() else None)
            if path == "/api/latest-live-board":
                board = latest_live_board(self.server.session_file.parent / "live", self.server.library)
                if board is None:
                    return self.json_reply({"error": "还没有实时采集的线索帧。也可以直接打开一局归档。"}, 404)
                return self.json_reply(board)
            if path == "/api/session":
                if self.server.session_file.exists():
                    return self.json_reply(read_json(self.server.session_file))
                catalog = ROOT / "data" / "auction-catalog.json"
                return self.json_reply({"replay": {"catalog":read_json(catalog), "frames":[], "complete":False}}
                                       if catalog.is_file() else None)
            if path == "/api/library":
                return self.json_reply(self.server.library.list())
            if path.startswith("/api/library/"):
                record = self.server.library.get(path.removeprefix("/api/library/"))
                if record is not None:
                    review_outlines(record["payload"])
                    return self.json_reply(record)
                return self.json_reply({"error": "未找到这场对局"}, 404)
            return self.json_reply({"error": "未找到页面"}, 404)
        except sqlite3.Error:
            return self.json_reply({"error": "无法读取本机对局库"}, 500)
        except (ValueError, OSError, HTTPException) as error:
            return self.json_reply({"error": str(error)}, 400)

    def do_POST(self):
        if not self.is_local_origin():
            return self.json_reply({"error": "仅接受本机请求"}, 403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_BODY or self.headers.get_content_type() != "application/json":
                raise ValueError("请求应为 96 MiB 以下的 JSON")
            data = json.loads(self.rfile.read(size))
            self.json_reply(self.dispatch(urlsplit(self.path).path, data))
        except sqlite3.Error:
            self.json_reply({"error": "无法写入本机对局库"}, 500)
        except (KeyError, IndexError, ValueError, TypeError, ArithmeticError, OSError, HTTPException, UnidentifiedImageError) as error:
            self.json_reply({"error": str(error)}, 400)

    def dispatch(self, path, data):
        if path == "/api/live-ability":
            feed = getattr(self.server,"live_feed",None)
            process = getattr(self.server,"live_process",None)
            if not feed or (not isinstance(feed,RunningCapture) and (not process or process.poll() is not None)):
                raise ValueError("请先开始实时采集。")
            if len(json.dumps(data,ensure_ascii=False)) > 4096:
                raise ValueError("补录内容过长。")
            return feed.send_ability(process,data)
        if path == "/api/live":
            replay = validate_replay(data["replay"])
            if not replay["catalog"]:
                raise ValueError("请先导入或采集本场使用的藏品图鉴")
            if not data["profile"]["clues"].get("stage_cards") or not data["profile"]["clues"].get("enabled"):
                raise ValueError("请在识别配置中启用三阶段卡片，并标定三张卡片的完整外框")
            hwnd = int(data["window"])
            if hwnd not in {w["id"] for w in capture.list_windows()}:
                raise ValueError("所选窗口已关闭，请刷新窗口列表")
            # Start a distinct live round with only the current catalog and rules.
            config = {"window": hwnd, "web_feed": True, "profile": data["profile"], "templates": data.get("templates", {}),
                      "character":data.get("character","auto"),
                      "replay": {k: replay[k] for k in ("catalog", "settings", "complete") if k in replay}}
            if config["character"] not in ("auto","ye_shunguang"):
                raise ValueError("未知角色")
            with LIVE_LOCK:
                feed = getattr(self.server,"live_feed",None)
                if isinstance(feed,RunningCapture) and feed.poll("",0,probe=True)["status"] in ACTIVE_CAPTURE:
                    raise ValueError("已有采集小窗正在运行，可直接打开实时棋盘。")
                previous = getattr(self.server, "live_process", None)
                if previous and previous.poll() is None:
                    raise ValueError("实时估价小窗已经打开，请先结束上一局并关闭小窗")
                if previous and previous.stdin:
                    previous.stdin.close()
                process = subprocess.Popen([sys.executable, "-B", "-m", "auction.live", "--library",
                                            str(self.server.library.path.resolve())], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.server.live_process = process
                feed = self.server.live_feed = LiveFeed(config)
                config["control_run"] = feed.run
                config["capture_progress"] = True
                Thread(target=feed.consume, args=(process.stdout,), daemon=True, name="live-web-feed").start()
                process.stdin.write((json.dumps(config, ensure_ascii=False)+"\n").encode("utf-8"))
                process.stdin.flush()
            return {"started": True, "run":feed.run}
        if path == "/api/art-match":
            return item_art.match_art(data)
        if path == "/api/category-roster":
            from .category_roster import confirmed_clue
            return {"clue":confirmed_clue(validate_replay(data["replay"]),data["index"],data)}
        if path == "/api/library" or path.startswith("/api/library/"):
            payload = data["payload"]
            validate_replay(payload["replay"])
            vision.validate_clue_terms(payload.get("profile", {}).get("clues", {}).get("match_terms"))
            replay_id = path.removeprefix("/api/library/") if path != "/api/library" else None
            return self.server.library.save(data["source"], payload, data.get("drafts", []),
                                            data.get("report"), replay_id, data.get("revision"))
        if path == "/api/session":
            validate_replay(data["replay"])
            vision.validate_clue_terms(data.get("profile", {}).get("clues", {}).get("match_terms"))
            save_json(self.server.session_file, data)
            return {"saved": True}
        if path == "/api/clue-templates":
            sample = data.get("sample", "")
            if not isinstance(sample, str) or len(sample) > 2000:
                raise ValueError("试匹配文字最长 2000 字")
            custom = data.get("terms")
            terms = vision.validate_clue_terms(custom)
            return {"terms": terms, "clues": vision.parse_stage_text(sample, custom)}
        if path == "/api/verify-settlement":
            sample = verified_sample(validate_replay(data["replay"]))
            return {"verified": sample is not None}
        if path == "/api/board-image":
            from .board_image import read_board
            return read_board(vision.decode_image(data["image"]), data["profile"],
                              data.get("templates", {}), data.get("phase", ""), data.get("catalog"))
        if path in {"/api/frame", "/api/catalog"}:
            image = vision.decode_image(data["image"])
            if path == "/api/frame":
                if data.get("board_only"):
                    profile = data["profile"]
                    board_image = vision.normalize(image, profile)
                    marks = vision.scan_board(board_image, profile, data.get("templates", {})) if profile["board"].get("enabled", True) else []
                    return {"phase": "board", "marks": marks, "clues": [], "raw": "", "warnings": []}
                if data.get("ability_record"):
                    return vision.scan_ability_record(image, data["profile"], data["ability_record"])
                return vision.scan_frame(image, data["profile"], data.get("templates", {}))
            return vision.scan_catalog(image, data["profile"])
        if path in {"/api/solve", "/api/inspect", "/api/combinations", "/api/hidden-grade", "/api/distribution"}:
            replay = validate_replay(data["replay"])
            index = int(data["index"])
            if index < -1 or index >= len(replay["frames"]):
                raise ValueError("定帧索引不存在")
            seconds = max(0.05, min(20, float(data.get("seconds", 2))))
            if path == "/api/distribution":
                return valuation.distribution(replay, index, min(seconds, 6.),
                                              additional_samples=self.server.library.reference_samples())
            if path == "/api/hidden-grade":
                from .feasible_warehouse import check_hidden_grade
                return check_hidden_grade(inspection_replay(replay,index), index, data["grade"], seconds)
            if path == "/api/combinations":
                return solver.inspect_combinations(inspection_replay(replay, index), index, data["cells"],
                                                   seconds, min(200, max(1, int(data.get("limit", 40)))),
                                                   data.get("cursor"))
            if path == "/api/inspect":
                replay = inspection_replay(replay, index)
                if data.get("mode") == "preview":
                    return solver.preview_cell(replay, index, int(data["row"]), int(data["col"]))
                return solver.inspect_cell(replay, index, int(data["row"]), int(data["col"]), seconds,
                                           data.get("remaining_ids"), data.get("check_empty", True))
            mode = data.get("mode", "proof")
            if mode not in ("reference", "proof"):
                raise ValueError("未知计算模式")
            archive_samples = self.server.library.reference_samples()
            return valuation.solve_frame(replay, index, seconds, proof=mode == "proof", use_cache=True,
                                         additional_samples=archive_samples)
        if path == "/api/capture":
            return self.capture_request(data)
        if path == "/api/catalog-stop":
            WHEEL_STOP.set()
            return {"stopping":True}
        raise ValueError("未找到操作")

    def capture_request(self, data):
        if not CAPTURE_LOCK.acquire(blocking=False):
            raise ValueError("已有截图任务正在运行")
        try:
            hwnd = int(data["window"])
            profile = data["profile"]
            config = profile["capture"]
            mode = data.get("mode", "image")
            if mode=="wheel_catalog":
                WHEEL_STOP.clear()
                def progress(message):
                    type(self).wheel_status = message
                try:
                    limit = min(450,max(1,int(data.get("limit",400))))
                    result = catalog_walk.run(hwnd,profile,limit,progress,WHEEL_STOP)
                    save_json(self.server.session_file.with_name("auction-lab-last-catalog.json"),result)
                    return result
                finally:
                    progress("")
            if mode not in {"image", "catalog", "test_drag"}:
                raise ValueError("未知的窗口采集操作")
            pages = 2 if mode == "test_drag" else 1
            if mode == "catalog":
                pages = min(30, int(config["pages"]))
                if pages < 2:
                    raise ValueError("按轨迹扫描至少需要 2 页。也可以点击「测试拖动一次」。")
            api = capture.await_window(hwnd, config["delay"])
            images = []
            drags = []
            for page in range(pages):
                image = capture.capture(api, hwnd)
                images.append(image)
                if page == 0 and mode != "image":
                    catalog_image,layout,_ = vision.resolve_catalog(image,profile)
                    motion_profile = {**profile, "reference":catalog_image.size, "catalog":layout}
                if drags:
                    drags[-1]["changed_percent"] = vision.catalog_change(images[-2],image,motion_profile)
                if page + 1 < pages:
                    report = capture.drag(api, hwnd, config["start"], config["end"], profile["reference"],
                                          float(config["duration"]))
                    drags.append(report)
                    sleep(max(0.1, min(6, float(config["settle"]))))
            preview = images[-1] if mode == "test_drag" else images[0]
            screenshot = "data:image/png;base64," + base64.b64encode(vision.png(preview)).decode("ascii")
            if mode != "catalog":
                return {"image": screenshot, "screenshots": len(images), "drags": drags}
            records = []
            warnings = []
            elapsed_ms = 0
            for page, image in enumerate(images, 1):
                scan = vision.scan_catalog(image, profile)
                warnings.extend(scan["warnings"])
                elapsed_ms += scan["elapsed_ms"]
                for row in scan["records"]:
                    row["page"] = page
                    records.append(row)
            return {"image": screenshot, "records": records, "warnings": warnings,
                    "screenshots": len(images), "elapsed_ms": elapsed_ms, "drags": drags}
        finally:
            CAPTURE_LOCK.release()


def running_workspace(port, state, instance_id):
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        try:
            connection.request("GET", "/api/instance")
            with connection.getresponse() as response:
                if response.status == 200:
                    return response.read(len(instance_id) + 1) == instance_id
                if response.status != 404 or not state.is_file():
                    return False

            # An instance started before /api/instance can still serve current assets.
            for name in ("styles.css", "app.js"):
                expected = (ROOT / "ui" / name).read_bytes()
                connection.request("GET", f"/{name}")
                with connection.getresponse() as response:
                    if response.status != 200 or response.read(len(expected) + 1) != expected:
                        return False
            connection.request("GET", "/api/session")
            with connection.getresponse() as response:
                return response.status == 200 and json.load(response) == read_json(state)
        except (HTTPException, OSError, ValueError):
            return False


ACTIVE_CAPTURE = {"waiting","live","review","settled"}


def backend_probe(port):
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("GET", "/api/live-feed?probe=1")
        with connection.getresponse() as response:
            if response.status == 404:
                return {}
            if response.status == 200:
                data = json.loads(response.read(4096))
                if isinstance(data, dict) and {"run", "seq", "status", "changed"} <= data.keys():
                    return data
            raise OSError("已找到工作区，实时查询接口状态异常")


def can_reuse_backend(port):
    return backend_probe(port).get("build") == BACKEND_BUILD


def existing_capture(first_port, server_port, state, instance):
    for port in range(first_port,min(first_port+33,65536)):
        if port == server_port or not port_in_use(port) or not running_workspace(port,state,instance):
            continue
        probe = backend_probe(port)
        if probe.get("run") and probe.get("status") in ACTIVE_CAPTURE and not probe.get("sharedCapture"):
            return RunningCapture(port,instance,probe["run"])


def port_in_use(port):
    # On Windows an HTTP connect to an unused loopback port can take seconds.
    # An exclusive bind answers immediately without opening a listening socket.
    with socket.socket() as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def bind_workspace(port, state, instance_id, reuse):
    """Return a bound server, or the port of a compatible running instance."""
    if not reuse or not port:
        return LoopbackServer(("127.0.0.1", port), Handler), port
    # Binding first avoids probing unused ports, and lets only one simultaneous
    # launcher own the socket. Other launchers can attach once it is ready.
    last = min(port + 32, 65535)
    for candidate in range(port, last + 1):
        try:
            server = LoopbackServer(("127.0.0.1", candidate), Handler)
        except OSError as error:
            present = running_workspace(candidate, state, instance_id)
            if not present:
                sleep(.15)
                present = running_workspace(candidate, state, instance_id)
            if not present:
                raise OSError(f"端口 {candidate} 正由其他服务占用或不可用") from error
            if can_reuse_backend(candidate):
                return None, candidate
            # Leave the legacy instance and its browser/overlay untouched.
            continue
        # A legacy service may have exited while the fixed version is still
        # serving on a later port. Prefer it over creating another writer.
        for successor in range(candidate + 1, last + 1):
            if port_in_use(successor) and running_workspace(successor, state, instance_id) and can_reuse_backend(successor):
                server.server_close()
                return None, successor
        return server, candidate
    raise OSError("指定端口及相邻端口已运行旧版工作台，请通过 --port 指定其他本机端口")


def main(argv=None):
    cli = argparse.ArgumentParser(description="拍卖回放实验台")
    cli.add_argument("--port", type=int, default=8765)
    cli.add_argument("--no-browser", action="store_true")
    cli.add_argument("--reuse", action="store_true", help="打开已在指定端口运行的同一工作区")
    cli.add_argument("--state", type=Path, default=Path(os.environ.get(
        "AUCTION_LAB_STATE", ROOT.parent.parent / "work" / "auction-lab-session.json")))
    args = cli.parse_args(argv)
    state = args.state
    workspace_key = f"{os.path.normcase(ROOT)}\0{os.path.normcase(os.path.abspath(state))}"
    instance_id = sha256(workspace_key.encode("utf-8")).hexdigest().encode("ascii")
    try:
        server, port = bind_workspace(args.port, state, instance_id, args.reuse)
    except (OSError, HTTPException, ValueError) as error:
        cli.exit(1, f"无法在 127.0.0.1:{args.port} 启动实验台：{error}\n")
    if server is None:
        url = f"http://127.0.0.1:{port}/"
        print(f"拍卖回放实验台已运行 {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return
    server.instance_id = instance_id
    server.session_file = state
    if args.reuse and args.port:
        server.live_feed = existing_capture(args.port,server.server_port,state,instance_id)
    server.library = ReplayLibrary(args.state.with_suffix(".sqlite3").with_name(
        args.state.stem.removesuffix("-session") + "-library.sqlite3"))
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"拍卖回放实验台 {url}", flush=True)
    if not args.no_browser:
        Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
