"""Associate an acquired spatial clue with repeatable, local board changes."""

import numpy as np

from . import category_reveal, live_board, reveal_history, vision, ye_delta, ye_screen


def unresolved(reason):
    return {"status": "uncertain", "reason": reason, "targets": []}


def observed_fields(mark):
    fields = set()
    if mark.get("width") and mark.get("height") and mark.get("outline") != "dashed":
        fields.add("shape")
    for field, key in (("category", "category"), ("rarity", "rarity"), ("identity", "item_id")):
        if mark.get(key):
            fields.add(field)
    return fields


def named_outline(clue):
    where = clue.get("where", {})
    if (clue.get("kind") == "reveal" and clue.get("selection") in ("specified","all")
            and not clue.get("reveal_count") and clue.get("revealed") == ["shape"]
            and set(where) == {"categories"} and len(where["categories"]) == 1):
        return where["categories"][0]
    return None


def previously_recessed(images, layout):
    masks = []
    for image in images:
        _, tiles, recessed = category_reveal.board_surface(image, layout)
        masks.append(reveal_history.recessed_cells(tiles, recessed))
    return set.intersection(*masks)

def partial_sample(clue):
    return (clue.get("kind") == "reveal" and clue.get("selection") == "random"
            and type(clue.get("reveal_count")) is int and clue["reveal_count"] > 1)


def compare(before, after, changes, clue, *, recessed=()):
    required = set(clue["revealed"])
    category = named_outline(clue)
    remaining = changes.copy()
    targets = []
    for new in after:
        row, col = new["row"] - 1, new["col"] - 1
        rect = np.s_[row:row + (new.get("height") or 1), col:col + (new.get("width") or 1)]
        if not changes[rect].any():
            continue
        old = before.get((row + 1, col + 1), {})
        if any(old.get(k) and new.get(k) and old[k] != new[k]
               for k in ("width", "height", "rarity", "category", "item_id")):
            return unresolved("获得线索前后同一位置的属性冲突")
        present = observed_fields(new)
        if required <= present and (present - observed_fields(old)) & required:
            if category:
                # Missing OCR is not visual proof that this outline just appeared.
                # Each cell must have been visibly recessed or the old dashed origin.
                prior = set(recessed)
                if old.get("outline") == "dashed":
                    prior.add((row+1,col+1))
                if (not reveal_history.covered_tiles(new) <= prior or
                        new.get("category") not in (None,"",category) or
                        (present - observed_fields(old)) - {"shape"} and new.get("category") != category):
                    return unresolved("新增轮廓的来源或品类未能确认")
            targets.append(new)
            remaining[rect] = False
    if remaining.any() or not targets:
        return unresolved("新增位置与卡片揭示数量或属性未能一一对应")
    result = {"status":"bound","targets":[[m["row"],m["col"]] for m in targets],"marks":targets}
    if category or len(targets) == clue.get("reveal_count"):
        return result
    if not partial_sample(clue) or len(targets) >= clue["reveal_count"]:
        return unresolved("棋盘变化的件数与卡文不一致")
    # A sampled item might have already shown the requested attributes, or
    # its reveal may still be animating. Qualify each observed gain on pixels;
    # a mark merely missed by the preceding recognition pass cannot qualify.
    for new in targets:
        pos = new["row"],new["col"]
        old = before.get(pos,{})
        baseline = set(recessed)
        if "shape" in required and old.get("outline") == "dashed":
            baseline.add(pos)
        gained = observed_fields(new) - observed_fields(old)
        if (not reveal_history.covered_tiles(new) <= baseline or
                ("identity" not in required and gained - required)):
            return unresolved("部分位置的前后证据不足")
    return {**result,"partial":True,"advertised_count":clue["reveal_count"]}


