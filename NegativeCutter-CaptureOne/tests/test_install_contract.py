import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install.sh"


class InstallContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = INSTALLER.read_text(encoding="utf-8")

    def test_installer_preserves_runtime_and_runs_gates_before_swap(self):
        self.assertIn('if [ -x "$PLUGIN_ROOT/engine/NegativeCutter" ]', self.source)
        self.assertIn('/usr/bin/ditto "$ENGINE_SOURCE" "$STAGED_ROOT/engine"', self.source)
        self.assertIn("codesign --verify --deep --strict", self.source)
        self.assertLess(
            self.source.index('"$STAGED_ROOT/engine/NegativeCutter" --self-test'),
            self.source.index('mv "$STAGED_ROOT" "$TARGET_ROOT"'),
        )
        self.assertLess(
            self.source.index("osacompile -o"),
            self.source.index('mv "$STAGED_ROOT" "$TARGET_ROOT"'),
        )

    def test_installer_restores_backups_until_commit(self):
        for required in (
            "INSTALL_COMMITTED=0",
            'if [ "$INSTALL_COMMITTED" -ne 1 ]',
            'mv "$SCRIPT_BACKUP" "$SCRIPT_TARGET"',
            'mv "$LEGACY_SCRIPT_BACKUP" "$LEGACY_SCRIPT_TARGET"',
            'mv "$TARGET_BACKUP" "$TARGET_ROOT"',
            "INSTALL_COMMITTED=1",
        ):
            with self.subTest(required=required):
                self.assertIn(required, self.source)

    def test_existing_targets_are_backed_up_not_deleted(self):
        self.assertIn(".backup-$TIMESTAMP", self.source)
        self.assertNotIn('rm -rf -- "$TARGET_ROOT"', self.source)
        self.assertNotIn('rm -f -- "$SCRIPT_TARGET"', self.source)
        self.assertIn("NegativeCutter Capture One Legacy Menu.backup-$TIMESTAMP.scpt", self.source)

    def test_release_payload_engine_is_preferred_over_checkout_fallback(self):
        bundled = self.source.index('ENGINE_SOURCE="$PLUGIN_ROOT/engine"')
        checkout = self.source.index(
            'ENGINE_SOURCE="$REPOSITORY_ROOT/NegativeCutter-135.lrplugin/NegativeCutter"'
        )
        self.assertLess(bundled, checkout)


if __name__ == "__main__":
    unittest.main()
