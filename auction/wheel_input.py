"""One-shot Windows wheel worker. Uses only the standard library."""

import ctypes as ct
from contextlib import suppress
from ctypes import wintypes as win
import json
from multiprocessing.connection import Client
from pathlib import Path
import re
import sys
from time import monotonic, sleep


PIPE_PREFIX = r"\\.\pipe\auction-lab-wheel-"
MAX_MESSAGE = 4096


class MouseInput(ct.Structure):
    _fields_ = [("dx",win.LONG),("dy",win.LONG),("data",win.DWORD),("flags",win.DWORD),
                ("time",win.DWORD),("extra",ct.c_size_t)]


class Input(ct.Structure):
    _fields_ = [("kind",win.DWORD),("mouse",MouseInput)]


def target_pid(hwnd):
    ui = ct.WinDLL("user32",use_last_error=True)
    ui.GetWindowThreadProcessId.argtypes = [win.HWND,ct.POINTER(win.DWORD)]
    pid = win.DWORD()
    if not ui.GetWindowThreadProcessId(hwnd,ct.byref(pid)):
        raise ValueError("游戏窗口已关闭")
    kernel = ct.WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes = [win.DWORD,win.BOOL,win.DWORD]
    kernel.OpenProcess.restype = win.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [win.HANDLE,win.DWORD,win.LPWSTR,ct.POINTER(win.DWORD)]
    kernel.CloseHandle.argtypes = [win.HANDLE]
    process = kernel.OpenProcess(0x1000,False,pid.value)
    if not process:
        raise ValueError("无法验证所选窗口的游戏进程")
    try:
        name = ct.create_unicode_buffer(4096)
        length = win.DWORD(len(name))
        if not kernel.QueryFullProcessImageNameW(process,0,name,ct.byref(length)):
            raise ValueError("无法读取所选窗口的程序名称")
        if Path(name.value).name.casefold() != "zenlesszonezero.exe":
            raise ValueError("管理员翻页仅接受《绝区零》游戏窗口")
        return pid.value
    finally:
        kernel.CloseHandle(process)


def within(point, rectangle):
    x,y = point
    l,t,r,b = rectangle
    return l<=x<r and t<=y<b


def list_geometry(bounds, region, point):
    left,top,right,bottom = bounds
    width,height = right-left,bottom-top
    l,t,r,b = region
    if not (0<=l<r<=1 and 0<=t<b<=1 and within(point,region)):
        raise ValueError("图鉴滚动区域无效")
    area = (round(left+l*width),round(top+t*height),round(left+r*width),round(top+b*height))
    position = (round(left+point[0]*width),round(top+point[1]*height))
    if not within(position,area):
        raise ValueError("鼠标目标超出图鉴区域")
    return area,position


