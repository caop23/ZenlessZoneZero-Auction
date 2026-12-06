"""Read-only timing and holdout comparison on the verified native replay library."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
from time import perf_counter
from zlib import decompress

from auction import valuation
from auction.valuation_samples import SETTLEMENTS, sample_identity, video_match_key


def archive_cases(path):
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for meta, data, catalog in db.execute("""
            SELECT meta, replays.data, catalogs.data FROM replays
            JOIN catalogs ON replays.catalog = catalogs.digest ORDER BY replays.rowid
        """):
            stored = json.loads(meta)
            source = stored["source"]
            replay = json.loads(decompress(data))["payload"]["replay"]
            replay["videoMatch"] = video_match_key(source)
            key = sample_identity(replay["videoMatch"])
            calibration = stored.get("valuation_sample")
            adopted = ({(grade, area): prices for grade, area, prices in calibration["groups"]}
                       if calibration else None)
            reference = adopted or SETTLEMENTS.get(key)
            settlement = replay.get("settlement") or {}
            actual = settlement.get("value")
            if reference is not None:
                actual = sum(sum(prices) for prices in reference.values())
            if actual is None:
                continue
            replay["catalog"] = json.loads(decompress(catalog))
            yield source, replay, actual, key, adopted


def pre_settlement_indices(replay):
    settlement = replay.get("settlement") or {}
    time = settlement.get("time")
    for index, frame in enumerate(replay["frames"]):
        if (settlement.get("frame_id") and settlement["frame_id"] == frame.get("id")) or (
                time is not None and frame.get("time", 0) >= time):
            break
        yield index, frame


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--library", type=Path, default=Path(".runtime/auction-lab-library.sqlite3"))
    cli.add_argument("--proof", action="store_true", help="同时测量硬上下界搜索")
    cli.add_argument("--seconds", type=float, default=2, help="每端硬界的搜索秒数")
    cli.add_argument("--repeat", type=int, default=1)
    args = cli.parse_args()
    if args.repeat < 1 or args.seconds <= 0:
        cli.error("重复次数和搜索时限须为正")
    cases = list(archive_cases(args.library))
    archive_samples = {key: adopted for _, _, _, key, adopted in cases if adopted}
    durations = []
    for source, replay, actual, _, _ in cases:
        for index, frame in pre_settlement_indices(replay):
            samples = []
            for _ in range(args.repeat):
                start = perf_counter()
                result = valuation.solve_frame(replay, index, args.seconds, proof=args.proof,
                                               additional_samples=archive_samples)
                samples.append(perf_counter() - start)
            estimate = result["estimate"]
            center = estimate.get("value")
            low, high = estimate.get("low"), estimate.get("high")
            row = {"录屏": source["name"], "局": source["match"], "秒": frame["time"],
                   "先验局数": estimate.get("prior_rounds"), "估价状态": estimate["status"],
                   "估价": center, "情景范围": [low, high], "结算": actual,
                   "相对偏差": round((center-actual)/actual, 4) if center is not None and actual else None,
                   "中位耗时秒": round(median(samples), 4), "最慢耗时秒": round(max(samples), 4)}
            if args.proof:
                row["硬界"] = [result[key]["outer"] for key in ("lower", "upper")]
                row["硬界状态"] = [result[key]["status"] for key in ("lower", "upper")]
                row["摆放变量"] = result["placements"]
            durations.extend(samples)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    if not durations:
        cli.error("此对局库中没有可与结算比较的已确认时间轴")
    print(json.dumps({"调用": len(durations), "中位耗时秒": round(median(durations), 4),
                      "最慢耗时秒": round(max(durations), 4)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
