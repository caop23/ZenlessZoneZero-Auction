"""Loopback-only application server. Videos remain in the browser."""

import argparse
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Timer
from time import sleep
from urllib.parse import urlsplit
import webbrowser

from PIL import UnidentifiedImageError

from . import capture, catalog_walk, item_art, solver, valuation, vision
from .replay_library import ReplayLibrary
from .valuation_samples import verified_sample


ROOT = Path(__file__).resolve().parents[1]
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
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
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: blob:; media-src blob:; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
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
            if path == "/api/catalog-progress":
                return self.json_reply({"message":type(self).wheel_status})
            if path == "/api/last-catalog-scan":
                stored = self.server.session_file.with_name("auction-lab-last-catalog.json")
                return self.json_reply(read_json(stored) if stored.exists() else None)
            if path == "/api/session":
                return self.json_reply(read_json(self.server.session_file) if self.server.session_file.exists() else None)
            if path == "/api/library":
                return self.json_reply(self.server.library.list())
            if path.startswith("/api/library/"):
                record = self.server.library.get(path.removeprefix("/api/library/"))
                if record is not None:
                    return self.json_reply(record)
                return self.json_reply({"error": "未找到这场对局"}, 404)
            return self.json_reply({"error": "未找到页面"}, 404)
        except sqlite3.Error:
            return self.json_reply({"error": "无法读取本机对局库"}, 500)
        except (ValueError, OSError) as error:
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
        except (KeyError, IndexError, ValueError, TypeError, ArithmeticError, OSError, UnidentifiedImageError) as error:
            self.json_reply({"error": str(error)}, 400)

    def dispatch(self, path, data):
        if path == "/api/art-match":
            return item_art.match_art(data)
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
        if path in {"/api/solve", "/api/inspect"}:
            replay = validate_replay(data["replay"])
            index = int(data["index"])
            if index < -1 or index >= len(replay["frames"]):
                raise ValueError("定帧索引不存在")
            seconds = max(0.05, min(20, float(data.get("seconds", 2))))
            if path == "/api/inspect":
                if data.get("mode") == "preview":
                    return solver.preview_cell(replay, index, int(data["row"]), int(data["col"]))
                return solver.inspect_cell(replay, index, int(data["row"]), int(data["col"]), seconds)
            mode = data.get("mode", "proof")
            if mode not in ("reference", "proof"):
                raise ValueError("未知计算模式")
            archive_samples = self.server.library.valuation_samples()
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
    if args.reuse and args.port and running_workspace(args.port, state, instance_id):
        url = f"http://127.0.0.1:{args.port}/"
        print(f"拍卖回放实验台已运行 {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return
    try:
        server = LoopbackServer(("127.0.0.1", args.port), Handler)
    except OSError as error:
        cli.exit(1, f"无法在 127.0.0.1:{args.port} 启动实验台：{error}\n")
    server.instance_id = instance_id
    server.session_file = state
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
