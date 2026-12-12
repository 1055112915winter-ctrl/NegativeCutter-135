"""Property tests for the polaroid batch pipeline and its dialog (P2-6/P2-7).

P2-6 (71fb7a9/bfc3572, scripts/process_polaroid_batch.py):
  generators cover error kind x allow_review x frames present/absent x
  requested mode subsets; the invariants are that a low-confidence error
  frame still produces review outputs when review frames are allowed
  (and fails without any output when they are not), and that the set of
  output directories created by main() is exactly the requested modes.

P2-7 (146bf87, APP/filmcrop/gui/batch_dialog.py):
  with LaMa installed or missing, the "lines" checkbox stays enabled so
  the classical fallback remains selectable.
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "APP"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from hypothesis import assume, given, settings
from hypothesis import strategies as st

_spec = importlib.util.spec_from_file_location(
    "process_polaroid_batch", ROOT / "scripts" / "process_polaroid_batch.py")
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)

MODES = pb.MODES


def _args(modes, allow_review):
    return types.SimpleNamespace(
        modes=list(modes), allow_review=allow_review, force=True,
        sensitivity=30, quality=95, protect_ring_std=6.0,
        dark_threshold_scale=0.45, dust_passes=1, hairs=False,
        tilted_min_dev=4.5, tilted_min_span_ratio=0.15,
        tilted_min_strength=7.5, lama_flat_range=22.0, lama_chunk=1024,
        detect_timeout=60, dust_timeout=60,
    )


def _frame():
    return {"index": 1, "top": 4, "bottom": 28, "left": 4, "right": 28,
            "photoBox": {"left": 8, "top": 8, "right": 24, "bottom": 20}}


def _crop_and_save(source, frames, crop_dir, fmt="png", crop_target=None):
    crop_dir = Path(crop_dir)
    crop_dir.mkdir(parents=True, exist_ok=True)
    path = crop_dir / "crop_1.png"
    Image.new("RGB", (24, 16), (120, 130, 140)).save(path)
    return [str(path)]


def _dust(engine, crop, output, sensitivity, timeout, protect, dark):
    shutil.copyfile(crop, output)
    return {"ok": True, "spotCount": 0, "maskedPixels": 0,
            "stripeBands": 0, "stripePixels": 0}, None


def _run_process(case):
    """Run _process_source with stubbed engine/export/dust/review stages.

    ``case`` is (error, frames_present, allow_review, modes).
    Returns (record, out_root) inside a live TemporaryDirectory context
    supplied by the caller via the returned cleanup.
    """
    error, frames_present, allow_review, modes = case
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    source = root / "scan.jpg"
    Image.new("RGB", (32, 32), (90, 90, 90)).save(source)
    out_root = root / "out"
    out_root.mkdir()
    stage_root = root / "stage"
    detection = {"error": error, "frameCount": 1 if frames_present else 0,
                 "frames": [_frame()] if frames_present else [],
                 "debug": {"elapsedSeconds": 0.01}}
    review = {"error": error, "frameCount": 1, "frames": [_frame()],
              "debug": {"elapsedSeconds": 0.01}}

    def fake_detect(engine, src, timeout):
        return detection, None

    def fake_analyze(*a, **kw):
        return review

    with patch.object(pb, "_detect", fake_detect), \
            patch.object(pb, "_dust", _dust), \
            patch.object(pb, "crop_and_save", _crop_and_save), \
            patch("negativecutter_core.detector.analyze_image", fake_analyze):
        record = pb._process_source(
            source, _args(modes, allow_review), out_root, stage_root,
            Path("engine"), None, {}, lama=None)
    return tmp, record, out_root


class BatchScriptPropertyTests(unittest.TestCase):
    @given(
        error=st.one_of(st.none(), st.sampled_from(
            ["low confidence", "detection failed", "engine timeout"])),
        frames_present=st.booleans(),
        allow_review=st.booleans(),
        modes=st.sets(st.sampled_from(["photo", "card"]), min_size=1),
    )
    @settings(max_examples=40, deadline=None)
    def test_error_frames_review_gate(self, error, frames_present,
                                      allow_review, modes):
        # Sweep scope (mission invariant, 71fb7a9): a detection carries
        # frames.  A low-confidence error is accepted only when review
        # frames are allowed; without review it fails with zero outputs.
        # The (no frames + error + allow_review) combination is NOT part
        # of this sweep: production replaces the whole detection with
        # stub review frames there (process_polaroid_batch.py:117-127),
        # which is a different mechanism pinned by the named test below.
        assume(frames_present)
        tmp, record, out_root = _run_process(
            (error, frames_present, allow_review, modes))
        with tmp:
            accepted = error is None or allow_review
            if accepted:
                self.assertEqual(record["status"], "done",
                                 f"record={record}")
                for mode in modes:
                    entries = record["modes"][mode]
                    self.assertEqual(len(entries), 1)
                    final = out_root / MODES[mode] / entries[0]["file"]
                    self.assertTrue(final.is_file())
            else:
                self.assertEqual(record["status"], "failed")
                self.assertTrue(record["errors"])
                for mode in modes:
                    self.assertEqual(record["modes"][mode], [])
                jpgs = [p for p in out_root.rglob("*.jpg")]
                self.assertEqual(jpgs, [])

    def test_empty_detection_with_error_is_replaced_by_review_frames(self):
        # Named pin for the combination carved out of the sweep above:
        # no frames + error + allow_review.  Production discards the
        # empty detection wholesale and substitutes core review frames
        # (process_polaroid_batch.py:117-127), clearing the error — so
        # outputs come from the review frames, not from accepting the
        # errored detection itself.  Without allow_review the same input
        # fails with zero outputs.
        for allow_review in (True, False):
            tmp, record, out_root = _run_process(
                ("low confidence", False, allow_review, {"photo", "card"}))
            with tmp:
                if allow_review:
                    self.assertEqual(record["status"], "done")
                    for mode in ("photo", "card"):
                        entries = record["modes"][mode]
                        self.assertEqual(len(entries), 1)
                        final = out_root / MODES[mode] / entries[0]["file"]
                        self.assertTrue(final.is_file())
                else:
                    self.assertEqual(record["status"], "failed")
                    self.assertTrue(record["errors"])
                    self.assertEqual(
                        [p for p in out_root.rglob("*.jpg")], [])


class BatchDirCreationPropertyTests(unittest.TestCase):
    @given(modes=st.sets(st.sampled_from(["photo", "card"])))
    @settings(max_examples=8, deadline=None)
    def test_only_requested_mode_directories_are_created(self, modes):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_dir = root / "in"
            input_dir.mkdir()
            output_dir = root / "out"
            engine = root / "engine"
            engine.write_text("stub")
            stage = root / "stage"
            modes_arg = ",".join(sorted(modes))
            argv = ["process_polaroid_batch.py",
                    "--input-dir", str(input_dir),
                    "--output-dir", str(output_dir),
                    "--engine", str(engine),
                    "--stage-dir", str(stage),
                    "--modes", modes_arg]
            with patch.object(sys, "argv", argv):
                self.assertEqual(pb.main(), 0)
            created = {p.name for p in output_dir.iterdir() if p.is_dir()}
            self.assertEqual(created, {MODES[m] for m in modes})

    def test_unknown_modes_create_no_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_dir = root / "in"
            input_dir.mkdir()
            output_dir = root / "out"
            engine = root / "engine"
            engine.write_text("stub")
            argv = ["process_polaroid_batch.py",
                    "--input-dir", str(input_dir),
                    "--output-dir", str(output_dir),
                    "--engine", str(engine),
                    "--stage-dir", str(root / "stage"),
                    "--modes", "bogus"]
            with patch.object(sys, "argv", argv):
                self.assertEqual(pb.main(), 0)
            created = {p.name for p in output_dir.iterdir() if p.is_dir()}
            self.assertEqual(created, set())


class BatchDialogLamaPropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    @given(installed=st.booleans())
    @settings(max_examples=4, deadline=None)
    def test_lines_checkbox_always_enabled(self, installed):
        from filmcrop.gui import batch_dialog as dialog_mod
        with patch.object(dialog_mod.lama_component, "is_installed",
                          return_value=installed):
            dialog = dialog_mod.BatchDialog()
            try:
                self.assertTrue(dialog._lines_check.isEnabled())
                dialog._lines_check.setChecked(True)
                self.assertTrue(dialog._lines_check.isChecked())
                dialog._lines_check.setChecked(False)
                self.assertFalse(dialog._lines_check.isChecked())
                # Re-entering the idle state refreshes the LaMa hint but
                # must not disable the checkbox.
                dialog._set_running(False)
                self.assertTrue(dialog._lines_check.isEnabled())
            finally:
                dialog.close()


if __name__ == "__main__":
    unittest.main()
