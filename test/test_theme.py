"""The built-in terminal colour themes and their config persistence."""

import unittest

from support import TempCase

import git_relay_gui_common as common
import git_relay_theme as theme
from relay_common import CloneOptions, GitOptions, Remote


class ThemeTests(TempCase):
    def test_every_theme_defines_every_colour_as_hex(self):
        keys = set(theme.palette_keys())
        self.assertGreaterEqual(len(theme.THEMES), 8)
        slugs = theme.theme_slugs()
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(slugs[0], theme.DEFAULT_THEME)
        for slug, label, palette in theme.THEMES:
            with self.subTest(theme=slug):
                self.assertTrue(label.strip())
                self.assertEqual(set(palette), keys)
                for key, value in palette.items():
                    self.assertRegex(value, r"^#[0-9A-Fa-f]{6}$", key)

    def test_default_theme_matches_the_original_mintty_colours(self):
        palette = theme.theme_palette(theme.DEFAULT_THEME)
        self.assertEqual(
            (palette["bg"], palette["fg"], palette["dim"], palette["ok"],
             palette["accent"], palette["error"], palette["banner"],
             palette["prompt"], palette["selection_bg"]),
            ("#000000", "#BFBFBF", "#5A5A5A", "#00BF00", "#00BFBF",
             "#FF5555", "#5C5CFF", "#00BF00", "#264F78"))

    def test_labels_and_unknown_values_normalise_to_a_theme_id(self):
        self.assertEqual(theme.normalize_theme("One Dark"), "one-dark")
        self.assertEqual(theme.normalize_theme("SOLARIZED_LIGHT"), "solarized-light")
        self.assertEqual(theme.normalize_theme("does-not-exist"), theme.DEFAULT_THEME)
        self.assertEqual(theme.normalize_theme(None), theme.DEFAULT_THEME)
        self.assertEqual(theme.theme_palette("bogus"),
                         theme.theme_palette(theme.DEFAULT_THEME))

    def test_config_round_trips_theme_and_rejects_unknown_values(self):
        path = self.root / "conf.toml"
        common.save_config(path, Remote(), CloneOptions(), GitOptions(),
                           theme="dracula")
        self.assertIn('theme = "dracula"', path.read_text(encoding="utf-8"))
        self.assertEqual(common._read_ui_settings(path)["theme"], "dracula")

        path.write_text('[ui]\ntheme = "not-a-theme"\n', encoding="utf-8")
        self.assertEqual(common._read_ui_settings(path)["theme"],
                         theme.DEFAULT_THEME)
        common.save_config(path, Remote(), CloneOptions(), GitOptions(),
                           theme="not-a-theme")
        self.assertIn(f'theme = "{theme.DEFAULT_THEME}"',
                      path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
