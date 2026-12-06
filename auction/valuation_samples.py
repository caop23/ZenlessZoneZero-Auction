"""Price observations from completed 富豪场 replays."""

from collections import defaultdict
from hashlib import sha256

from . import solver

# Keys hash the replay's videoMatch field to exclude its own settlement from
# a replay estimate. Each row holds a quality, occupied area and price list.
SETTLEMENTS = {
    "6b809b24f553f23ace7f1f9c": {
        ("A", 1): (20500, 22500, 25000, 32000, 100000),
        ("A", 4): (44500, 300000),
        ("B", 1): (2500,),
        ("B", 4): (55000,),
        ("C", 1): (500, 500),
        ("C", 2): (500, 16800),
        ("C", 4): (600, 700),
        ("C", 6): (500,),
        ("S", 1): (45000, 105000, 175000, 180000),
        ("S", 2): (85000, 190000, 274000, 360000),
        ("S", 6): (50000, 50000, 94000),
        ("S", 9): (900000,),
        ("S", 12): (980000,),
        ("Z", 2): (200000, 200000),
    },
    "c5e19c60e9ee444b439a9c84": {
        ("A", 1): (44500,),
        ("A", 2): (33500, 39000, 39000, 156000, 180000, 340000),
        ("A", 4): (27500,),
        ("A", 6): (20500, 33500, 172000, 172000),
        ("B", 1): (1350, 1550, 1950),
        ("B", 2): (1550, 1750),
        ("B", 4): (2050,),
        ("B", 6): (3500,),
        ("C", 1): (300, 500, 500, 700, 1150),
        ("C", 2): (500, 700),
        ("C", 4): (600, 700),
        ("S", 1): (400000, 400000),
        ("S", 2): (50000, 280000, 300000),
        ("S", 6): (140000, 155000, 170000),
        ("S", 12): (1050000,),
    },
    "0606328bb87dddd2034d0a21": {
        ("A", 2): (33500, 36000, 39000),
        ("A", 4): (27500, 470000),
        ("A", 6): (55000, 55000, 156000, 156000, 172000),
        ("A", 9): (48000,),
        ("B", 1): (1650, 17750),
        ("B", 2): (1650, 17750, 17750),
        ("B", 6): (55000,),
        ("B", 9): (2250,),
        ("C", 1): (600,),
        ("C", 2): (400,),
        ("S", 1): (175000, 400000, 400000),
        ("S", 2): (80000,),
        ("S", 4): (125000,),
        ("S", 6): (50000, 620000, 980000),
        ("S", 12): (1600000,),
    },
    "592b44d8545331fa8906e105": {
        ("A", 1): (27500, 28000, 320000, 320000),
        ("A", 2): (33500, 70000, 340000, 410000, 410000, 410000, 420000),
        ("A", 4): (32000,),
        ("A", 6): (20500, 138000, 300000),
        ("A", 9): (29000,),
        ("B", 1): (2500, 2500, 17750),
        ("B", 2): (1950,),
        ("C", 1): (600,),
        ("C", 2): (3500,),
        ("C", 9): (300,),
        ("S", 1): (55000, 185000, 185000),
        ("S", 2): (70000, 386000, 460000, 500000, 550000),
        ("S", 4): (110000,),
        ("S", 6): (1200000,),
        ("Z", 1): (850000, 1500000),
    },
}


def sample_identity(video_match):
    return sha256(str(video_match).encode()).hexdigest()[:24]


def video_match_key(source):
    return "|".join(str(source[key]) for key in ("name", "bytes", "modified", "match"))


def verified_sample(replay):
    """Read a complete, explicitly adopted settlement board from one frame."""
    settlement = replay.get("settlement")
    if not isinstance(settlement, dict) or settlement.get("use_for_prior") is not True:
        return None
    if replay.get("demo"):
        raise ValueError("演示回放不能加入富豪场实录样本")
    value = solver.nonnegative_int(settlement["value"])
    settings = replay.get("settings", {})
    rows, cols = solver.board_dimensions(settings)
    if (rows, cols) != (10, 12):
        raise ValueError("富豪场结算样本需要 10×12 棋盘")
    frame_id = settlement.get("frame_id")
    corresponding = [frame for frame in replay["frames"] if frame_id and frame.get("id") == frame_id]
    if len(corresponding) != 1:
        raise ValueError("样本需要一个完整的已确认结算定帧")
    marks, _ = solver.load_state(corresponding, 0)
    if not marks:
        raise ValueError("结算定帧须包含已绑定图鉴的全盘藏品")
    catalog = solver.available_catalog(replay, {})
    occupied = set()
    prices = defaultdict(list)
    total = 0
    for (r, c), mark in marks.items():
        item = catalog.get(mark.get("item_id"))
        if item is None or not solver.fits_mark(item, mark):
            raise ValueError(f"结算 R{r} C{c} 需要绑定吻合的图鉴条目")
        if not solver.fits_position(item, (r, c), {}, rows, cols):
            raise ValueError(f"结算 R{r} C{c} 的藏品超出棋盘")
        cells = {(r+dr, c+dc) for dr, dc in item["cells"]}
        if occupied.intersection(cells):
            raise ValueError("结算定帧中有重叠藏品")
        occupied.update(cells)
        prices[item["rarity"], item["area"]].append(item["value"])
        total += item["value"]
    extent = max((r-1)*cols+c for r, c in occupied)
    if extent != len(occupied):
        raise ValueError("结算盘面在占用前缀中有空格，请核对藏品是否齐全")
    if total != value:
        raise ValueError(f"结算盘面合计 {total:,}，与确认结算值 {value:,} 不符")
    return prices
