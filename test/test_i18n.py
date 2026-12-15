import os
import unittest
from unittest.mock import patch

from support import ROOT, TempCase

import git_relay_i18n as i18n


class LanguageTests(TempCase):
    """The installer's language choice reaches the interface."""

    def setUp(self):
        super().setUp()
        self.addCleanup(i18n.set_language, i18n.ENGLISH)

    def test_english_is_the_default_and_never_changes_the_source_text(self):
        self.assertEqual(i18n.detect_language(), i18n.ENGLISH)
        for text in ("Options...", "Test connection", "Save", "Not translated yet"):
            with self.subTest(text=text):
                self.assertEqual(i18n.tr(text), text)

    def test_chinese_translates_the_menu_and_the_options_dialog(self):
        i18n.set_language("zh")
        self.assertEqual(i18n.tr("Options..."), "选项…")
        self.assertEqual(i18n.tr("Test connection"), "测试连接")
        self.assertEqual(i18n.tr("Save"), "保存")
        self.assertEqual(i18n.tr("Connection"), "连接")
        # An untranslated string stays readable instead of turning into a key.
        self.assertEqual(i18n.tr("Not translated yet"), "Not translated yet")

    def test_language_names_are_normalised(self):
        for value in ("zh", "zh-CN", "ChineseSimplified", "chinese"):
            with self.subTest(value=value):
                self.assertEqual(i18n.set_language(value), i18n.CHINESE)
        for value in ("en", "en-US", "English"):
            with self.subTest(value=value):
                self.assertEqual(i18n.set_language(value), i18n.ENGLISH)
        # An unknown or empty value falls back to English rather than breaking.
        self.assertEqual(i18n.set_language("klingon"), i18n.ENGLISH)
        self.assertEqual(i18n.set_language(None), i18n.ENGLISH)

    def test_installer_file_next_to_the_executable_selects_the_language(self):
        path = self.root / i18n.LANGUAGE_FILE
        path.write_text("zh\n", encoding="utf-8")
        with patch.object(i18n, "language_file", return_value=path):
            self.assertEqual(i18n.detect_language(), i18n.CHINESE)
        path.write_text("en", encoding="utf-8")
        with patch.object(i18n, "language_file", return_value=path):
            self.assertEqual(i18n.detect_language(), i18n.ENGLISH)

    def test_environment_variable_overrides_the_installer_file(self):
        path = self.root / i18n.LANGUAGE_FILE
        path.write_text("zh", encoding="utf-8")
        with patch.object(i18n, "language_file", return_value=path), \
             patch.dict(os.environ, {"GIT_RELAY_LANG": "en"}):
            self.assertEqual(i18n.detect_language(), i18n.ENGLISH)

    def test_missing_or_unreadable_file_keeps_english(self):
        with patch.object(i18n, "language_file", return_value=self.root / "absent"):
            self.assertEqual(i18n.detect_language(), i18n.ENGLISH)

    def test_calendar_names_follow_the_language(self):
        i18n.set_language("en")
        self.assertEqual(i18n.month_name(2), "February")
        self.assertEqual(i18n.weekday_abbr(0), "Mon")
        i18n.set_language("zh")
        self.assertEqual(i18n.month_name(2), "2月")
        self.assertEqual(i18n.weekday_abbr(0), "一")
        self.assertEqual(i18n.weekday_abbr(6), "日")

    def test_placeholders_are_kept_so_callers_can_format(self):
        i18n.set_language("zh")
        self.assertEqual(i18n.tr("Saved to {path}").format(path="C:/x"), "已保存到 C:/x")
        self.assertEqual(i18n.tr("copied {count} chars").format(count=3), "已复制 3 个字符")

    def test_installer_records_the_language_chosen_in_the_wizard(self):
        script = (ROOT / "packaging" / "git-relay.iss").read_text(encoding="utf-8")
        self.assertIn("procedure CurStepChanged(CurStep: TSetupStep);", script)
        self.assertIn("ActiveLanguage = 'chinesesimplified'", script)
        self.assertIn("{app}\\git-relay.language", script)
        # Uninstall must not leave the file behind in the install directory.
        self.assertIn('Type: files; Name: "{app}\\git-relay.language"', script)
