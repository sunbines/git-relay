"""Built-in terminal colour themes modelled on popular terminal palettes.

Each theme maps the semantic colours the terminal UI paints (background,
foreground, muted text, log categories and scrollbars) onto the palette of a
well-known terminal theme.  The first entry, Mintty Classic, preserves the
original black/green mintty look and is used whenever no valid theme is set.
"""

from __future__ import annotations

DEFAULT_THEME = "mintty"

# Every palette carries the same keys so applying a theme is a plain lookup:
#   bg / fg / dim             terminal background, text and muted hints
#   accent / ok / warn / error / banner
#                             log categories (prefix, success, warning,
#                             failure, headings)
#   prompt                    suggested prompt colour and caret
#   selection_bg / selection_fg
#                             text selection in the log and command line
#   scrollbar_bg / scrollbar_trough / scrollbar_active
#                             terminal scrollbar colours
THEMES: tuple[tuple[str, str, dict[str, str]], ...] = (
    ("mintty", "Mintty Classic", {
        "bg": "#000000", "fg": "#BFBFBF", "dim": "#5A5A5A",
        "accent": "#00BFBF", "ok": "#00BF00", "warn": "#BFBF00",
        "error": "#FF5555", "banner": "#5C5CFF", "prompt": "#00BF00",
        "selection_bg": "#264F78", "selection_fg": "#FFFFFF",
        "scrollbar_bg": "#2A2A2A", "scrollbar_trough": "#000000",
        "scrollbar_active": "#404040",
    }),
    ("one-dark", "One Dark", {
        "bg": "#282C34", "fg": "#ABB2BF", "dim": "#5C6370",
        "accent": "#56B6C2", "ok": "#98C379", "warn": "#E5C07B",
        "error": "#E06C75", "banner": "#61AFEF", "prompt": "#98C379",
        "selection_bg": "#3E4451", "selection_fg": "#FFFFFF",
        "scrollbar_bg": "#21252B", "scrollbar_trough": "#282C34",
        "scrollbar_active": "#3E4451",
    }),
    ("dracula", "Dracula", {
        "bg": "#282A36", "fg": "#F8F8F2", "dim": "#6272A4",
        "accent": "#8BE9FD", "ok": "#50FA7B", "warn": "#F1FA8C",
        "error": "#FF5555", "banner": "#BD93F9", "prompt": "#50FA7B",
        "selection_bg": "#44475A", "selection_fg": "#F8F8F2",
        "scrollbar_bg": "#21222C", "scrollbar_trough": "#282A36",
        "scrollbar_active": "#44475A",
    }),
    ("nord", "Nord", {
        "bg": "#2E3440", "fg": "#D8DEE9", "dim": "#616E88",
        "accent": "#88C0D0", "ok": "#A3BE8C", "warn": "#EBCB8B",
        "error": "#BF616A", "banner": "#81A1C1", "prompt": "#A3BE8C",
        "selection_bg": "#434C5E", "selection_fg": "#ECEFF4",
        "scrollbar_bg": "#3B4252", "scrollbar_trough": "#2E3440",
        "scrollbar_active": "#4C566A",
    }),
    ("solarized-dark", "Solarized Dark", {
        "bg": "#002B36", "fg": "#839496", "dim": "#586E75",
        "accent": "#2AA198", "ok": "#859900", "warn": "#B58900",
        "error": "#DC322F", "banner": "#268BD2", "prompt": "#2AA198",
        "selection_bg": "#073642", "selection_fg": "#93A1A1",
        "scrollbar_bg": "#073642", "scrollbar_trough": "#002B36",
        "scrollbar_active": "#586E75",
    }),
    ("solarized-light", "Solarized Light", {
        "bg": "#FDF6E3", "fg": "#657B83", "dim": "#7E8E8F",
        "accent": "#2AA198", "ok": "#859900", "warn": "#B58900",
        "error": "#DC322F", "banner": "#268BD2", "prompt": "#268BD2",
        "selection_bg": "#EEE8D5", "selection_fg": "#073642",
        "scrollbar_bg": "#EEE8D5", "scrollbar_trough": "#FDF6E3",
        "scrollbar_active": "#D9CFB8",
    }),
    ("gruvbox-dark", "Gruvbox Dark", {
        "bg": "#282828", "fg": "#EBDBB2", "dim": "#928374",
        "accent": "#8EC07C", "ok": "#B8BB26", "warn": "#FABD2F",
        "error": "#FB4934", "banner": "#83A598", "prompt": "#B8BB26",
        "selection_bg": "#504945", "selection_fg": "#FBF1C7",
        "scrollbar_bg": "#3C3836", "scrollbar_trough": "#282828",
        "scrollbar_active": "#504945",
    }),
    ("monokai", "Monokai", {
        "bg": "#272822", "fg": "#F8F8F2", "dim": "#75715E",
        "accent": "#66D9EF", "ok": "#A6E22E", "warn": "#E6DB74",
        "error": "#F92672", "banner": "#AE81FF", "prompt": "#A6E22E",
        "selection_bg": "#49483E", "selection_fg": "#F8F8F2",
        "scrollbar_bg": "#3E3D32", "scrollbar_trough": "#272822",
        "scrollbar_active": "#49483E",
    }),
    ("tokyo-night", "Tokyo Night", {
        "bg": "#1A1B26", "fg": "#C0CAF5", "dim": "#565F89",
        "accent": "#7DCFFF", "ok": "#9ECE6A", "warn": "#E0AF68",
        "error": "#F7768E", "banner": "#7AA2F7", "prompt": "#9ECE6A",
        "selection_bg": "#283457", "selection_fg": "#C0CAF5",
        "scrollbar_bg": "#16161E", "scrollbar_trough": "#1A1B26",
        "scrollbar_active": "#292E42",
    }),
    ("github-light", "GitHub Light", {
        "bg": "#FFFFFF", "fg": "#24292F", "dim": "#6E7781",
        "accent": "#1B7C83", "ok": "#116329", "warn": "#9A6700",
        "error": "#CF222E", "banner": "#0969DA", "prompt": "#0969DA",
        "selection_bg": "#B6E3FF", "selection_fg": "#0A3069",
        "scrollbar_bg": "#F6F8FA", "scrollbar_trough": "#FFFFFF",
        "scrollbar_active": "#D0D7DE",
    }),
)

_THEME_INDEX = {slug: (label, palette) for slug, label, palette in THEMES}
_PALETTE_KEYS = tuple(THEMES[0][2])


def theme_slugs() -> tuple[str, ...]:
    """Return theme ids in display order."""
    return tuple(slug for slug, _label, _palette in THEMES)


def normalize_theme(value: object) -> str:
    """Map user/config input onto a known theme id, falling back to default."""
    text = str(value or "").strip().lower().replace("_", "-")
    if text in _THEME_INDEX:
        return text
    # Accept the labels too, so a hand-edited config can say theme = "One Dark".
    for slug, label, _palette in THEMES:
        if text == label.lower():
            return slug
    return DEFAULT_THEME


def theme_label(slug: str) -> str:
    """Return the display label for a theme id."""
    return _THEME_INDEX[normalize_theme(slug)][0]


def theme_palette(slug: str) -> dict[str, str]:
    """Return a copy of the palette for a theme id (unknown ids use default)."""
    return dict(_THEME_INDEX[normalize_theme(slug)][1])


def palette_keys() -> tuple[str, ...]:
    """Return the palette keys every theme is required to define."""
    return _PALETTE_KEYS
