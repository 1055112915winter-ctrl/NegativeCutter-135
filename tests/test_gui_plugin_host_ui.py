import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class HostUI(unittest.TestCase):
    def test_crop_review_sidebar(self):
        plugin = ROOT / "NegativeCutter-135.lrplugin"
        preview = (plugin / "PreviewAgent.lua").read_text(encoding="utf-8")
        assert 'local contents = f:row {' in preview
        assert preview.index('f:picture {') < preview.index('边界微调 · px')
        for side in ("top", "bottom", "left", "right"):
            assert f'bind "{side}Px"' in preview
        settings = (plugin / "RecognitionWorkflow.lua").read_text(encoding="utf-8")
        assert 'title = "复核"' in settings


    def test_dust_scope_and_outcomes(self):
        source = (ROOT / "NegativeCutter-Dust.lrplugin/DustWorkflow.lua").read_text(encoding="utf-8")
        scope = source.split("检测范围")[-1].split("灵敏度")[0]
        assert scope.count("f:checkbox") == 2 and scope.count("f:row") == 1
        assert "独立 App" not in source
        for status in ("已取消", "部分失败", "修复失败"):
            assert status in source


    def test_capture_one_short_notification_with_full_log(self):
        source = (ROOT / "NegativeCutter-CaptureOne/scripts/worker.applescript").read_text(encoding="utf-8")
        assert 'set summaryText to "已创建 "' in source
        assert "display notification summaryText" in source
        assert "display dialog" not in source
        assert "quoted form of logSummary" in source