def associate(event, clue, profile, templates, catalog):
    slot, receipt, neighbors = event
    category = named_outline(clue)
    if not clue.get("revealed") or not (clue.get("reveal_count") or category):
        return unresolved("卡片未提供可核对的揭示件数和属性")
    frames = sorted([receipt, *neighbors], key=lambda f: f.at)
    phase = receipt.phase
    if any(f.phase != phase for f in frames):
        return unresolved("线索阶段已切换")
    previous = [f for f in frames if f.at < receipt.at]
    following = [f for f in frames if f.at >= receipt.at]
    if len(previous) < 2 or len(following) < 2:
        return unresolved("获得线索前或获得后缺少连续两帧")
    turns = {ye_screen.round_of(f.image) for f in frames}
    if (None in turns or len(turns) != 1 or
            any(not 0 < b.at - a.at <= .8 for a,b in zip(frames, frames[1:]))):
        return unresolved("回合或采集时间不连续")
    if any(ye_delta._other_banner(f.image) or ye_screen._own_activation(f.image) for f in frames):
        return unresolved("同一时段出现角色技能横幅")
    slots = range(1 if phase == "public" else 3)
    checks = [tuple(vision.stage_card_confirmed(f.card(i), phase) for i in slots) for f in frames]
    if (any(check[slot] for check in checks[:len(previous)]) or
            any(len({check[i] for check in checks}) > 1 for i in slots if i != slot)):
        return unresolved("窗口内有多次卡片变化")
    # A visible reveal often pulses. Compare distinct post-purchase pairs
    # inside this event rather than relying on the final animation phase.
    prior_window = previous
    previous = previous[:2]
    old_thumbs = [live_board._thumbnail(f.image, profile) for f in previous]
    if any(t is None or not live_board._has_slot_grid(t) for t in old_thumbs):
        return unresolved("无法确认完整棋盘")
    # Mark a cell changed only if all four cross-pairs have a material interior
    # pixel difference. Intra-pair flashes cannot establish a transition.
    def differences(a,b):
        return (np.abs(a[:,1:-1,:,1:-1]-b[:,1:-1,:,1:-1]).max(axis=4)>30).mean(axis=(1,3))
    post = [(f, live_board._thumbnail(f.image, profile)) for f in following]
    pairs = []
    early_motion = differences(*old_thumbs)
    for (a,left),(b,right) in zip(post,post[1:]):
        if any(t is None or not live_board._has_slot_grid(t) for t in (left,right)):
            continue
        changes = np.minimum.reduce([differences(x,y) for x in old_thumbs for y in (left,right)]) >= .10
        if changes.any() and (early_motion[changes] < .12).all():
            pairs.append((differences(left,right)[changes].mean(), a, b, changes))
    if not pairs:
        return unresolved("窗口内未见稳定的棋盘变化")
    rows,cols = profile["board"]["grid"]
    reader = live_board.BoardObservations(profile, templates, {"rows":rows,"cols":cols}, catalog)
    before = reader.pair(previous[0].image, previous[1].image, phase)
    if before is None:
        return unresolved("获得线索前的棋盘未能复核")
    old = {(m["row"],m["col"]):m for m in before["stable"]}
    recessed = (previously_recessed([f.image for f in previous],before["boardLayout"])
                if category or partial_sample(clue) else ())
    best_partial = None
    different_partials = False
    latest_evidence = None
    for _, a, b, changes in sorted(pairs,key=lambda pair:pair[0]):
        after = reader.pair(a.image,b.image,phase)
        if after:
            result = compare(old, after["stable"], changes, clue, recessed=recessed)
            if result["status"] == "bound":
                result.update(round=next(iter(turns)),before=[f.at for f in previous],after=[a.at,b.at])
                if not result.get("partial"):
                    return result
                # Partial matches must also be new relative to the last
                # pre-receipt pair. Don't attach an earlier unrelated change.
                if len(prior_window) > 2:
                    if latest_evidence is None:
                        recent = [f.image for f in prior_window[-2:]]
                        latest = reader.pair(*recent,phase)
                        if not latest:
                            continue
                        latest_evidence = ({(m["row"],m["col"]):m for m in latest["stable"]},
                                           previously_recessed(recent,latest["boardLayout"]))
                    last_old,last_dark = latest_evidence
                    recheck = compare(last_old,after["stable"],changes,clue,recessed=last_dark)
                    if recheck["targets"] != result["targets"]:
                        continue
                    result["before"] = [f.at for f in prior_window[-2:]]
                found = set(map(tuple,result["targets"]))
                best = set(map(tuple,best_partial["targets"])) if best_partial else set()
                if best and not (found <= best or best <= found):
                    different_partials = True
                if best < found:
                    best_partial = result
    if best_partial and not different_partials:
        return best_partial
    return unresolved("新增位置与卡片揭示数量或属性未能一一对应")
