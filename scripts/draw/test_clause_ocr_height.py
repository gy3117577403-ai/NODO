import unittest

import cv2
import numpy as np

from clause_ocr_height import _height_strips


class TestCabinetHeightLine(unittest.TestCase):
    def drawing(self, outer=True):
        image = np.full((700, 900), 255, np.uint8)
        cv2.line(image, (140, 112), (600, 112), 0, 2)
        cv2.rectangle(image, (140, 165), (600, 565), 0, 2)
        cv2.rectangle(image, (164, 190), (576, 540), 0, 2)
        cv2.line(image, (690, 190), (690, 540), 0, 2)
        cv2.line(image, (576, 190), (690, 190), 0, 2)
        cv2.line(image, (576, 540), (690, 540), 0, 2)
        if outer:
            cv2.line(image, (737, 165), (737, 565), 0, 2)
            cv2.line(image, (600, 165), (737, 165), 0, 2)
            cv2.line(image, (600, 565), (737, 565), 0, 2)
        return image

    def test_height_label_follows_outer_dimension_line(self):
        width_mark = (348 / 900, 88 / 700, 44 / 900, 23 / 700)
        strips = _height_strips(self.drawing(), width_mark)
        self.assertEqual(len(strips), 2)
        self.assertTrue(all(700 < left < right < 780 for left, _top, right, _bottom in strips))

    def test_inner_annotation_alone_is_not_used(self):
        width_mark = (348 / 900, 88 / 700, 44 / 900, 23 / 700)
        self.assertEqual(_height_strips(self.drawing(outer=False), width_mark), [])


if __name__ == '__main__':
    unittest.main()
