import ctypes
from ctypes import wintypes
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from auction import capture


class Desktop:
    game, browser = 10, 20

    def __init__(self):
        self.rects = {self.game: (-1600, 0, 0, 900), self.browser: (0, 0, 1600, 900)}
        self.monitors = [(-1600, 0, 0, 900), (0, 0, 1600, 900)]
        self.order = [self.browser, self.game]
        self.minimized, self.hidden, self.cloaked = set(), set(), set()
        self.focus = self.browser

    @staticmethod
    def monitor_callback(fn):
        return fn

    def EnumDisplayMonitors(self, dc, bounds, callback, data):
        for i, area in enumerate(self.monitors):
            if not callback(i, dc, ctypes.pointer(wintypes.RECT(*area)), data):
                break
        return True

    def GetClientRect(self, hwnd, rect):
        l, t, r, b = self.rects[hwnd]
        rect._obj.right, rect._obj.bottom = r-l, b-t
        return True

    def ClientToScreen(self, hwnd, origin):
        origin._obj.x, origin._obj.y = self.rects[hwnd][:2]
        return True

    def IsWindow(self, hwnd):
        return hwnd in self.rects

    def IsWindowVisible(self, hwnd):
        return hwnd not in self.hidden

    def IsIconic(self, hwnd):
        return hwnd in self.minimized

    def GetForegroundWindow(self):
        return self.focus

    def GetTopWindow(self, _):
        return self.order[0]

    def GetWindow(self, hwnd, rule):
        assert rule == 2
        next_index = self.order.index(hwnd) + 1
        return self.order[next_index] if next_index < len(self.order) else None

    def dwm_attribute(self, hwnd, attribute, pointer, size):
        if attribute == capture.DWMWA_EXTENDED_FRAME_BOUNDS:
            rect = pointer._obj
            rect.left, rect.top, rect.right, rect.bottom = self.rects[hwnd]
        elif attribute == capture.DWMWA_CLOAKED:
            pointer._obj.value = int(hwnd in self.cloaked)
        else:
            raise AssertionError(attribute)
        return 0


class VisibleCaptureTests(TestCase):
    def test_transient_windows_grab_failure_recovers_with_or_without_focus(self):
        api = Desktop()
        for focus in (api.game, api.browser):
            api.focus = focus
            with self.subTest(focus=focus), patch.object(capture.ImageGrab, "grab", side_effect=[
                    OSError("screen grab failed"), Image.new("RGB",(10,10))]):
                self.assertIsNone(capture.capture_live(api, api.game))
                self.assertIsNotNone(capture.capture_live(api, api.game))

    def test_game_and_web_side_by_side_or_on_separate_monitors(self):
        api = Desktop()
        for game, browser in [
                ((-1600,0,0,900), (0,0,1600,900)),
                ((0,0,700,450), (700,0,1600,900)),
                ((-600,0,600,600), (600,0,1600,900))]:
            api.rects = {api.game: game, api.browser: browser}
            with self.subTest(game=game), patch.object(capture.ImageGrab, "grab", return_value=Image.new("RGB",(8,8))) as grab:
                image = capture.capture_live(api, api.game)
                self.assertIsNotNone(image)
                grab.assert_called_once_with(bbox=game, all_screens=True)
                self.assertEqual(api.focus, api.browser)
                with self.assertRaisesRegex(ValueError, "不在前台"):
                    capture.capture(api, api.game)

    def test_full_or_one_pixel_cover_minimized_or_hidden_is_skipped(self):
        api = Desktop()
        with patch.object(capture.ImageGrab, "grab") as grab:
            for rectangle in [api.rects[api.game], (-1, 0, 100, 100)]:
                api.rects[api.browser] = rectangle
                self.assertIsNone(capture.capture_live(api, api.game))
            api.rects[api.browser] = (10,10,20,20)
            for blocked in (api.minimized, api.hidden, api.cloaked):
                blocked.add(api.game)
                self.assertIsNone(capture.capture_live(api, api.game))
                blocked.remove(api.game)
            api.rects[api.game] = (-1601,0,0,900)
            self.assertIsNone(capture.capture_live(api, api.game))
            api.rects[api.game] = (-10,10,10,20)
            api.monitors = [(-1600,0,-1,900), (1,0,1600,900)]
            self.assertIsNone(capture.capture_live(api, api.game))
            grab.assert_not_called()

    def test_ignore_windows_on_other_virtual_desktops_and_behind_game(self):
        api = Desktop()
        api.rects[api.browser] = api.rects[api.game]
        api.cloaked.add(api.browser)
        self.assertEqual(capture.unobstructed_bounds(api, api.game), api.rects[api.game])
        api.cloaked.clear()
        api.order.reverse()
        self.assertEqual(capture.unobstructed_bounds(api, api.game), api.rects[api.game])

    def test_window_moving_or_covered_during_capture_discards_the_image(self):
        for moving in (False, True):
            api = Desktop()
            def change_during_grab(**unused):
                if moving:
                    api.rects[api.game] = (-1500,0,-100,900)
                else:
                    api.rects[api.browser] = (-50,0,900,500)
                return Image.new("RGB",(8,8))
            with self.subTest(moving=moving), patch.object(capture.ImageGrab, "grab", side_effect=change_during_grab):
                self.assertIsNone(capture.capture_live(api, api.game))

    def test_foreground_uses_original_capture_and_discards_on_focus_loss(self):
        api = Desktop()
        api.focus = api.game
        with patch.object(capture, "unobstructed_bounds", side_effect=AssertionError("unexpected slow path")):
            with patch.object(capture, "capture", return_value=Image.new("RGB", (1,1))):
                self.assertIsNotNone(capture.capture_live(api, api.game))
            def lose_focus(*unused):
                api.focus = api.browser
                return Image.new("RGB", (1,1))
            with patch.object(capture, "capture", side_effect=lose_focus):
                self.assertIsNone(capture.capture_live(api, api.game))
