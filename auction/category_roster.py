"""Validate a user's exhaustive list of visible item origins against the replay."""

from uuid import uuid4

from . import live_board, solver, vision


def confirmed_clue(replay, index, action):
    frames = replay["frames"]
    if (type(index) is not int or not 0 <= index < len(frames) or not action.get("frameId")
            or frames[index].get("id") != action["frameId"]):
        raise ValueError("棋盘已切换，请在当前帧重新核对位置。")
    category, targets = action.get("category"), action.get("targets")
    if category not in vision.ALIASES or not isinstance(targets,list):
        raise ValueError("请选择品类并核对其全部物品的起点。")
    marks, clues = solver.load_state(frames,index)
    positions = set()
    for p in targets:
        if (not isinstance(p,list) or len(p) != 2 or any(type(n) is not int for n in p)
                or tuple(p) not in marks or tuple(p) in positions):
            raise ValueError("每件物品须选择一个已显示的左上角。")
        positions.add(tuple(p))
    ids = {row["id"]:row for row in replay["catalog"]}
    for pos, mark in marks.items():
        known = mark.get("category") or ids.get(mark.get("item_id"),{}).get("category")
        if (known == category and pos not in positions or pos in positions and
                (known and known != category or category in mark.get("excluded_categories",[]))):
            raise ValueError(f"R{pos[0]} C{pos[1]} 与已知品类冲突，请重新核对。")
    if any(c.get("kind")=="all" and c.get("where")=={"categories":[category]} and
           c.get("value")==len(positions) and {tuple(p) for p in c.get("targets",[])}==positions for c in clues):
        raise ValueError("这些位置的全揭线索已经采用。")
    clue = {"id":uuid4().hex, "kind":"all", "where":{"categories":[category]}, "enabled":True, "reviewed":True,
            "targets":[list(p) for p in sorted(positions)], "value":len(positions),
            "text":f"已核对全部{category}的 {len(positions)} 个位置",
            "source":{"origin":"manual_category_roster","frameId":action["frameId"]}}
    proposed = list(frames)
    proposed[index] = {**frames[index],"clues":[*frames[index].get("clues",[]),clue]}
    verdict = live_board.consistent({**replay,"frames":proposed},len(proposed)-1,1.8)
    if verdict is False:
        raise ValueError("这组位置与本局已采用的线索冲突，请核对物品起点。")
    if verdict is None:
        raise ValueError("限时内尚未验证这组位置，请重试。")
    return clue
