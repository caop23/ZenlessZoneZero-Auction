import random
from threading import Event
from unittest import TestCase
from unittest.mock import MagicMock, patch

from PIL import Image

from auction import catalog_walk, vision
from auction import wheel_input
from auction.wheel_input import list_geometry, within


class AutoCatalogTests(TestCase):
    def test_overlap_does_not_merge_different_shapes_with_the_same_icon(self):
        before = {"id":"one","column":1,"bounds":[60,51,45,23],"cells":[[0,0]],"value":100,"warnings":[]}
        after = {**before,"id":"two","bounds":[60,20,45,23],"cells":[[0,0],[1,0]],"value":200}
        records = []
        first = catalog_walk.merge_page([], [before], 0, records, 1)
        catalog_walk.merge_page(first, [after], 31, records, 2)
        self.assertEqual([(item["id"], item["value"]) for item in records], [("one", 100), ("two", 200)])

    profile = {"reference":[128,96],"capture":{"delay":0,"settle":0.35},
               "catalog":{"first_card":[60,22,45,23],"stride":[0,31],
                          "cols":1,"clip_top":18,"clip_bottom":88}}
    bounds = (2560,0,5120,1440)

    def test_mouse_geometry_stays_inside_the_detected_catalog_on_second_monitor(self):
        region,point = catalog_walk.wheel_region(self.profile)
        area,target = list_geometry(self.bounds,region,point)
        self.assertTrue(within(target,area))
        self.assertGreater(target[0],2560)
        with self.assertRaisesRegex(ValueError,"滚动区域"):
            list_geometry(self.bounds,region,(0.1,0.05))

    def test_measures_shared_pixels_and_rejects_a_page_jump(self):
        first,second = self.images()
        self.assertEqual(vision.catalog_shift(first,first,self.profile),0)
        self.assertEqual(vision.catalog_shift(first,second,self.profile),31)
        self.assertIsNone(vision.catalog_shift(first,Image.new("RGB",first.size,"white"),self.profile))

    def test_wheel_is_withheld_if_windows_leaves_cursor_outside_the_list(self):
        mouse = wheel_input.CatalogMouse.__new__(wheel_input.CatalogMouse)
        mouse.hwnd,mouse.pid,mouse.ui = 10,20,MagicMock()
        mouse.ui.GetForegroundWindow.return_value = 10
        mouse.ui.GetAncestor.return_value = 10
        mouse.target = MagicMock(return_value=((4000,200,4700,1100),(4300,600)))
        mouse.position = MagicMock(return_value=(3800,600))
        with (patch.object(wheel_input,"target_pid",return_value=20),
              patch.object(wheel_input.ct,"set_last_error",create=True),
              patch.object(wheel_input,"monotonic",side_effect=[0,1])):
            with self.assertRaisesRegex(ValueError,"滚轮未发送"):
                mouse.scroll()
        mouse.ui.SendInput.assert_not_called()

    def test_one_helper_collects_past_overlap_until_screen_is_stationary(self):
        first,second = self.images()
        def card(identifier,y):
            return {"id":identifier,"value":100,"column":1,"bounds":[60,y,45,23],"warnings":[]}
        initial = {"records":[card("first",20),card("shared",51)],"elapsed_ms":8,"warnings":[]}
        next_frame = {"records":[card("different-screenshot-id",20),card("new",51)],"elapsed_ms":9,"warnings":[]}
        helper = MagicMock()
        helper.__enter__.return_value = helper
        helper.advance.side_effect = lambda: {"position":[4290,500]}
        with (
            patch.object(catalog_walk,"target_pid"),
            patch.object(catalog_walk.capture,"await_window"),
            patch.object(catalog_walk.capture,"capture",side_effect=(first,second,second,second)),
            patch.object(catalog_walk.vision,"resolve_catalog",return_value=(first,self.profile["catalog"],[])),
            patch.object(catalog_walk.vision,"scan_catalog",side_effect=(initial,next_frame)),
            patch.object(catalog_walk,"WheelSession",return_value=helper) as start,
            patch.object(catalog_walk,"sleep"),
        ):
            result = catalog_walk.run(10,self.profile,10,lambda message: None,Event())
        start.assert_called_once()
        helper.start.assert_called_once()
        self.assertEqual(helper.advance.call_count,3)
        self.assertEqual(result["finish"],"static")
        self.assertEqual([row["id"] for row in result["records"]],["first","shared","new"])

    @staticmethod
    def images():
        random_generator = random.Random(138)
        initial = Image.frombytes("L",(128,96),bytes(random_generator.randrange(0,255) for _ in range(128*96))).convert("RGB")
        moved = Image.new("RGB",initial.size,"black")
        moved.paste(initial.crop((0,31,128,96)),(0,0))
        return initial,moved
