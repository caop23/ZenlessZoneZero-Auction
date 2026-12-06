"""Ordinary-privilege capture, OCR and continuity checks for an automatic run."""

import base64
from time import sleep

from . import capture, vision
from .wheel_input import target_pid
from .wheel_session import WheelSession


def wheel_region(profile):
    width,height = profile["reference"]
    layout = profile["catalog"]
    x,y,w,_ = layout["first_card"]
    top = layout.get("clip_top",y)
    bottom = layout["clip_bottom"]
    right = min(width,x+(layout["cols"]-1)*layout["stride"][0]+w)
    region = (x/width,top/height,right/width,bottom/height)
    # Use the interior of the first column. The center of a two-column list
    # can land in its separator.
    point = ((x+w/2)/width,(top+bottom)/(2*height))
    return region,point


def merge_page(previous, current, shift, records, page):
    """Link detections by measured screen displacement, rather than image hash."""
    eligible = list(previous)
    active = []
    for row in current:
        matches = [(abs(item["bounds"][1]-row["bounds"][1]-shift),i,item,canonical)
                   for i,(item,canonical) in enumerate(eligible)
                   if item["column"]==row["column"]
                   and (not item.get("cells") or not row.get("cells") or item["cells"]==row["cells"])
                   and abs(item["bounds"][1]-row["bounds"][1]-shift)<=4]
        if matches:
            _,i,_,canonical = min(matches,key=lambda match:match[0])
            eligible.pop(i)
            seen_price = canonical["value"]
            new_price = row["value"]
            if seen_price is not None and new_price is not None and seen_price!=new_price:
                canonical["value"] = None
                canonical["warnings"].append("相邻截图价格冲突，请查看原图")
                canonical["price_conflict"] = True
            elif seen_price is None and new_price is not None and not canonical.get("price_conflict"):
                first_page = canonical["page"]
                canonical.update(row,page=first_page)
        else:
            canonical = {**row,"page":page}
            records.append(canonical)
        active.append((row,canonical))
    return active


def run(hwnd, profile, limit, progress, stop):
    target_pid(hwnd)
    delay = float(profile["capture"]["delay"])
    settle = max(.35,min(2,float(profile["capture"]["settle"])))
    progress("请在倒计时内切回已经打开图鉴的游戏窗口。")
    api = capture.await_window(hwnd,delay)
    first = capture.capture(api,hwnd)
    normalized,layout,_ = vision.resolve_catalog(first,profile)
    motion = {**profile,"reference":normalized.size,"catalog":layout}
    initial = vision.scan_catalog(first,motion)
    records,warnings = [],list(initial["warnings"])
    if not initial["records"]:
        raise ValueError("已取得游戏画面，但没有定位到完整图鉴卡片。请打开图鉴后重试。")
    previous = merge_page([],initial["records"],0,records,1)
    screenshot = "data:image/png;base64,"+base64.b64encode(vision.png(first)).decode("ascii")
    region,point = wheel_region(motion)
    elapsed,frames,idle = initial["elapsed_ms"],1,0
    scrolls = []
    current = first
    finish = "limit"
    try:
        with WheelSession(hwnd,region,point) as session:
            progress("请确认 Windows UAC。确认后，保持游戏图鉴在前台。")
            session.start()
            for attempt in range(limit):
                if stop.is_set():
                    finish = "stopped"
                    break
                progress(f"已处理 {frames} 屏，累计 {len(records)} 条。正在自动翻页…")
                event = session.advance()
                sleep(settle)
                following = capture.capture(api,hwnd)
                shift = vision.catalog_shift(current,following,motion)
                event["shift"] = shift
                scrolls.append(event)
                if shift==0:
                    idle += 1
                    if idle>=2:
                        finish = "static" if frames>1 else "no_movement"
                        break
                    continue
                idle = 0
                if shift is None:
                    finish = "unverified_overlap"
                    break
                scan = vision.scan_catalog(following,motion)
                if not scan["records"]:
                    finish = "lost_cards"
                    break
                frames += 1
                elapsed += scan["elapsed_ms"]
                warnings.extend(scan["warnings"])
                previous = merge_page(previous,scan["records"],shift,records,frames)
                current = following
    except (ValueError,OSError) as error:
        if not scrolls:
            raise
        warnings.append(str(error))
        finish = "interrupted"
    labels = {
        "limit":"已达本次滚动次数上限。",
        "stopped":"已停止，保留已识别的页面。",
        "static":"图鉴画面连续两次未变，已停止。",
        "no_movement":"滚轮已发送，图鉴画面连续两次未变。仅保留首屏。",
        "unverified_overlap":"无法验证相邻两屏的连续覆盖，已停在上一屏。",
        "lost_cards":"新画面没有完整卡片，已保留此前结果。",
        "interrupted":"采集提前结束，保留已识别的页面。",
    }
    return {"image":screenshot,"records":records,"warnings":[*dict.fromkeys(warnings),labels[finish]],
            "screenshots":frames,"drags":[],"scrolls":scrolls,"finish":finish,"elapsed_ms":elapsed}
