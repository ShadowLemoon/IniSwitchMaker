from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication
from qfluentwidgets import Theme

from app.core import config as app_config
from app.core import mod_merger, project, rollback
from app.i18n.core import i18n
from app.ui.settings_page import SettingsPage, theme_from_key, theme_to_key

_APP = QApplication.instance() or QApplication([])


class ConfigAndPathsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_config_root = app_config._CONFIG_ROOT_DEFAULT
        app_config._CONFIG_ROOT_DEFAULT = Path(self._tmp.name)

    def tearDown(self) -> None:
        i18n.install("zh_CN")
        _APP.processEvents()
        app_config._CONFIG_ROOT_DEFAULT = self._old_config_root
        self._tmp.cleanup()

    def test_app_base_dir_uses_executable_dir_when_frozen(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_exe = Path(td) / "dist" / "IniSwitchMaker.exe"
            fake_exe.parent.mkdir(parents=True)
            with (
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "executable", str(fake_exe)),
                patch.object(sys, "_MEIPASS", str(Path(td) / "_mei_temp"), create=True),
            ):
                base = app_config.app_base_dir()
                data_root = app_config.default_data_root()

            self.assertEqual(base, fake_exe.parent.resolve())
            self.assertEqual(
                data_root,
                fake_exe.parent.resolve() / "projects" / "ini-switch-maker",
            )

    def test_default_data_root_in_source_mode_is_cwd_independent(self) -> None:
        expected_repo = Path(app_config.__file__).resolve().parents[2]
        expected_root = expected_repo / "projects" / "ini-switch-maker"
        old_cwd = os.getcwd()
        try:
            os.chdir(self._tmp.name)
            with patch.object(sys, "frozen", False, create=True):
                self.assertEqual(app_config.app_base_dir(), expected_repo)
                self.assertEqual(app_config.default_data_root(), expected_root)
        finally:
            os.chdir(old_cwd)

        # Ensure project / rollback / mod_merger defaults stay aligned with default_data_root
        self.assertEqual(project._PROJECT_ROOT_DEFAULT, expected_root)
        self.assertEqual(rollback._PROJECT_ROOT_DEFAULT, expected_root)
        self.assertEqual(mod_merger._MERGE_PROJECT_ROOT_DEFAULT, expected_root)

    def test_config_roundtrip_partial_update_and_corrupt_fallback(self) -> None:
        self.assertEqual(
            app_config.load_app_config(),
            app_config.AppConfig(locale="system", theme="auto"),
        )

        saved = app_config.save_app_config(locale="en_US")
        self.assertEqual(saved, app_config.AppConfig(locale="en_US", theme="auto"))
        self.assertTrue(app_config.config_path().is_file())

        updated = app_config.save_app_config(theme="dark")
        self.assertEqual(updated, app_config.AppConfig(locale="en_US", theme="dark"))
        self.assertEqual(app_config.load_app_config(), updated)

        # Unknown values fall back safely
        app_config.config_path().write_text(
            '{"locale": "fr_FR", "theme": "neon"}\n', encoding="utf-8"
        )
        self.assertEqual(
            app_config.load_app_config(),
            app_config.AppConfig(locale="system", theme="auto"),
        )

        # Corrupt JSON falls back safely without crashing
        app_config.config_path().write_text("{corrupt", encoding="utf-8")
        self.assertEqual(
            app_config.load_app_config(),
            app_config.AppConfig(locale="system", theme="auto"),
        )

    def test_theme_key_mapping_roundtrip(self) -> None:
        for key, theme in (
            ("auto", Theme.AUTO),
            ("light", Theme.LIGHT),
            ("dark", Theme.DARK),
        ):
            self.assertEqual(theme_from_key(key), theme)
            self.assertEqual(theme_to_key(theme), key)
        self.assertEqual(theme_from_key("unknown"), Theme.AUTO)

    def test_settings_page_syncs_and_persists_locale_and_theme(self) -> None:
        app_config.save_app_config(locale="en_US", theme="auto")

        with (
            patch("app.ui.settings_page.i18n.install") as mock_install,
            patch("app.ui.settings_page.setTheme") as mock_set_theme,
        ):
            page = SettingsPage()
            # Initial sync must not fire change callbacks
            mock_install.assert_not_called()
            mock_set_theme.assert_not_called()
            self.assertEqual(page.cb_lang.currentIndex(), 2)  # en_US
            self.assertEqual(page.cb_theme.currentIndex(), 0)  # Theme.AUTO

            page.cb_lang.setCurrentIndex(1)  # zh_CN
            page.cb_theme.setCurrentIndex(2)  # Theme.DARK

        mock_install.assert_called_once_with("zh_CN")
        mock_set_theme.assert_called_once_with(Theme.DARK, save=False)
        self.assertEqual(
            app_config.load_app_config(),
            app_config.AppConfig(locale="zh_CN", theme="dark"),
        )
        page.close()

    def test_settings_page_open_data_dir_button(self) -> None:
        page = SettingsPage()
        with patch("app.ui.settings_page.QDesktopServices.openUrl") as mock_open:
            page._on_open_data_dir()

        expected_dir = app_config.config_path().parent
        self.assertTrue(expected_dir.is_dir())
        mock_open.assert_called_once_with(QUrl.fromLocalFile(str(expected_dir)))
        page.close()

    def test_pyinstaller_spec_collects_compiled_locale_mo_files(self) -> None:
        repo_root = Path(app_config.__file__).resolve().parents[2]
        spec_path = repo_root / "deploy" / "IniSwitchMaker.spec"
        spec_src = spec_path.read_text(encoding="utf-8")

        captured: dict[str, object] = {}

        def fake_analysis(*args, **kwargs):
            captured["datas"] = kwargs.get("datas", [])
            captured["hiddenimports"] = kwargs.get("hiddenimports", [])
            return type(
                "_A",
                (),
                {"pure": [], "scripts": [], "binaries": [], "datas": []},
            )()

        ns = {
            "SPECPATH": str(spec_path.parent),
            "Analysis": fake_analysis,
            "PYZ": lambda *a, **kw: None,
            "EXE": lambda *a, **kw: None,
        }
        exec(compile(spec_src, str(spec_path), "exec"), ns)

        datas = captured["datas"]
        assert isinstance(datas, list)
        targets = {(Path(src).name, dest.replace("\\", "/")) for src, dest in datas}
        self.assertIn(("app.mo", "locales/zh_CN/LC_MESSAGES"), targets)
        self.assertIn(("app.mo", "locales/en_US/LC_MESSAGES"), targets)
        self.assertTrue(all(src.endswith(".mo") for src, _ in datas))
        self.assertIn("PIL.DdsImagePlugin", captured["hiddenimports"])


if __name__ == "__main__":
    unittest.main()
