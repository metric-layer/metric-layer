"""A grain in words, for the labels and titles of a dashboard's blocks.

A dashboard's file says "Weekly revenue" or "Orders by week" because it starts by week.
When somebody picks another grain on the page, the block shows that one, so its words
have to follow: "Quarterly revenue", "Orders by quarter". `follow` does that to the
file's own words and leaves every other text alone, and `auto_label` names a sparkline
column the file gave no label. dashboard_api uses both, so the page, a web page that
embeds a dashboard, and the downloads all say the same.
"""

from __future__ import annotations

import re
from typing import Iterable

__all__ = ["auto_label", "follow"]

ADJECTIVES = {
    "second": "second-by-second", "minute": "minute-by-minute", "hour": "hourly", "day": "daily", "week": "weekly",
    "month": "monthly", "quarter": "quarterly", "year": "yearly", "fiscal_month": "monthly",
    "fiscal_quarter": "quarterly", "fiscal_year": "yearly",
}
ALSO = {"year": ("annual", "annually"), "fiscal_year": ("annual", "annually")}  # read, never written
# Whole words: not the "weekly" of "biweekly" or "bi-weekly".
_START, _END = r"(?<![\w-])", r"(?![\w-])"


def _adjective(grain: str) -> re.Pattern:
    words = "|".join((ADJECTIVES[grain], *ALSO.get(grain, ())))
    return re.compile(f"{_START}(?:{words}){_END}", re.IGNORECASE)


def _noun(grain: str) -> re.Pattern:
    """"by week", "per week", "each week", "every week"; not "by day of the week", nor
    "this week's orders", which name one week and not the grain."""
    word = re.escape(grain.replace("fiscal_", ""))
    fiscal = r"(?:fiscal\s+)?" if grain.startswith("fiscal_") else ""
    return re.compile(rf"{_START}(by|per|each|every)(\s+){fiscal}({word}){_END}(?!'|’|\s+of\b)", re.IGNORECASE)


def _cased(word: str, like: str) -> str:
    """`word` with the capitals of the word it stands in for."""
    if len(like) > 1 and like.isupper():
        return word.upper()
    return word[:1].upper() + word[1:] if like[:1].isupper() else word


def _says(text: str, grain: str) -> bool:
    return bool(_adjective(grain).search(text) or _noun(grain).search(text))


def follow(text: str | None, was: str, now: str, names: Iterable[str] = ()) -> str | None:
    """The file's words with the grain they name, `was`, said as the grain shown, `now`.
    `names` are the names and labels of the metrics it is about: when one of them says
    the grain itself ("Weekly active users"), the word is the metric's and stays."""
    if not text or was == now or was not in ADJECTIVES or now not in ADJECTIVES:
        return text
    if any(_says(str(name).replace("_", " "), was) for name in names if name):
        return text
    noun = now.replace("_", " ")
    text = _adjective(was).sub(lambda m: _cased(ADJECTIVES[now], m[0]), text)
    return _noun(was).sub(lambda m: f"{m[1]}{m[2]}{_cased(noun, m[3])}", text)


def auto_label(label: str, grain: str) -> str:
    """What a sparkline column without a label is called: "Weekly Revenue". A metric whose
    own name says a grain keeps it alone: "Daily active users"."""
    if grain not in ADJECTIVES or any(_adjective(each).search(label) for each in ADJECTIVES):
        return label
    return f"{_cased(ADJECTIVES[grain], 'A')} {label}"
