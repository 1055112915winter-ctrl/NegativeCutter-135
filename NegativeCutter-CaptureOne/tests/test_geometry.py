import unittest

from negativecutter_captureone.geometry import (
    GeometryError,
    build_plan,
    choose_orientation,
    safe_rotation,
    transform_rect,
)


class GeometryTests(unittest.TestCase):
    def detection(self, angle=0.0):
        return {
            "frameCount": 1,
            "sourceWidth": 1000,
            "sourceHeight": 500,
            "cropAngle": angle,
            "needsReview": False,
            "frames": [
                {
                    "index": 1,
                    "relativeTop": 0.1,
                    "relativeBottom": 0.4,
                    "relativeLeft": 0.2,
                    "relativeRight": 0.8,
                }
            ],
        }

    def test_identity_crop_converts_top_origin_to_capture_one_bottom_origin(self):
        plan = build_plan(self.detection(), 1000, 500, metadata_orientation=1)
        self.assertEqual(plan.applied_orientation, 1)
        self.assertEqual(plan.crops[0].as_dict(), {
            "index": 1,
            "centerX": 500,
            "centerY": 375,
            "width": 600,
            "height": 150,
        })

    def test_swapped_dimensions_require_unambiguous_orientation(self):
        with self.assertRaisesRegex(GeometryError, "does not identify"):
            choose_orientation(1000, 500, 500, 1000, None)
        self.assertEqual(choose_orientation(1000, 500, 500, 1000, 6), 6)

    def test_same_dimensions_still_apply_half_turn_metadata(self):
        self.assertEqual(choose_orientation(1000, 500, 1000, 500, 3), 3)
        plan = build_plan(self.detection(), 1000, 500, metadata_orientation=3)
        self.assertEqual(plan.crops[0].as_dict(), {
            "index": 1,
            "centerX": 500,
            "centerY": 125,
            "width": 600,
            "height": 150,
        })

    def test_orientation_6_maps_clockwise_crop(self):
        plan = build_plan(self.detection(angle=1.25), 500, 1000, metadata_orientation=6)
        self.assertEqual(plan.rotation, -1.25)
        self.assertEqual(plan.crops[0].as_dict(), {
            "index": 1,
            "centerX": 125,
            "centerY": 500,
            "width": 150,
            "height": 600,
        })

    def test_orientation_7_maps_transverse_crop(self):
        plan = build_plan(self.detection(), 500, 1000, metadata_orientation=7)
        self.assertEqual(plan.crops[0].as_dict(), {
            "index": 1,
            "centerX": 375,
            "centerY": 500,
            "width": 150,
            "height": 600,
        })

    def test_all_exif_transforms_remain_valid(self):
        rect = (0.1, 0.4, 0.2, 0.8)
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                top, bottom, left, right = transform_rect(rect, orientation)
                self.assertLess(top, bottom)
                self.assertLess(left, right)
                self.assertGreaterEqual(top, 0)
                self.assertLessEqual(bottom, 1)

    def test_rotation_safety_matches_lightroom_contract(self):
        self.assertEqual(safe_rotation(0.5, 1), 0.0)
        self.assertEqual(safe_rotation(-0.49, 1), 0.0)
        self.assertEqual(safe_rotation(3.01, 1), 0.0)
        self.assertEqual(safe_rotation(float("nan"), 1), 0.0)
        self.assertEqual(safe_rotation(1.2, 1), 1.2)
        self.assertEqual(safe_rotation(1.2, 5), -1.2)

    def test_review_result_is_rejected(self):
        detection = self.detection()
        detection["needsReview"] = True
        with self.assertRaisesRegex(GeometryError, "manual review"):
            build_plan(detection, 1000, 500, 1)


if __name__ == "__main__":
    unittest.main()
