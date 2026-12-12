"""Property tests for the zoom gesture cluster and isHorizontal parsing.

P2-8 (86fec6b..28fbb0b cluster; final state after af5e3d9/a3a0bb5/0c17e9e):
  generators cover zoom factors, scrollPhase wheel events and pinch
  gesture sequences.  The shipped behaviour is: zoom is clamped to
  [_min_zoom, _max_zoom] on every path through _apply_zoom_factor;
  wheel/gesture events are not handled by ImageView (native paths own
  them), so a scrollPhase wheel event and a pinch gesture leave _zoom
  untouched; DraggableFrameItem drags never shrink a frame below
  MIN_FRAME_SIZE.

P2-9 (94ecddb): generators cover debug.isHorizontal bool/missing x
  W>=H / W<H.  The Python mirror below re-implements the exact lift
  rule of ProcessAgent.parseJSON for fast hypothesis sweeps; the real
  Lua path is exercised by NegativeCutter-135.lrplugin/tests/
  test_property_parse.lua through scripts/run_lua_test.py.
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "APP"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from hypothesis import given, settings, HealthCheck
from hypothesis import strategies as st

MIN_ZOOM = 0.05
MAX_ZOOM = 8.0


def _parse_is_horizontal_mirror(debug_value, width, height):
    """Mirrors ProcessAgent.parseJSON's lift rule exactly."""
    if isinstance(debug_value, bool):
        return debug_value
    return width >= height


class ZoomClampPropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _view(self):
        from filmcrop.gui.image_view import ImageView
        view = ImageView()
        self.addCleanup(view.close)
        return view

    @given(factors=st.lists(
        st.one_of(st.floats(min_value=1e-6, max_value=1e6,
                            allow_nan=False, allow_infinity=False),
                  st.sampled_from([0.0, -1.0, 1.25, 0.8])),
        min_size=1, max_size=24))
    @settings(max_examples=60, deadline=None,
              suppress_health_check=[HealthCheck.too_slow])
    def test_zoom_factor_sequences_stay_clamped(self, factors):
        view = self._view()
        for factor in factors:
            view._apply_zoom_factor(factor)
            self.assertGreaterEqual(view._zoom, view._min_zoom)
            self.assertLessEqual(view._zoom, view._max_zoom)
            self.assertEqual(view._min_zoom, MIN_ZOOM)
            self.assertEqual(view._max_zoom, MAX_ZOOM)
        for _ in range(40):
            view.zoom_in()
            self.assertLessEqual(view._zoom, MAX_ZOOM)
        self.assertEqual(view._zoom, MAX_ZOOM)
        for _ in range(60):
            view.zoom_out()
            self.assertGreaterEqual(view._zoom, MIN_ZOOM)
        self.assertEqual(view._zoom, MIN_ZOOM)

    @given(phase=st.sampled_from(["ScrollBegin", "ScrollUpdate",
                                   "ScrollEnd", "NoScrollPhase"]),
           angle=st.integers(min_value=-480, max_value=480))
    @settings(max_examples=24, deadline=None)
    def test_scroll_phase_wheel_events_do_not_zoom(self, phase, angle):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        view = self._view()
        before = view._zoom
        event = QWheelEvent(
            QPointF(10, 10), QPointF(10, 10), QPoint(0, 0),
            QPoint(0, angle), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            getattr(Qt.ScrollPhase, phase), False)
        view.wheelEvent(event)
        self.assertEqual(view._zoom, before)

    @given(values=st.lists(
        st.floats(min_value=0.0, max_value=10.0, allow_nan=False,
                  allow_infinity=False), min_size=1, max_size=12))
    @settings(max_examples=24, deadline=None)
    def test_pinch_gesture_sequence_does_not_zoom(self, values):
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QNativeGestureEvent, QPointingDevice
        view = self._view()
        before = view._zoom
        device = QPointingDevice.primaryPointingDevice()
        for step, value in enumerate(values):
            event = QNativeGestureEvent(
                Qt.NativeGestureType.ZoomNativeGesture, device, 2,
                QPointF(0, 0), QPointF(0, 0), QPointF(0, 0),
                value, QPointF(0, 0))
            handled = view.event(event)
            # Per-step pin: gesture handling was removed (0c17e9e), so
            # every pinch step must leave _zoom untouched — a mid-sequence
            # zoom that later returned to the start value would otherwise
            # pass a final-state-only check.
            self.assertEqual(view._zoom, before,
                             f"pinch step {step} (value={value}) zoomed")
            self.assertFalse(handled)
            self.assertGreaterEqual(view._zoom, MIN_ZOOM)
            self.assertLessEqual(view._zoom, MAX_ZOOM)
        self.assertEqual(view._zoom, before)


class MinFrameSizePropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    @given(edge=st.sampled_from(["top", "bottom", "left", "right",
                                  "tl", "tr", "bl", "br"]),
           dx=st.integers(min_value=-400, max_value=400),
           dy=st.integers(min_value=-400, max_value=400),
           width=st.integers(min_value=40, max_value=300),
           height=st.integers(min_value=40, max_value=300))
    @settings(max_examples=60, deadline=None)
    def test_drag_never_shrinks_below_min_frame_size(self, edge, dx, dy,
                                                     width, height):
        from PyQt6.QtCore import QPointF
        from filmcrop.gui.frame_item import DraggableFrameItem, MIN_FRAME_SIZE

        frame = {"left": 50, "top": 50, "right": 50 + width,
                 "bottom": 50 + height}
        item = DraggableFrameItem(frame, 0, lambda f: None)
        self.addCleanup(item.scene().removeItem, item) \
            if item.scene() else None
        item._drag_edge = edge
        item._drag_start_pos = QPointF(50, 50)
        item._drag_start_frame = dict(frame)
        item._drag_start_values = {
            "top": frame["top"], "bottom": frame["bottom"],
            "left": frame["left"], "right": frame["right"],
        }
        move = unittest.mock.Mock()
        move.scenePos.return_value = QPointF(50 + dx, 50 + dy)
        item.mouseMoveEvent(move)
        self.assertGreaterEqual(frame["right"] - frame["left"],
                                MIN_FRAME_SIZE)
        self.assertGreaterEqual(frame["bottom"] - frame["top"],
                                MIN_FRAME_SIZE)
        item._drag_edge = None


class IsHorizontalMirrorPropertyTests(unittest.TestCase):
    @given(debug=st.one_of(st.none(), st.booleans(),
                            st.sampled_from(["yes", 1, 0, 1.5])),
           width=st.integers(min_value=0, max_value=10000),
           height=st.integers(min_value=0, max_value=10000))
    @settings(max_examples=120, deadline=None)
    def test_mirror_lift_rule(self, debug, width, height):
        expected = debug if isinstance(debug, bool) else width >= height
        self.assertEqual(_parse_is_horizontal_mirror(debug, width, height),
                         expected)

    def test_lua_mirror_file_exists(self):
        lua_test = (ROOT / "NegativeCutter-135.lrplugin" / "tests"
                    / "test_property_parse.lua")
        self.assertTrue(lua_test.is_file())


class IsHorizontalLuaPropertyTests(unittest.TestCase):
    """Real-Lua gate: run the same generators through luajit when the
    bundled-library runner can find a LuaJIT; skip (not fake-pass) when
    no LuaJIT exists.  The mirror above never substitutes for this."""

    def test_real_lua_parse_path(self):
        script = (ROOT / "NegativeCutter-135.lrplugin" / "tests"
                  / "test_property_parse.lua")
        runner = ROOT / "scripts" / "run_lua_test.py"
        result = subprocess.run(
            [sys.executable, str(runner), str(script)],
            capture_output=True, text=True, timeout=120)
        if result.returncode == 1 and "LuaJIT unavailable" in \
                (result.stderr + result.stdout):
            self.skipTest("no LuaJIT on this machine; mirror only")
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