class CatalogMouse:
    def __init__(self, hwnd, pid, region, point):
        if target_pid(hwnd) != pid:
            raise ValueError("所选游戏窗口已改变")
        self.hwnd,self.pid,self.region,self.point = hwnd,pid,region,point
        self.ui = ct.WinDLL("user32",use_last_error=True)
        self.ui.GetForegroundWindow.restype = win.HWND
        self.ui.SetForegroundWindow.argtypes = [win.HWND]
        self.ui.GetClientRect.argtypes = [win.HWND,ct.POINTER(win.RECT)]
        self.ui.ClientToScreen.argtypes = [win.HWND,ct.POINTER(win.POINT)]
        self.ui.GetCursorPos.argtypes = [ct.POINTER(win.POINT)]
        self.ui.SetCursorPos.argtypes = [ct.c_int,ct.c_int]
        self.ui.WindowFromPoint.argtypes = [win.POINT]
        self.ui.WindowFromPoint.restype = win.HWND
        self.ui.GetAncestor.argtypes = [win.HWND,win.UINT]
        self.ui.GetAncestor.restype = win.HWND
        self.ui.SendInput.argtypes = [win.UINT,ct.POINTER(Input),ct.c_int]
        self.ui.SendInput.restype = win.UINT
        try:
            self.ui.SetProcessDpiAwarenessContext(ct.c_void_p(-4))
        except AttributeError:
            pass
        self.original = self.position()
        self.last = None

    def position(self):
        point = win.POINT()
        if not self.ui.GetCursorPos(ct.byref(point)):
            raise ValueError("Windows 无法回读管理员助手的鼠标位置")
        return point.x,point.y

    def target(self):
        rect,origin = win.RECT(),win.POINT()
        if not self.ui.GetClientRect(self.hwnd,ct.byref(rect)) or not self.ui.ClientToScreen(self.hwnd,ct.byref(origin)):
            raise ValueError("无法读取游戏客户区")
        bounds = (origin.x,origin.y,origin.x+rect.right,origin.y+rect.bottom)
        return list_geometry(bounds,self.region,self.point)

    def scroll(self):
        if self.ui.GetForegroundWindow() != self.hwnd or target_pid(self.hwnd) != self.pid:
            raise ValueError("图鉴窗口已失去前台，采集已停止")
        rectangle,target = self.target()
        image_owner = self.ui.WindowFromPoint(win.POINT(*target))
        if not image_owner or self.ui.GetAncestor(image_owner,2) != self.hwnd:
            raise ValueError("图鉴列表被其他窗口遮挡")
        if self.position()!=target:
            ct.set_last_error(0)
            if not self.ui.SetCursorPos(*target):
                raise ValueError(f"管理员助手无法把鼠标移入图鉴（错误码 {ct.get_last_error()}）")
        deadline = monotonic()+.24
        actual = self.position()
        while max(abs(a-b) for a,b in zip(actual,target))>2 and monotonic()<deadline:
            sleep(.012)
            actual = self.position()
        hit = self.ui.WindowFromPoint(win.POINT(*actual))
        if (not within(actual,rectangle) or max(abs(a-b) for a,b in zip(actual,target))>2 or
            not hit or self.ui.GetAncestor(hit,2)!=self.hwnd or self.ui.GetForegroundWindow()!=self.hwnd):
            raise ValueError(f"滚轮未发送。目标 {target}，Windows 回读 {actual}，图鉴区域 {rectangle}")
        self.last = actual
        wheel = Input(0,MouseInput(0,0,ct.c_uint32(-120).value,0x0800,0,0))
        ct.set_last_error(0)
        if self.ui.SendInput(1,ct.byref(wheel),ct.sizeof(wheel))!=1:
            raise ValueError(f"Windows 拒绝滚轮输入（错误码 {ct.get_last_error()}）")
        return {"position":actual,"region":rectangle,"wheel_delta":-120}

    def restore(self):
        if self.last is not None and self.ui.GetForegroundWindow()==self.hwnd and self.position()==self.last:
            self.ui.SetCursorPos(*self.original)


def send_json(connection,value):
    connection.send_bytes(json.dumps(value,ensure_ascii=False).encode("utf-8"))


def receive_json(connection,seconds,phase):
    try:
        if not connection.poll(seconds):
            raise ValueError(f"{phase}没有返回结果")
        return json.loads(connection.recv_bytes(MAX_MESSAGE))
    except (OSError,EOFError) as error:
        raise ValueError(f"{phase}时管理员助手已断开") from error


def serve_connection(connection):
    mouse = None
    try:
        if not ct.WinDLL("shell32").IsUserAnAdmin():
            raise ValueError("翻页助手需要本次采集的 Windows 管理员授权")
        data = receive_json(connection,12,"读取采集配置")
        mouse = CatalogMouse(int(data["hwnd"]),int(data["pid"]),data["region"],data["point"])
        mouse.ui.SetForegroundWindow(mouse.hwnd)
        send_json(connection,{"ok":True})
        lifetime = monotonic()+900
        for _ in range(480):
            remaining = lifetime-monotonic()
            if remaining<=0 or not connection.poll(min(25,remaining)):
                break
            request = connection.recv_bytes(16)
            if request==b"stop":
                break
            if request!=b"down":
                raise ValueError("未知的图鉴滚轮请求")
            send_json(connection,mouse.scroll())
    except (OSError,ValueError,TypeError,KeyError,EOFError) as error:
        with suppress(OSError,EOFError):
            send_json(connection,{"error":str(error)})
    finally:
        try:
            if mouse is not None:
                mouse.restore()
        finally:
            with suppress(OSError,EOFError):
                send_json(connection,{"done":True})


def serve(address, secret):
    if not address.startswith(PIPE_PREFIX) or not re.fullmatch("[0-9a-f]{32}",address[len(PIPE_PREFIX):]):
        raise ValueError("无效的本地图鉴管道")
    if not re.fullmatch("[0-9a-f]{64}",secret):
        raise ValueError("无效的单次采集认证令牌")
    with Client(address,family="AF_PIPE",authkey=bytes.fromhex(secret)) as connection:
        serve_connection(connection)


if __name__ == "__main__":
    serve(sys.argv[1],sys.argv[2])
