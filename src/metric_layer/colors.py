"""Series colours a dashboard file may set (contract Part 12, 12.2.2).

A colour is one of the page's tokens (`series-1` to `series-8`, `accent`, `ok`,
`bad`, `muted`), a `#RRGGBB` hex, or a `{light: …, dark: …}` pair of either. Nothing
else is accepted, so no CSS text from a file ever reaches the page: the page sets
the checked value with `style.setProperty`. A hex must reach 3:1 against the card
in each theme it is used in (WCAG 1.4.11): `#FFFFFF` in the light theme and
`#171A20` in the dark one, so a single hex must pass both and most colours need a
pair.

`assign()` is the rule the page's web/colors.js follows for split values, kept here
so both sides can be tested against one definition: each value prefers the colour
`fnv1a32(value) mod 8`, values are placed in ascending order, a value whose colour
is taken uses the next free one, and past eight the colours repeat in order.

Imports nothing heavy.
"""

from __future__ import annotations

import re
from typing import Callable, Mapping

SERIES = 8
CARD = {"light": "#FFFFFF", "dark": "#171A20"}
MINIMUM = 3.0  # lines and marks against the card (WCAG 1.4.11)
# Each token's light and dark values, as ml.css and the dark theme define them (Fable's
# palette, Q-EC6): the tests hold every token to MINIMUM in both themes.
TOKENS: dict[str, tuple[str, str]] = {
    "series-1": ("#2D5BE3", "#6C96FF"),
    "series-2": ("#0E9F8E", "#12A594"),
    "series-3": ("#0A3A58", "#9CEAF2"),
    "series-4": ("#B02A7E", "#E86BB5"),
    "series-5": ("#5229AA", "#9A52E0"),
    "series-6": ("#3F6B14", "#9BD469"),
    "series-7": ("#136B94", "#2F6E9E"),
    "series-8": ("#C364D9", "#DDB0F2"),
    "accent": ("#7431F6", "#997FFF"),
    "ok": ("#157F3B", "#4CC27A"),
    "bad": ("#C81E1E", "#FF7A7A"),
    "muted": ("#5B6270", "#9BA3B2"),
}
HEX = re.compile(r"#[0-9A-Fa-f]{6}\Z")
HELP = "Use a token like series-3, #RRGGBB, or {light: …, dark: …}."


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(first: str, second: str) -> float:
    """WCAG's contrast ratio between two #RRGGBB colours, 1 to 21."""
    a, b = sorted((luminance(first), luminance(second)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def _shown(ratio: float) -> str:
    """2.78 is "2.8", but a ratio just under the minimum (2.96) never reads as
    reaching it: "2.9"."""
    return f"{min(round(ratio, 1), MINIMUM - 0.1):.1f}"


def _hex(value: object, themes: tuple[str, ...], fail: Callable[[str], None]) -> str:
    if not isinstance(value, str) or not HEX.match(value):
        fail(f"{str(value)[:40]} isn't a colour. {HELP}")
    upper = value.upper()
    for theme in themes:
        ratio = contrast(upper, CARD[theme])
        if ratio < MINIMUM:
            way = "light" if theme == "light" else "dark"
            fix = "darker" if theme == "light" else "lighter"
            fail(f"{value} is too {way} for the {theme} theme ({_shown(ratio)}:1; lines need 3:1). "
                 f"Use a {fix} colour, a token like series-3, or {{light: …, dark: …}}.")
    return upper


def parse_color(value: object, fail: Callable[[str], None]) -> str | dict:
    """A token's name, or {"light": "#RRGGBB", "dark": "#RRGGBB"}. `fail(message)`
    raises the file's error on the right line."""
    if isinstance(value, str) and value in TOKENS:
        return value
    if isinstance(value, Mapping):
        keys = [k for k in value if not str(k).startswith("__")]
        if sorted(keys) != ["dark", "light"]:
            fail(f"A colour pair has exactly light and dark, like {{light: '#2D5BE3', dark: '#6C96FF'}}.")
        pair = {}
        for theme in ("light", "dark"):
            part = value[theme]
            pair[theme] = TOKENS[part][0 if theme == "light" else 1] if isinstance(part, str) and part in TOKENS \
                else _hex(part, (theme,), fail)
        return pair
    if isinstance(value, str) and value.startswith("#"):
        single = _hex(value, ("light", "dark"), fail)
        return {"light": single, "dark": single}
    fail(f"{str(value)[:40]} isn't a colour. {HELP}")
    raise AssertionError  # fail raises


def parse_colors(value: object, fail: Callable[[str], None], each: bool = False) -> dict | str:
    """A `colors:` value: series key -> colour, or `each` where `each` is allowed
    (a bar or column with one metric and no split)."""
    if value == "each":
        if not each:
            fail("colors: each works on a bar or column with one metric and no by.")
        return "each"
    if not isinstance(value, Mapping):
        fail("colors maps series to colours, like {Aurora: series-1, cpa: '#737B87'}, or is each.")
    found = {}
    for key, colour in value.items():
        if str(key).startswith("__"):
            continue
        if not isinstance(key, str) or not key or len(key) > 200:
            fail("Each key under colors is a metric name or a value, like cpa or Aurora.")
        found[key] = parse_color(colour, fail)
    return found


def fnv1a32(text: str) -> int:
    value = 0x811C9DC5
    for byte in text.encode("utf-8"):
        value ^= byte
        value = (value * 0x01000193) & 0xFFFFFFFF
    return value


def assign(values: list[str]) -> dict[str, int]:
    """Each split value's series number (1 to 8): its preferred colour, or the next
    free one, values taken in ascending order; past eight, colours repeat in order."""
    taken: set[int] = set()
    found: dict[str, int] = {}
    repeat = 0
    for value in sorted(set(values)):
        if len(taken) == SERIES:
            found[value] = repeat % SERIES + 1
            repeat += 1
            continue
        slot = fnv1a32(value) % SERIES
        while slot in taken:
            slot = (slot + 1) % SERIES
        taken.add(slot)
        found[value] = slot + 1
    return found
