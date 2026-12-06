"""Ordinary-privilege client for the one-shot local wheel worker."""

from contextlib import suppress
import ctypes as ct
from ctypes import wintypes as win
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path
from queue import Empty, Queue
from secrets import token_bytes, token_hex
import subprocess
import sys
from threading import Event, Thread

from .wheel_input import PIPE_PREFIX, receive_json, send_json, target_pid


def launch_elevated(address, secret):
    helper = Path(__file__).with_name("wheel_input.py")
    args = subprocess.list2cmdline(["-I","-S","-B",str(helper),address,secret])
    launch = ct.WinDLL("shell32",use_last_error=True).ShellExecuteW
    launch.argtypes = [win.HWND,win.LPCWSTR,win.LPCWSTR,win.LPCWSTR,win.LPCWSTR,ct.c_int]
    launch.restype = win.HINSTANCE
    result = launch(None,"runas",sys.executable,args,str(helper.parent),0)
    if not result or result<=32:
        raise ValueError(f"管理员助手没有启动，UAC 可能被取消（Windows 返回 {result or 0}）")


class WheelSession:
    def __init__(self, hwnd, region, point):
        self.job = {"hwnd":hwnd,"pid":target_pid(hwnd),"region":region,"point":point}
        self.address = PIPE_PREFIX+token_hex(16)
        self.key = token_bytes(32)
        self.listener = None
        self.connection = None
        self.accept_thread = None
        self.inbox = Queue(maxsize=1)
        self.closing = Event()

    def __enter__(self):
        return self

    def accept_one(self):
        try:
            connection = self.listener.accept()
        except (OSError, EOFError, AuthenticationError) as error:
            self.inbox.put(error)
            return
        if self.closing.is_set():
            connection.close()
        else:
            self.inbox.put(connection)

    def start(self):
        self.listener = Listener(self.address,family="AF_PIPE",authkey=self.key)
        launch_elevated(self.address,self.key.hex())
        self.accept_thread = Thread(target=self.accept_one,daemon=True)
        self.accept_thread.start()
        try:
            accepted = self.inbox.get(timeout=25)
        except Empty as error:
            raise ValueError("管理员助手未能连接本地命名管道") from error
        if isinstance(accepted,Exception):
            raise ValueError(f"管理员助手连接本地命名管道失败：{accepted}") from accepted
        self.connection = accepted
        send_json(self.connection,self.job)
        result = self.worker_result(25,"管理员助手启动")
        if not result.get("ok"):
            raise ValueError("管理员助手未确认准备完成")

    def worker_result(self,seconds,phase):
        result = receive_json(self.connection,seconds,phase)
        if "error" in result:
            raise ValueError(result["error"])
        return result

    def advance(self):
        self.connection.send_bytes(b"down")
        return self.worker_result(4,"滚轮操作")

    def wake_accept(self):
        # A pipe connection that closes before authentication releases a
        # blocked accept during shutdown. It never receives job data.
        with suppress(OSError,EOFError):
            with Client(self.address,family="AF_PIPE"):
                pass

    def __exit__(self,*unused):
        self.closing.set()
        if self.connection is not None:
            with self.connection:
                with suppress(OSError,EOFError,ValueError):
                    self.connection.send_bytes(b"stop")
                    receive_json(self.connection,1.5,"退出管理员助手")
        if self.accept_thread is not None and self.accept_thread.is_alive():
            Thread(target=self.wake_accept,daemon=True).start()
            self.accept_thread.join(.4)
        if self.listener is not None:
            self.listener.close()
        if not self.inbox.empty():
            queued = self.inbox.get_nowait()
            if not isinstance(queued,Exception):
                queued.close()
