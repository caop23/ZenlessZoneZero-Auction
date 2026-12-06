from unittest import TestCase

from PIL import Image, ImageDraw

from auction.vision import catalog_cards, catalog_record_id


class CatalogLayoutTests(TestCase):
    def test_same_picture_can_identify_separate_shapes_or_prices(self):
        record = {"icon_key":"ab0123456789abcd","rarity":"S","category":"战术装备",
                  "cells":[[0,0],[1,0]],"value":170000}
        alternate_shape = {**record, "cells":[[0,0],[0,1]]}
        alternate_price = {**record, "value":200000}
        self.assertEqual(len({catalog_record_id(item) for item in (record, alternate_shape, alternate_price)}), 3)
        self.assertEqual(catalog_record_id({**record, "cells":record["cells"][::-1]}), catalog_record_id(record))

    def test_scroll_translation_is_measured_and_clipped_cards_are_excluded(self):
        layout = {"first_card":[10,28,100,64],"stride":[110,73],"cols":2,"rows":4,
                  "clip_top":20,"clip_bottom":235,"shape_lattice":[78,12,5,5,5]}
        frame = Image.new("RGB",(240,250),(9,9,9))
        draw = ImageDraw.Draw(frame)
        for row,top in enumerate((11,84,157,230)):
            for x in (10,120):
                draw.rectangle((x,top,x+99,top+63),fill=(108,108,108))
                draw.rectangle((x,top,x+99,top+19),fill=(40,40,40))
                draw.rectangle((x+76,top+10,x+80,top+14),fill=(226,226,226))
        self.assertEqual([(card[4],card[5]) for card in catalog_cards(frame,layout)],
                         [(1,1),(2,1),(1,2),(2,2)])
        self.assertEqual([card[1] for card in catalog_cards(frame,layout)],[84,84,157,157])
