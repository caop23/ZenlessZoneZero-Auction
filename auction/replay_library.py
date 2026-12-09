"""Persistent per-match replay snapshots and a lightweight index."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from zlib import compress, decompress

from .valuation_samples import sample_identity, verified_sample, video_match_key


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


class ReplayLibrary:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS catalogs (
                    digest TEXT PRIMARY KEY, data BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS replays (
                    id TEXT PRIMARY KEY, meta TEXT NOT NULL, data BLOB NOT NULL,
                    catalog TEXT NOT NULL REFERENCES catalogs(digest),
                    revision INTEGER NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def list(self):
        with self.connect() as db:
            rows = [json.loads(meta) for (meta,) in db.execute("SELECT meta FROM replays ORDER BY rowid DESC")]
        for row in rows:
            row.pop("valuation_sample", None)
        return rows

    def valuation_samples(self):
        """Read compact, independently verified calibration rows from the index."""
        with self.connect() as db:
            rows = [json.loads(sample) for (sample,) in db.execute("""
                SELECT json_extract(meta, '$.valuation_sample') FROM replays
                WHERE json_type(meta, '$.valuation_sample') = 'object'
            """)]
        return {row["key"]: {(grade, area): values for grade, area, values in row["groups"]} for row in rows}

    def reference_samples(self):
        """Use the public snapshot for absent matches; local revisions take precedence."""
        path = Path(__file__).resolve().parents[1] / "data/replays/valuation-samples.json"
        if not path.is_file():
            return self.valuation_samples()
        groups = json.loads(path.read_bytes())
        with self.connect() as db:
            for (meta,) in db.execute("SELECT meta FROM replays"):
                entry = json.loads(meta)
                key = sample_identity(video_match_key(entry["source"]))
                sample = entry.get("valuation_sample")
                if sample is None:
                    groups.pop(key, None)
                else:
                    groups[key] = sample["groups"]
        return {key: {(grade, area): values for grade, area, values in rows}
                for key, rows in groups.items()}

    def get(self, replay_id):
        if not re.fullmatch(r"[a-f0-9]{24}", replay_id):
            return None
        with self.connect() as db:
            row = db.execute("""
                SELECT meta, replays.data, catalogs.data, revision FROM replays
                JOIN catalogs ON catalogs.digest = replays.catalog WHERE id = ?
            """, (replay_id,)).fetchone()
        if row is None:
            return None
        meta, data, catalog, revision = row
        record = json.loads(decompress(data))
        record["payload"]["replay"]["catalog"] = json.loads(decompress(catalog))
        return {**record, "meta": json.loads(meta), "revision": revision}

    def save(self, source, payload, drafts, report, replay_id=None, revision=None):
        if not isinstance(source, dict):
            raise ValueError("请提供对局来源")
        source = {key: source[key] for key in ("name", "bytes", "modified", "match") if key in source}
        if (not isinstance(source.get("name"), str) or not 0 < len(source["name"]) <= 512
                or any(type(source.get(key)) is not int or source[key] < 0 for key in ("bytes", "modified", "match"))
                or not 1 <= source["match"] <= 300):
            raise ValueError("录屏来源需要文件名、大小、修改时间和局号")
        if (not isinstance(drafts, list) or len(drafts) > 300
                or any(not isinstance(row, dict) or row.get("match") != source["match"]
                       or not isinstance(row.get("frame"), dict)
                       or not isinstance(row["frame"].get("marks"), list)
                       or not isinstance(row["frame"].get("clues"), list) for row in drafts)):
            raise ValueError("候选定帧必须属于同一局，每局最多 300 条")
        if report is not None and not isinstance(report, dict):
            raise ValueError("扫描统计须为对象")
        identity = [source[key] for key in ("name", "bytes", "modified", "match")]
        key = sha256(encode(identity)).hexdigest()[:24]
        if replay_id is not None and (replay_id != key or type(revision) is not int):
            raise ValueError("对局来源或版本不匹配")
        replay = payload["replay"]
        meta = {"id": key, "title": str(replay.get("title") or source["name"])[:512],
                "source": source, "confirmed": len(replay["frames"]), "candidates": len(drafts)}
        settlement = replay.get("settlement")
        if isinstance(settlement, dict) and type(settlement.get("value")) is int:
            meta["settlement_value"] = settlement["value"]
        try:
            sample = verified_sample(replay)
        except (ValueError, TypeError, KeyError) as error:
            meta["valuation_sample_error"] = str(error)
        else:
            if sample:
                meta["valuation_sample"] = {"key": sample_identity(video_match_key(source)),
                                            "groups": [[grade, area, sorted(prices)]
                                                       for (grade, area), prices in sorted(sample.items())]}
        catalog = encode(replay["catalog"])
        catalog_key = sha256(catalog).hexdigest()
        without_catalog = {name: value for name, value in replay.items() if name != "catalog"}
        data = compress(encode({"source": source, "payload": {**payload, "replay": without_catalog},
                                "drafts": drafts, "report": report}), level=3)
        with self.connect() as db:
            if replay_id is None:
                existing = db.execute("SELECT revision FROM replays WHERE id = ?", (key,)).fetchone()
                if existing is not None:
                    return {"id": key, "revision": existing[0], "created": False}
            db.execute("INSERT OR IGNORE INTO catalogs VALUES (?, ?)", (catalog_key, compress(catalog, level=3)))
            if replay_id is not None:
                updated = db.execute("""
                    UPDATE replays SET meta = ?, data = ?, catalog = ?, revision = revision + 1
                    WHERE id = ? AND revision = ?
                """, (encode(meta).decode(), data, catalog_key, key, revision))
                if not updated.rowcount:
                    raise ValueError("这局已在其他页面更新。请重新打开对局后再保存。")
                db.execute("DELETE FROM catalogs WHERE digest NOT IN (SELECT catalog FROM replays)")
                return {"id": key, "revision": revision + 1,
                        "valuation_sample_error": meta.get("valuation_sample_error")}
            inserted = db.execute("INSERT OR IGNORE INTO replays VALUES (?, ?, ?, ?, 1)",
                                  (key, encode(meta).decode(), data, catalog_key))
            if not inserted.rowcount:
                db.execute("DELETE FROM catalogs WHERE digest NOT IN (SELECT catalog FROM replays)")
            current = db.execute("SELECT revision FROM replays WHERE id = ?", (key,)).fetchone()
            return {"id": key, "revision": current[0], "created": bool(inserted.rowcount)}
