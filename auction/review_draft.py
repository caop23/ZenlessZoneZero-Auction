"""Recover visible evidence from the photographs in an older live draft."""

from . import item_art, live_board, reveal_history, solver, valuation, vision


def recover_panel_categories(payload,final_marks):
    replay,profile = payload["replay"],payload.get("profile")
    if not profile or not profile.get("board"):
        return
    templates = live_board.category_templates(replay["catalog"],payload.get("templates") or {})
    prior,finished = {},set()
    frames = replay["frames"]
    for i,frame in enumerate(frames):
        layout,image = frame.get("boardLayout"),frame.get("image")
        if not image or not layout or frame.get("phase") not in ("board","purchase","public","auction","rush"):
            continue
        current = {}
        normalized = None
        for suggestion in frame.get("boardSuggestions",[]):
            r,c = pos = suggestion["row"],suggestion["col"]
            mark = dict(suggestion)
            known = final_marks.get(pos,{})
            if (pos in finished or known.get("category") or known.get("item_id") or not mark.get("category")
                    or mark["category"] in known.get("excluded_categories",[])
                    or not mark.get("width") or not mark.get("height") or mark.get("confidence")!=1
                    or mark.get("glyph_score",1) is None or mark.get("glyph_score",1)>=.78):
                continue
            if normalized is None:
                normalized = vision.normalize(vision.decode_image(image),{"reference":layout["reference"]})
            vision.refine_panel_glyph(normalized,layout,mark,templates)
            attr = live_board._attributes(mark,templates)
            if not attr or "category" not in attr:
                continue
            current[pos] = (i,attr)
            previous = prior.get(pos)
            if not previous or previous[1]!=attr:
                continue
            first = frames[previous[0]]
            if first["image"]==image or first.get("time")==frame.get("time"):
                continue
            anchors,_ = solver.load_state(frames,previous[0])
            if any(anchors.get(pos,{}).get(k)!=attr[k] for k in ("width","height","rarity")):
                continue
            update = {"row":r,"col":c,"category":attr["category"],"category_verified_at":frame["time"]}
            first["marks"].append(update)
            if live_board.consistent(replay,len(frames)-1,1.2) is True:
                finished.add(pos)
            else:
                first["marks"].pop()
        prior = current
    # Recovered suggestions have already been adopted. Leave other suggestions
    # (including any extra identity or exclusion evidence) available for review.
    for i,frame in enumerate(frames):
        if finished and frame.get("boardSuggestions"):
            anchors,_ = solver.load_state(frames,i)
            def resolved(m):
                pos = (m["row"],m["col"])
                known = anchors.get(pos,{})
                return pos in finished and all(not m.get(k) or known.get(k)==m[k]
                                               for k in ("width","height","rarity","category","item_id","excluded_categories"))
            frame["boardSuggestions"] = [m for m in frame["boardSuggestions"] if not resolved(m)]


def refresh(payload, samples=None):
    replay = payload["replay"]
    frames = replay["frames"]
    version = replay.get("boardEvidenceVersion",0)
    if not frames or version >= 2:
        return payload
    catalog = replay["catalog"]
    last_index = len(frames)-1
    final_marks, _ = solver.load_state(frames,last_index)
    original = [frame.get("marks",[]) for frame in frames]
    for frame in frames:
        frame["marks"] = [dict(mark) for mark in frame.get("marks",[])]
    prior, prior_image, prior_time = {}, None, None
    recover_panel_categories(payload,final_marks)
    for i, frame in enumerate(frames if version<1 else []):
        image, layout = frame.get("image"), frame.get("boardLayout")
        if not image or not layout or frame.get("phase") not in ("board","purchase","auction","public","rush"):
            continue
        marks, _ = solver.load_state(frames,i)
        unbound = [{"row":r,"col":c,**m} for (r,c),m in marks.items()
                   if m.get("width") and m.get("height") and m.get("rarity")
                   and not (m.get("item_id") or final_marks[r,c].get("item_id"))]
        if not unbound or image==prior_image or frame.get("time")==prior_time:
            continue
        found = item_art.identify_board_art(vision.decode_image(image),layout,unbound,catalog)
        for pos, identity in found.items():
            if prior.get(pos) != identity:
                continue
            known = final_marks[pos]
            if (known.get("category") and known["category"] != identity["category"]
                    or identity["category"] in known.get("excluded_categories",())):
                continue
            update = {"row":pos[0],"col":pos[1],**identity,"identity_source":"board_art"}
            frame["marks"].append(update)
            if live_board.consistent(replay,last_index,1.2) is not True:
                frame["marks"].pop()
        prior,prior_image,prior_time = found,image,frame.get("time")
    before_exclusions = [[dict(m) for m in f["marks"]] for f in frames]
    if version<1 and reveal_history.restore_reveal_evidence(replay) and live_board.consistent(replay,last_index,1.8) is not True:
        for frame, marks in zip(frames,before_exclusions):
            frame["marks"] = marks
    changed = next((i for i,f in enumerate(frames) if f["marks"] != original[i]),None)
    if changed is not None:
        results = dict(payload.get("results") or {})
        for index in sorted({int(i) for i in results if changed <= int(i) <= last_index} | {last_index}):
            results[str(index)] = valuation.solve_frame(replay,index,.85,proof=False,use_cache=True,
                                                         additional_samples=samples)
        payload["results"] = results
    replay["boardEvidenceVersion"] = 2
    return payload
