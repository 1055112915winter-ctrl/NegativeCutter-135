import unittest

from negativecutter_captureone.geometry import CaptureOneCrop, CaptureOnePlan
from negativecutter_captureone.protocol import render_error, render_tsv


class ProtocolTests(unittest.TestCase):
    def test_tsv_protocol_is_stable_and_apple_script_friendly(self):
        plan = CaptureOnePlan(
            crops=(CaptureOneCrop(1, 500, 375, 600, 150),),
            rotation=1.25,
            detector_width=1000,
            detector_height=500,
            capture_one_width=1000,
            capture_one_height=500,
            metadata_orientation=1,
            applied_orientation=1,
        )
        self.assertEqual(
            render_tsv(plan).splitlines(),
            [
                "NEGATIVECUTTER\t1",
                "SUMMARY\t1\t1.25\t1\t1",
                "FRAME\t1\t500\t375\t600\t150",
                "END",
            ],
        )

    def test_error_protocol_removes_record_separators(self):
        self.assertEqual(render_error("Type", "first\tsecond\nthird"), "ERROR\tType\tfirst second third")


if __name__ == "__main__":
    unittest.main()
