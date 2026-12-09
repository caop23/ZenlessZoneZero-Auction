"""Win32 window discovery and client-area capture through visible desktop pixels."""

import ctypes as ct
from ctypes import wintypes
import os
from time import monotonic, sleep

from PIL import ImageGrab


class MouseInput(ct.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ct.c_size_t)]


class Input(ct.Structure):
    # MOUSEINPUT is the largest member of the native INPUT union.
    _fields_ = [("type", wintypes.DWORD), ("mouse", MouseInput)]


RELATIVE_MOVE = 0x0001
MOUSE_MOVE = RELATIVE_MOVE | 0x4000 | 0x8000  # virtual desktop, absolute
LEFT_DOWN = 0x0002
LEFT_UP = 0x0004
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14


class CursorMismatch(ValueError):
    """The requested pointer position did not match the Windows readback."""


def win32():
    if os.name != "nt":
        raise ValueError("窗口截图及拖动仅支持 Windows，图片及视频导入仍可用")
    api = ct.WinDLL("user32", use_last_error=True)
    api.GetForegroundWindow.restype = wintypes.HWND
    for name in ("IsWindow", "IsWindowVisible", "IsIconic", "SetForegroundWindow"):
        getattr(api, name).argtypes = [wintypes.HWND]
    api.GetClientRect.argtypes = [wintypes.HWND, ct.POINTER(wintypes.RECT)]
    api.ClientToScreen.argtypes = [wintypes.HWND, ct.POINTER(wintypes.POINT)]
    api.GetTopWindow.argtypes = [wintypes.HWND]
    api.GetTopWindow.restype = wintypes.HWND
    api.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetWindow.restype = wintypes.HWND
    api.GetWindowRect.argtypes = [wintypes.HWND, ct.POINTER(wintypes.RECT)]
    api.monitor_callback = ct.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                          ct.POINTER(wintypes.RECT), wintypes.LPARAM)
    api.EnumDisplayMonitors.argtypes = [wintypes.HDC, ct.POINTER(wintypes.RECT), api.monitor_callback, wintypes.LPARAM]
    api.dwm_attribute = ct.WinDLL("dwmapi").DwmGetWindowAttribute
    api.dwm_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ct.c_void_p, wintypes.DWORD]
    api.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    api.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ct.c_int]
    api.GetCursorPos.argtypes = [ct.POINTER(wintypes.POINT)]
    api.GetCursorPos.restype = wintypes.BOOL
    api.SetCursorPos.argtypes = [ct.c_int, ct.c_int]
    api.SetCursorPos.restype = wintypes.BOOL
    api.GetClipCursor.argtypes = [ct.POINTER(wintypes.RECT)]
    api.GetClipCursor.restype = wintypes.BOOL
    api.GetAsyncKeyState.argtypes = [ct.c_int]
    api.GetAsyncKeyState.restype = ct.c_short
    api.GetSystemMetrics.argtypes = [ct.c_int]
    api.GetSystemMetrics.restype = ct.c_int
    api.SendInput.argtypes = [wintypes.UINT, ct.POINTER(Input), ct.c_int]
    api.SendInput.restype = wintypes.UINT
    api.WindowFromPoint.argtypes = [wintypes.POINT]
    api.WindowFromPoint.restype = wintypes.HWND
    api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetAncestor.restype = wintypes.HWND
    try:
        api.SetProcessDpiAwarenessContext(ct.c_void_p(-4))
    except AttributeError:
        pass
    return api


def list_windows():
    api = win32()
    items = []
    callback = ct.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback
    def collect(hwnd, unused):
        size = api.GetWindowTextLengthW(hwnd)
        if size and api.IsWindowVisible(hwnd):
            name = ct.create_unicode_buffer(size + 1)
            api.GetWindowTextW(hwnd, name, len(name))
            items.append({"id": int(hwnd), "title": name.value})
        return True

    api.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    api.EnumWindows(collect, 0)
    return sorted(items, key=lambda item: (not any(word in item["title"].lower() for word in ("绝区零", "zenless")),
                                           item["title"].lower()))


def client_bounds(api, hwnd):
    if not api.IsWindow(hwnd) or not api.IsWindowVisible(hwnd) or api.IsIconic(hwnd):
        raise ValueError("窗口不可见，请恢复窗口后重试")
    rect = wintypes.RECT()
    origin = wintypes.POINT()
    if not api.GetClientRect(hwnd, ct.byref(rect)) or not api.ClientToScreen(hwnd, ct.byref(origin)):
        raise ValueError("读取窗口位置失败")
    if rect.right <= 0 or rect.bottom <= 0:
        raise ValueError("窗口客户区为空")
    return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom


def capture(api, hwnd):
    if api.GetForegroundWindow() != hwnd:
        raise ValueError("选中的窗口不在前台，请在倒计时内切换到对应窗口")
    return ImageGrab.grab(bbox=client_bounds(api, hwnd), all_screens=True).convert("RGB")


