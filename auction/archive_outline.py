"""Recheck automatic single-cell marks against the screenshots available at that time."""

from . import vision


class OutlineEvidence:
    def __init__(self):
        self.previous = None
        self.open_shapes = set()

    def observe(self, frame, picture):
        layout = frame.get("boardLayout")
        if (not layout or picture is None or frame.get("phase") not in
                ("board", "public", "auction", "purchase", "rush")):
            self.previous = None
            return
        at = frame["time"]
        previous = self.previous
        self.previous = (layout, picture, at, frame.get("image"))
        if (not previous or previous[0] != layout or not 0 < at-previous[2] <= 10 or
                frame.get("reviewed") or (previous[3] and previous[3] == frame.get("image"))):
            return
        marks = list(frame.get("marks", ()))
        singles = [m for m in marks if m.get("width") == m.get("height") == 1 and
                   not (m.get("item_id") or m.get("cells") or m.get("reviewed"))]
        later = [m for m in frame.get("boardSuggestions", ()) if (m["row"],m["col"]) in self.open_shapes
                 and m.get("confidence") == 1 and (m.get("width") or 0)*(m.get("height") or 0) > 1]
        if not singles and not later:
            return
        images = [vision.normalize(im, layout) for im in (previous[1], picture)]
        x,y,w,h = layout["region"]
        rows,cols = layout["grid"]
        sx,sy = w/cols,h/rows
        for m in singles:
            r,c = m["row"],m["col"]
            if all(vision.tile_border(im,x+(c-1)*sx,y+(r-1)*sy,sx,sy)=="dashed" for im in images):
                anchor = {k:v for k,v in m.items() if k not in ("width","height")}
                marks[marks.index(m)] = {**anchor, "outline":"dashed"}
                self.open_shapes.add((r,c))
        if later:
            def shapes(im):
                return {(m["row"], m["col"], m.get("width"), m.get("height"),m.get("rarity"))
                        for m in vision.scan_board(im,{"board":layout},{}) if m.get("confidence")==1}
            stable = shapes(images[0]) & shapes(images[1])
            for m in later:
                pos = (m["row"],m["col"])
                if (*pos,m["width"],m["height"],m.get("rarity")) in stable:
                    marks.append({k:m[k] for k in ("row","col","width","height")})
                    self.open_shapes.discard(pos)
        frame["marks"] = marks
