"""Recover light item panels whose fill and outlines both reach display white."""

import numpy as np
from PIL import Image, ImageFilter

from . import vision


def _components(mask):
    # Label horizontal runs. A panel with a detailed icon can contain holes;
    # the visible backing around the art still belongs to one connected region.
    changes = np.diff(np.pad(mask.view(np.int8), ((0, 0), (1, 1))), axis=1)
    boxes, parents, previous = [], [], []

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for y, line in enumerate(changes):
        current, pos = [], 0
        for x0, x1 in zip(np.flatnonzero(line == 1), np.flatnonzero(line == -1)):
            while pos < len(previous) and previous[pos][1] <= x0:
                pos += 1
            k = pos
            label = None
            while k < len(previous) and previous[k][0] < x1:
                other = root(previous[k][2])
                if label is None:
                    label = other
                elif label != other:
                    parents[other] = label
                k += 1
            if label is None:
                label = len(parents)
                parents.append(label)
                boxes.append([x0,y,x1,y+1])
            box = boxes[label]
            box[0], box[2], box[3] = min(box[0],x0), max(box[2],x1), y+1
            current.append((x0,x1,label))
        previous = current
    for i, (l,t,r,b) in enumerate(boxes):
        box = boxes[root(i)]
        box[:] = [min(l,box[0]), min(t,box[1]), max(r,box[2]), max(b,box[3])]
    return [box for i,box in enumerate(boxes) if parents[i] == i]


def read(image, region, grid, templates, *, min_light=155):
    x,y,w,h = region
    rows,cols = grid
    board = vision.crop(image, region)
    rgb = np.asarray(board)
    light = rgb.max(axis=2)
    if (light >= min_light).sum() < .25 * (w/cols) * (h/rows):
        return []
    # A one-pixel erosion separates JPEG halos across dark slot gutters.
    mask = np.asarray(Image.fromarray((light >= min_light).astype('uint8')*255).filter(ImageFilter.MinFilter(3))) > 0
    sx, sy = board.width/cols, board.height/rows
    marks = []
    for l,t,r,b in _components(mask):
        c0,r0,c1,r1 = (round(l/sx),round(t/sy),round(r/sx),round(b/sy))
        width,height = c1-c0, r1-r0
        if width < 1 or height < 1 or max(abs(l/sx-c0),abs(t/sy-r0),abs(r/sx-c1),abs(b/sy-r1)) > .15:
            continue
        if mask[t:b,l:r].mean() < .36:
            continue
        # Verify all four continuous faces, including a large panel containing
        # mixed-color artwork. A glyph by itself cannot define a footprint.
        dx,dy = max(1,round(.06*sx)),max(1,round(.06*sy))
        strip_x,strip_y = slice(l+2*dx,r-2*dx),slice(t+2*dy,b-2*dy)
        edges = [rgb[t+1,strip_x],rgb[b-2,strip_x],rgb[strip_y,l+1],rgb[strip_y,r-2]]
        if any(len(side)==0 or (side.max(axis=1) >= min_light-10).mean() < .88 for side in edges):
            continue
        fills = [np.median(side,axis=0).astype(int) for side in edges]
        colors = [vision.classify_color(fill) for fill in fills]
        color = colors[0]
        if len(set(colors)) != 1:
            # A mint border can shift toward cyan on its upper highlight.
            # Keep its contour only when the other three faces and four
            # separate samples from inside the panel agree on the quality.
            inset_x, inset_y = max(2,round(.15*sx)), max(2,round(.15*sy))
            inner = [rgb[t+inset_y,strip_x], rgb[b-inset_y-1,strip_x],
                     rgb[strip_y,l+inset_x], rgb[strip_y,r-inset_x-1]]
            inside = [vision.classify_color(np.median(side,axis=0)) for side in inner]
            color = inside[0]
            if set(colors) != {"B","C"} or colors.count(color) != 3 or len(set(inside)) != 1:
                continue
        if color == 'white' and min(min(fill) for fill in fills) < 175:
            continue
        # A glyph is a white silhouette on the colored backing. In an HDR
        # capture both can saturate the same RGB channel. Compare chroma, and
        # withhold a glyph when the surrounding tile contains detailed art.
        cx,cy = round((c0+width/2)*sx), round((r0+height/2)*sy)
        gx,gy = round(.42*sx),round(.43*sy)
        chip = rgb[cy-gy:cy+gy,cx-gx:cx+gx]
        glyph = ""
        if color != 'white' and (light[t:b,l:r] < 120).mean() < .035:
            white = (chip.min(axis=2) > 200) & (np.ptp(chip,axis=2) < 60)
            glyph = vision.glyph_mask(Image.fromarray(white.astype('uint8')*255))
        category,score = vision.guess_category(glyph,templates)
        mark = dict(row=r0+1,col=c0+1,detected_width=width,detected_height=height,
                    rarity="" if color == "white" else color,category=category,glyph=glyph,
                    glyph_score=score,confidence=1.)
        # scan_board verifies single-cell border style on the original pixels
        # after combining the bright and ordinary detections.
        mark.update(width=width,height=height)
        marks.append(mark)
    return marks