def _screen_covers(api, bounds):
    left, top, right, bottom = bounds
    monitors = []

    @api.monitor_callback
    def collect(_monitor, _dc, rect, _data):
        r = rect.contents
        l, t, e, b = max(left, r.left), max(top, r.top), min(right, r.right), min(bottom, r.bottom)
        if l < e and t < b:
            monitors.append((l, t, e, b))
        return True

    if not api.EnumDisplayMonitors(None, ct.byref(wintypes.RECT(*bounds)), collect, 0):
        return False
    # A virtual desktop's bounding box can include gaps between physical displays.
    edges = sorted({left, right, *(x for l, _, r, _ in monitors for x in (l, r))})
    for x1, x2 in zip(edges, edges[1:]):
        y = top
        for y1, y2 in sorted((t, b) for l, t, r, b in monitors if l <= x1 and x2 <= r):
            if y1 > y:
                return False
            y = max(y, y2)
        if y < bottom:
            return False
    return True


def unobstructed_bounds(api, hwnd):
    """Client pixels on a real screen, with no visible top-level window above them."""
    try:
        bounds = client_bounds(api, hwnd)
    except ValueError:
        return None
    if not _screen_covers(api, bounds):
        return None
    left, top, right, bottom = bounds
    seen = set()
    current = api.GetTopWindow(None)
    while current and current not in seen:
        seen.add(current)
        if current == hwnd:
            cloaked = wintypes.DWORD()
            hr = api.dwm_attribute(hwnd, DWMWA_CLOAKED, ct.byref(cloaked), ct.sizeof(cloaked))
            return bounds if hr == 0 and not cloaked.value else None
        if api.IsWindowVisible(current) and not api.IsIconic(current):
            rect = wintypes.RECT()
            # DWM's frame excludes invisible resize handles between snapped windows.
            if api.dwm_attribute(current, DWMWA_EXTENDED_FRAME_BOUNDS, ct.byref(rect), ct.sizeof(rect)) != 0:
                if not api.GetWindowRect(current, ct.byref(rect)):
                    return None
            if left < rect.right and rect.left < right and top < rect.bottom and rect.top < bottom:
                cloaked = wintypes.DWORD()
                if api.dwm_attribute(current, DWMWA_CLOAKED, ct.byref(cloaked), ct.sizeof(cloaked)) != 0 or not cloaked.value:
                    return None
        current = api.GetWindow(current, 2)  # GW_HWNDNEXT
    return None


def capture_live(api, hwnd):
    """Capture without changing focus. Reject an occluded or moving background client."""
    if api.IsIconic(hwnd):
        return None
    if api.GetForegroundWindow() == hwnd:
        try:
            image = capture(api, hwnd)
        except (OSError, MemoryError):
            # Windows can lose a single desktop grab even with the game
            # foreground. Let the live sampler try again on its next tick.
            return None
        except ValueError:
            if api.GetForegroundWindow() == hwnd and not api.IsIconic(hwnd):
                raise
            return None
        return image if api.GetForegroundWindow() == hwnd and not api.IsIconic(hwnd) else None
    before = unobstructed_bounds(api, hwnd)
    if before is None:
        return None
    try:
        image = ImageGrab.grab(bbox=before, all_screens=True).convert("RGB")
    except (OSError, MemoryError):
        return None
    return image if unobstructed_bounds(api, hwnd) == before else None


def await_window(hwnd, delay):
    api = win32()
    client_bounds(api, hwnd)
    api.SetForegroundWindow(hwnd)
    sleep(max(0, min(10, float(delay))))
    return api


def cursor_position(api):
    point = wintypes.POINT()
    if not api.GetCursorPos(ct.byref(point)):
        raise ValueError(f"Windows 无法读取鼠标位置（错误码 {ct.get_last_error()}）")
    return point.x, point.y


def send_mouse(api, flags, phase, dx=0, dy=0):
    event = Input(0, MouseInput(dx, dy, 0, flags, 0, 0))
    ct.set_last_error(0)
    if api.SendInput(1, ct.byref(event), ct.sizeof(event)) != 1:
        raise ValueError(f"Windows 未接收「{phase}」的鼠标输入（SendInput 返回 0，错误码 {ct.get_last_error()}）")


