import ctypes as ct
from itertools import count
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image

from auction import capture
from auction.vision import catalog_change


class Desktop:
    def __init__(self, reject=None, freeze=False, freeze_direct=False, freeze_relative=False, relative_gain=1,
                 clip=(-500,0,500,500)):
        self.original = (240, 120)
        self.pointer = self.original
        self.events = []
        self.pressed = False
        self.reject = reject
        self.freeze = freeze
        self.freeze_direct = freeze_direct
        self.freeze_relative = freeze_relative
        self.relative_gain = relative_gain
        self.clip = clip

    def GetForegroundWindow(self):
        return 9

    def GetAsyncKeyState(self, key):
        return -32768 if self.pressed else 0

    def GetSystemMetrics(self, key):
        return {76: -500, 77: 0, 78: 1000, 79: 500}[key]

    def GetCursorPos(self, point):
        point._obj.x, point._obj.y = self.pointer
        return 1

    def GetClipCursor(self, rect):
        rect._obj.left,rect._obj.top,rect._obj.right,rect._obj.bottom = self.clip
        return 1

    def WindowFromPoint(self, point):
        return 12

    def GetAncestor(self, window, flags):
        return 9

    def SendInput(self, count, event, size):
        assert size == ct.sizeof(capture.Input)
        mouse = event._obj.mouse
        flag = mouse.dwFlags
        if self.reject and self.reject(flag, self.pressed):
            ct.set_last_error(5)
            return 0
        self.events.append(flag)
        if flag == capture.MOUSE_MOVE and not self.freeze:
            self.pointer = (-500 + mouse.dx*1000//65536, mouse.dy*500//65536)
        elif flag == capture.RELATIVE_MOVE and not self.freeze_relative:
            self.pointer = (self.pointer[0]+mouse.dx*self.relative_gain,self.pointer[1]+mouse.dy*self.relative_gain)
        elif flag == capture.LEFT_DOWN:
            self.pressed = True
        elif flag == capture.LEFT_UP:
            self.pressed = False
        return count

    def SetCursorPos(self, x, y):
        if not self.freeze_direct:
            self.pointer = (x, y)
        return 1


@skipUnless(os.name == "nt", "Windows input API")
class DragTests(TestCase):
    def drag(self, api):
        with patch.object(capture, "client_bounds", return_value=(-400, 20, 0, 400)), patch.object(capture, "sleep"):
            return capture.drag(api, 9, (20, 85), (20, 15), (100, 100), 0.1)

    def test_press_drag_release_and_return_readback(self):
        api = Desktop()
        report = self.drag(api)
        self.assertEqual(report, {"start":(-320,343), "end":(-320,77), "steps":16,"movement":"absolute_input"})
        self.assertEqual(api.events, [capture.MOUSE_MOVE,capture.LEFT_DOWN]+[capture.MOUSE_MOVE]*16+[capture.LEFT_UP])
        self.assertEqual(api.pointer, api.original)
        self.assertFalse(api.pressed)

    def test_rejected_move_releases_button_and_reports_phase(self):
        api = Desktop(reject=lambda flag, pressed: pressed and flag == capture.MOUSE_MOVE)
        with self.assertRaisesRegex(ValueError,"第 1 步.*错误码 5"):
            self.drag(api)
        self.assertEqual(api.events[-1],capture.LEFT_UP)
        self.assertFalse(api.pressed)

    def test_accepted_input_with_frozen_pointer_is_an_error(self):
        api = Desktop(freeze=True,freeze_direct=True,freeze_relative=True)
        with patch.object(capture,"monotonic",side_effect=count()), self.assertRaisesRegex(ValueError,"起点定位失败"):
            self.drag(api)
        self.assertNotIn(capture.LEFT_DOWN,api.events)

    def test_absolute_mismatch_uses_verified_screen_coordinates(self):
        api = Desktop(freeze=True)
        with patch.object(capture,"monotonic",side_effect=count()):
            report = self.drag(api)
        self.assertEqual(report,{"start":(-320,343),"end":(-320,77),"steps":16,"movement":"screen_position"})
        self.assertEqual(api.events,[capture.MOUSE_MOVE]*2+[capture.LEFT_DOWN,capture.LEFT_UP])
        self.assertEqual(api.pointer,api.original)

    def test_relative_feedback_handles_both_absolute_methods_stalling(self):
        api = Desktop(freeze=True,freeze_direct=True,relative_gain=4)
        with patch.object(capture,"monotonic",side_effect=count()):
            report = self.drag(api)
        self.assertEqual(report["movement"],"relative_input")
        self.assertTrue(all(abs(a-b)<=2 for a,b in zip(report["start"],(-320,343))))
        self.assertTrue(all(abs(a-b)<=2 for a,b in zip(report["end"],(-320,77))))
        self.assertFalse(api.pressed)

    def test_cursor_clip_rejects_target_before_sending_input(self):
        api = Desktop(clip=(-100,0,500,500))
        with self.assertRaisesRegex(ValueError,"起点.*鼠标限位"):
            self.drag(api)
        self.assertEqual(api.events,[])


class CatalogChangeTests(TestCase):
    def test_change_only_counts_card_list(self):
        initial = Image.new("RGB",(128,96),"black")
        next_frame = initial.copy()
        profile = {"reference":[128,96],"catalog":{"first_card":[40,30,20,10],
                   "stride":[22,12],"cols":2,"clip_top":27,"clip_bottom":60}}
        next_frame.paste("white",(0,0,30,96))
        self.assertEqual(catalog_change(initial,next_frame,profile),0)
        next_frame.paste("white",(40,27,61,60))
        self.assertEqual(catalog_change(initial,next_frame,profile),50)
