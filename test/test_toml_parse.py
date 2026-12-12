from support import TempCase

from toml_parse import _parse_toml_subset, parse_toml, toml_backend


class TomlTests(TempCase):
    def test_both_parsers_read_example_values(self):
        text = '''[remote]
host = "a#b" # outside comment
key = 'C:\\keys\\relay'
port = 22
[git]
repositories = ["a", "b # comment", "c,d"]
[ui]
window_opacity = 75
force_clone = true
'''
        expected = {"remote": {"host": "a#b", "key": r"C:\keys\relay", "port": 22},
                    "git": {"repositories": ["a", "b # comment", "c,d"]},
                    "ui": {"window_opacity": 75, "force_clone": True}}
        self.assertEqual(_parse_toml_subset(text), expected)
        self.assertEqual(parse_toml(text), expected)
        self.assertTrue(toml_backend())

    def test_fallback_supports_dotted_and_quoted_keys(self):
        data = _parse_toml_subset('[git."client.with.dots"]\n"a=b" = "line\\nnext"')
        self.assertEqual(data, {"git": {"client.with.dots": {"a=b": "line\nnext"}}})

    def test_fallback_rejects_invalid_fragments(self):
        for text in ("[bad", "value =", 'value = "unterminated', "x = [1 2]",
                     "a = true\na.b = false", "[[table]]"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                _parse_toml_subset(text)
