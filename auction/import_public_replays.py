"""Import the bundled UID-masked games without overwriting local edits."""
import argparse
import base64
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZipFile

from .replay_library import ReplayLibrary, encode


def read_record(path, digest):
    with path.open("rb") as stream:
        if stream.read(48).startswith(b"version https://git-lfs.github.com/spec/v1"):
            raise ValueError(f"{path.name} 尚未下载。请在仓库目录执行 git lfs pull。")
        stream.seek(0)
        hasher = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        if hasher.hexdigest() != digest:
            raise ValueError(f"文件校验失败：{path.name}")
        with ZipFile(stream) as archive:
            @lru_cache(maxsize=None)
            def picture(key):
                if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
                    raise ValueError("无效的图片标识")
                raw = archive.read(f"images/{key}.jpg")
                if sha256(raw).hexdigest() != key:
                    raise ValueError("对局图片校验失败")
                return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")

            def restore(obj):
                return picture(obj["$jpeg"]) if set(obj) == {"$jpeg"} else obj

            return json.loads(archive.read("record.json"), object_hook=restore)


def import_games(data, database):
    library = ReplayLibrary(database)
    existing = {row["id"] for row in library.list()}
    catalog = json.loads((data / "auction-catalog.json").read_bytes())
    folder = data / "replays"
    index = json.loads((folder / "index.json").read_bytes())
    created = 0
    for entry in index:
        key = entry["id"]
        if not re.fullmatch("[a-f0-9]{24}", key):
            raise ValueError("无效的对局标识")
        if key in existing:
            continue
        record = read_record(folder / f"{key}.zip", entry["sha256"])
        source = record["source"]
        identity = [source[k] for k in ("name", "bytes", "modified", "match")]
        if sha256(encode(identity)).hexdigest()[:24] != key:
            raise ValueError(f"对局编号不符：{key}")
        record["payload"]["replay"]["catalog"] = catalog
        saved = library.save(source, record["payload"], record["drafts"], record["report"])
        created += int(saved["created"])
    return created, len(index) - created


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=root / ".runtime/auction-lab-library.sqlite3")
    args = parser.parse_args()
    imported, skipped = import_games(root / "data", args.database)
    print(f"已导入 {imported} 局，已存在 {skipped} 局。")