def send_move(api, point, desktop, phase):
    x, y = point
    left, top, width, height = desktop
    if not (left <= x < left + width and top <= y < top + height):
        raise ValueError(f"「{phase}」坐标 {point} 不在虚拟屏幕内")
    # Select the first normalized coordinate that maps into the target pixel.
    dx = min(65535, ((x - left) * 65536 + width - 1) // width)
    dy = min(65535, ((y - top) * 65536 + height - 1) // height)
    send_mouse(api, MOUSE_MOVE, phase, dx, dy)


def set_cursor(api, point, phase):
    ct.set_last_error(0)
    if not api.SetCursorPos(*point):
        raise ValueError(f"Windows 无法按屏幕坐标执行「{phase}」（SetCursorPos 错误码 {ct.get_last_error()}）")


def cursor_clip(api):
    rect = wintypes.RECT()
    if api.GetClipCursor(ct.byref(rect)):
        return rect.left, rect.top, rect.right, rect.bottom
    return None


def confirm_cursor(api, expected, phase):
    deadline = monotonic() + 0.18
    while True:
        actual = cursor_position(api)
        if max(abs(a - b) for a, b in zip(actual, expected)) <= 2:
            return actual
        if monotonic() >= deadline:
            clip = cursor_clip(api)
            suffix = f"，当前鼠标限位 {clip}" if clip else ""
            raise CursorMismatch(f"鼠标未到达{phase}：目标 {expected}，Windows 回读 {actual}{suffix}")
        sleep(0.015)


def move_relative(api, target, phase):
    gain = [1.0,1.0]
    actual = cursor_position(api)
    for _ in range(40):
        difference = tuple(wanted - seen for wanted, seen in zip(target,actual))
        if max(map(abs,difference)) <= 2:
            return actual
        # Use small feedback corrections because Windows cursor acceleration
        # can change the distance of a relative mouse event.
        steps = []
        for delta,scale in zip(difference,gain):
            magnitude = min(96,max(1,int(abs(delta)/(1.6*scale))))
            steps.append(magnitude if delta>2 else -magnitude if delta<-2 else 0)
        send_mouse(api, RELATIVE_MOVE, phase, *steps)
        sleep(0.012)
        observed = cursor_position(api)
        for axis, step in enumerate(steps):
            displacement = observed[axis]-actual[axis]
            if step*displacement > 0:
                gain[axis] = max(1,min(24,displacement/step))
        actual = observed
    return confirm_cursor(api,target,phase)


def reach_start(api, target, desktop):
    errors = []
    for attempt in range(2):
        try:
            send_move(api,target,desktop,"移动到起点")
            return confirm_cursor(api,target,"起点"), "absolute_input"
        except ValueError as failure:
            if attempt == 0 and isinstance(failure, CursorMismatch):
                continue
            errors.append(str(failure))
            break
    try:
        set_cursor(api,target,"移动到起点")
        return confirm_cursor(api,target,"起点（屏幕坐标）"), "screen_position"
    except ValueError as failure:
        errors.append(str(failure))
    try:
        return move_relative(api,target,"起点（相对移动）"), "relative_input"
    except ValueError as failure:
        errors.append(str(failure))
        raise ValueError("起点定位失败。"+"；".join(errors)) from failure


def drag(api, hwnd, start, end, reference, duration):
    if api.GetForegroundWindow() != hwnd:
        raise ValueError("采集中窗口失去焦点，已停止滑动")
    if api.GetAsyncKeyState(0x01) < 0:
        raise ValueError("检测到鼠标左键已按下，请松开后测试")
    left, top, right, bottom = client_bounds(api, hwnd)

    def screen_point(point):
        x, y = map(float, point)
        if not (0 <= x < reference[0] and 0 <= y < reference[1]):
            raise ValueError("滑动轨迹超出参考图像")
        return (min(right - 1, round(left + x / reference[0] * (right - left))),
                min(bottom - 1, round(top + y / reference[1] * (bottom - top))))

    target_start, target_end = screen_point(start), screen_point(end)
    if max(abs(a - b) for a, b in zip(target_start, target_end)) < 6:
        raise ValueError("滑动起点与终点太近，请重新标定")
    clip = cursor_clip(api)
    if clip:
        clip_left, clip_top, clip_right, clip_bottom = clip
        for phase, (x, y) in (("起点", target_start), ("终点", target_end)):
            if not (clip_left <= x < clip_right and clip_top <= y < clip_bottom):
                raise ValueError(f"滑动{phase} {(x, y)} 超出 Windows 鼠标限位 {clip}")
    desktop = tuple(api.GetSystemMetrics(metric) for metric in (76, 77, 78, 79))
    original = cursor_position(api)
    pressed = False
    try:
        actual_start, movement = reach_start(api,target_start,desktop)
        hit = api.WindowFromPoint(wintypes.POINT(*actual_start))
        if not hit or api.GetAncestor(hit, 2) != hwnd or api.GetForegroundWindow() != hwnd:
            raise ValueError("滑动起点被其他窗口挡住，或游戏窗口已失去焦点")
        send_mouse(api, LEFT_DOWN, "按下左键")
        pressed = True
        ax, ay = target_start
        bx, by = target_end
        for step in range(1, 17):
            if api.GetForegroundWindow() != hwnd:
                raise ValueError("滑动时窗口失去焦点")
            point = (round(ax + (bx - ax) * step / 16), round(ay + (by - ay) * step / 16))
            phase = f"拖动第 {step} 步"
            if movement == "relative_input":
                move_relative(api,point,phase)
            elif movement == "screen_position":
                set_cursor(api, point, phase)
            else:
                send_move(api, point, desktop, phase)
            sleep(max(0.08, min(2.0, duration)) / 16)
        actual_end = confirm_cursor(api, target_end, "终点")
    finally:
        try:
            if pressed:
                send_mouse(api, LEFT_UP, "松开左键")
        finally:
            api.SetCursorPos(*original)
    return {"start": actual_start, "end": actual_end, "steps": 16, "movement": movement}
