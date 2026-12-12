import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "APP"))
from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from filmcrop.gui.image_view import ImageView


class QuadViewTest(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        v = self.v = ImageView()
        v.resize(820, 420)
        v.show()
        self.addCleanup(v.close)
        v._pixmap_item.setPixmap(QPixmap(800, 400))
        v.scene().setSceneRect(QRectF(0, 0, 800, 400))
        v.reset_zoom()
        self.f = dict(left=80, right=320, top=80, bottom=320,
                      corners=[[80,80],[320,120],[280,320],[120,280]])
        self.done = []
        v.set_frame_overlays([self.f, dict(left=450,right=700,top=80,bottom=320)],
                             on_frame_released=lambda i, **kw: self.done.append(kw))
        self.canvas = v.viewport()
        self.left = Qt.MouseButton.LeftButton

    def drag(self, a, b, cancel=False):
        QTest.mousePress(self.canvas, self.left, pos=self.v.mapFromScene(*a))
        QTest.mouseMove(self.canvas, self.v.mapFromScene(*b))
        if cancel:
            self.assertNotEqual(self.f["corners"][0], [80,80])
            QTest.keyClick(self.v, Qt.Key.Key_Escape)
        QTest.mouseRelease(self.canvas, self.left, pos=self.v.mapFromScene(*b))

    def test_corner(self):
        self.assertFalse(self.v._frame_items[0].contains(QPointF(310,90)))
        self.drag((80,80),(120,100))
        self.assertAlmostEqual(self.f["corners"][0][0], 120, delta=1)
        self.assertEqual(self.f["corners"][1], [320,120])
        self.assertEqual(self.done[0]["previous_frame"]["corners"][0], [80,80])

    def test_edge(self):
        self.drag((200,100),(200,140))
        for i, y in enumerate([120,160,320,280]):
            self.assertAlmostEqual(self.f["corners"][i][1], y, delta=1)

    def test_move_cancel(self):
        self.drag((200,200),(240,240),True)
        self.assertFalse(self.done)
        self.assertEqual(self.f["corners"][0], [80,80])
        self.drag((200,200),(40,200))
        self.assertAlmostEqual(self.f["corners"][0][0], 0)
        self.assertAlmostEqual(self.f["corners"][1][0], 240)

    def test_focus(self):
        focus, preview = [], []
        self.v.focus_changed.connect(focus.append)
        self.v.preview_requested.connect(preview.append)
        QTest.mouseDClick(self.canvas,self.left,pos=self.v.mapFromScene(200,200))
        self.assertGreater(self.v.transform().m11(), 1)
        for key in (Qt.Key.Key_Right, Qt.Key.Key_Space, Qt.Key.Key_Left, Qt.Key.Key_Escape):
            QTest.keyClick(self.v,key)
        self.assertEqual(focus,[0,1,0,-1])
        self.assertEqual(preview,[1])

    def test_photo(self):
        card = self.f["corners"]
        self.f.update(cropTarget="photo", photoBox=[[120,120],[260,120],[260,240],[120,240]])
        self.v.update_frame_geometry(0)
        self.drag((120,120),(140,140))
        self.assertAlmostEqual(self.f["photoBox"][0][0],140,delta=1)
        self.assertEqual(self.f["corners"],card)

    def test_rectangle_pan(self):
        self.drag((550,200),(590,240))
        frame = self.v._frame_items[1].frame_data()
        self.assertAlmostEqual(frame["left"], 490, delta=1)
        self.assertEqual(frame["right"] - frame["left"], 250)
