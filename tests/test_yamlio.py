"""yamlio: a load and a dump with no edit give the file back byte for byte, an
edit changes only what it edits, and what can't be kept is refused, not
rewritten (contract Part 12, 12.3.4; rule 16 for line endings)."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from metric_layer import yamlio
from metric_layer.files import ALIASES_REFUSED, FileError

TEMPLATE = Path(__file__).resolve().parents[1] / "src" / "metric_layer" / "template"


def same(text: str) -> None:
    assert yamlio.dump(yamlio.load(text)) == text


def edited(text: str, *edits: tuple) -> str:
    data = yamlio.load(text)
    for path, value in edits:
        yamlio.set_in(data, path, value)
    return yamlio.dump(data)


def comments(text: str) -> list[str]:
    return sorted(line.strip() for line in text.splitlines() if line.strip().startswith("#"))


def refused(text: str) -> FileError:
    with pytest.raises(FileError) as found:
        yamlio.load(text, "x.yml")
    assert found.value.file == "x.yml"
    return found.value


# ---- finding 1: files not written in the house style ------------------------------------


def test_lists_not_indented_under_their_key_keep_their_style():
    dbt = "version: 2\nmodels:\n- name: fct_orders\n  columns:\n  - name: id\n    tests: [unique]\n"
    same(dbt)
    assert edited(dbt, (["models", 0, "columns", 1], {"name": "amount"})) == dbt + "  - name: amount\n"
    four = "version: 2\nmodels:\n    - name: fct_orders\n      columns:\n          - name: id\n"
    same(four)
    assert edited(four, (["models", 0, "description"], "Orders")) == four + "      description: Orders\n"
    deep = "a:\n    b: 1\n    c:\n        d: 2\n"
    same(deep)
    assert edited(deep, (["a", "c", "e"], 3)) == deep + "        e: 3\n"
    root = "- a\n# above b\n- b\n- c\n"
    same(root)
    data = yamlio.load(root)
    yamlio.move_block(data, 1, 0)
    assert yamlio.dump(data) == "# above b\n- b\n- a\n- c\n"


def test_lists_indented_two_ways_are_refused_not_rewritten():
    error = refused("models:\n  - name: a\n    columns:\n    - name: id\n")
    assert error.line == 4 and "can't edit this file safely" in error.message
    assert "`      - name: id`" in error.message  # what ml would write instead


def test_a_document_start_line_is_kept():
    same("---\nversion: 2\n")
    same("# head\n---\n# about a\na: 1\n")
    same("--- # start\na: 1\n...\n")
    assert edited("---\nversion: 2\nmodels: []\n", (["x"], 1)) == "---\nversion: 2\nmodels: []\nx: 1\n"
    assert edited("---\n", (["a"], 1)) == "---\na: 1\n"
    with pytest.raises(FileError) as found:  # a later line still gets its own number
        yamlio.load("# head\n---\na: 1\na: 2\n", "x.yml")
    assert found.value.line == 4 and "Duplicate key a on lines 3 and 4." in found.value.message


NULLS_AND_BOOLS = ("a: ~\nb: null\nc:\nd: Null\ne: NULL\nf: [~, null, Null]\ng:\n  - ~\n  -\n  - null\n"
                   "h: True\ni: FALSE\nj: true\nk: {x: True, y: ~}\n")


def test_null_and_true_keep_their_spelling():
    same(NULLS_AND_BOOLS)
    data = yamlio.load(NULLS_AND_BOOLS)
    assert data["a"] is None and data["g"][1] is None and data["h"] is True and data["i"] is False
    yamlio.set_in(data, ["h"], False)
    yamlio.set_in(data, ["i"], True)
    yamlio.set_in(data, ["a"], None)
    yamlio.set_in(data, ["g", 3], None)
    yamlio.move_block(data["g"], 0, 2)
    assert yamlio.dump(data) == NULLS_AND_BOOLS.replace("h: True\ni: FALSE", "h: False\ni: TRUE").replace(
        "  - ~\n  -\n  - null\n", "  -\n  - null\n  - ~\n  -\n")


def test_long_lines_keys_and_files():
    same("description: " + "word " * 1000 + "end\n")
    same("a: [" + ", ".join(f"item{i}" for i in range(1000)) + "]\n")
    same('a: "' + "x " * 3000 + 'y"\n')
    same("k" * 200 + ": 1\n")
    lines = ["version: 1", "blocks:"]
    for i in range(3000):
        lines += [f"  - stat: m{i}   # {i}", f"    label: Metric {i}", ""]
    long = "\n".join(lines) + "# end\nother: 1\n"
    same(long)
    data = yamlio.load(long)
    yamlio.move_block(data["blocks"], 0, 2999)
    moved = yamlio.dump(data)
    assert sorted(moved.splitlines()) == sorted(long.splitlines())
    assert moved.endswith("    label: Metric 2999\n\n  - stat: m0   # 0\n    label: Metric 0\n# end\nother: 1\n")
    back = yamlio.load(moved)
    yamlio.move_block(back["blocks"], 2999, 0)
    assert yamlio.dump(back) == long


def test_byte_order_mark_and_missing_final_line_break_are_kept():
    same("\ufeffa: 1\n")
    same("a: 1")
    same("a:\n  - x  # last")
    assert edited("a: 1", (["b"], 2)) == "a: 1\nb: 2"
    assert edited("\ufeffa: 1\n", (["b"], 2)) == "\ufeffa: 1\nb: 2\n"


def test_empty_and_comment_only_files_round_trip():
    same("")
    same("# nothing here yet\n")
    same("\n\n")
    assert edited("# formats\n", (["currency"], {"decimals": 2})) == "# formats\ncurrency:\n  decimals: 2\n"
    assert yamlio.load("") == {}


def test_what_cant_be_kept_is_refused_with_its_line():
    assert refused("a: 1   \nb: 2\n").line == 1  # spaces at the end of a line
    assert refused("a:\n  - x\n  \n  - y\n").line == 3  # spaces on an empty line
    assert refused("a: +1\n").line == 1


# ---- finding 2: comments travel with their item ------------------------------------------

SECOND = "blocks:\n  - line: a\n    by: [a]\n\n  # second\n  - line: b\n    by: [x]\n# end\nother: 1\n"


def test_the_comment_above_an_item_moves_with_it():
    data = yamlio.load(SECOND)
    yamlio.move_block(data["blocks"], 0, 1)
    moved = yamlio.dump(data)
    assert moved == "blocks:\n  # second\n  - line: b\n    by: [x]\n\n  - line: a\n    by: [a]\n# end\nother: 1\n"
    back = yamlio.load(moved)
    yamlio.move_block(back["blocks"], 1, 0)
    assert yamlio.dump(back) == SECOND


MOVE_SHAPES = [
    SECOND,
    *(f"blocks:\n  - line: a\n    filters: {flow}\n\n  # second\n  - line: b\n{end}{after}"
      for flow in ("[a]", "{brand: a}", "{brand: [a]}", "[[a]]", "[a, {b: c}]")
      for end in ("", "    by: x\n", "    by: [x]\n", "    filters: {brand: [b]}\n")
      for after in ("# end\nother: 1\n", "other: 1\n", "")),
    "blocks:\n  - {a: 1}   # one\n\n  # two\n  - {b: 2}\n  - {c: 3}\n",
    "blocks:\n  - stat: a\n    label: >\n      folded\n      text\n  - stat: b\n",
    "blocks:\n  - stat: a\n    note: |\n      line one\n\n  # b\n  - stat: b\n  - stat: c   # c\n",
    "blocks:\n  - row:\n      - a\n      - b   # b\n  # before second\n  - row:\n      - c\n  - row: []\n",
    "a:\n  - x: 1\n    y:\n      - [1]\n\n  # second\n  - x: 2\n  - x: 3\nb: 1\n",
    "blocks:\n  - a: []\n\n  # two\n  - b: {}\n# end\nother: 1\n",
    "blocks:\n- line: a\n  by: [a]\n\n# second\n- line: b\n  by: [x]\n# end\nother: 1\n",
    "first:\n  - a\n  - b\n# between\nsecond:\n  - c\n  # above d\n  - d\n",
    # ruamel's reader dropped the lines above a flow item that ends in a comment
    "a:\n  - [1]\n\n  # c\n  - [2]   # x\n  - {b: 3}\n\n  - {c: 4}   # y\n",
]


@pytest.mark.parametrize("doc", MOVE_SHAPES)
def test_every_move_keeps_every_comment_and_moves_back(doc):
    key = next(iter(yamlio.load(doc)))
    for i, j in itertools.permutations(range(len(yamlio.load(doc)[key])), 2):
        data = yamlio.load(doc)
        yamlio.move_block(data[key], i, j)
        moved = yamlio.dump(data)
        assert comments(moved) == comments(doc), (i, j, moved)
        back = yamlio.load(moved)
        yamlio.move_block(back[key], j, i)
        assert yamlio.dump(back) == doc, (i, j, moved)


def test_replacing_a_list_keeps_the_comments_after_it():
    doc = "title: x\nblocks:\n  - stat: a\n  - line: b\n    filters: {brand: [a]}\n# end\nother: 1\n"
    assert edited(doc, (["blocks"], ["l1"])) == "title: x\nblocks:\n  - l1\n# end\nother: 1\n"
    doc = "a:\n  b: {x: 1}\n# about c\nc: 3\n"
    assert edited(doc, (["a", "d"], 1)) == "a:\n  b: {x: 1}\n  d: 1\n# about c\nc: 3\n"


# ---- finding 3: anchors and aliases ------------------------------------------------------


def test_anchors_and_aliases_are_refused():
    error = refused("blocks:\n  - &x {a: 1}\n  - b: *x\n  - c\n")
    assert error.line == 2 and error.message == ALIASES_REFUSED
    assert refused("a: &x 1\n").message == ALIASES_REFUSED
    assert "merge keys" in refused("a:\n  <<: {x: 1}\n  y: 2\n").message


# ---- finding 4: Windows line endings -----------------------------------------------------

CRLF = "# head\r\nversion: 1\r\n\r\nblocks:\r\n  - stat: a   # one\r\n\r\n  # second\r\n  - stat: b\r\n"


def test_windows_line_endings_are_kept(tmp_path):
    same(CRLF)
    data = yamlio.load(CRLF)
    assert yamlio.newline(data) == "\r\n" and yamlio.newline(yamlio.load("a: 1\n")) == "\n"
    yamlio.set_in(data, ["blocks", 2], {"stat": "c"})
    yamlio.move_block(data["blocks"], 0, 1)
    text = yamlio.dump(data)
    assert text.count("\n") == text.count("\r\n") == 10
    assert text == ("# head\nversion: 1\n\nblocks:\n  # second\n  - stat: b\n\n  - stat: a   # one\n\n"
                    "  - stat: c\n").replace("\n", "\r\n")
    # how a writer keeps them: read without newline translation, write the same way
    path = tmp_path / "growth.yml"
    path.write_bytes(CRLF.encode("utf-8"))
    with open(path, encoding="utf-8", newline="") as file:
        data = yamlio.load(file.read())
    yamlio.set_in(data, ["title"], "Growth")
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(yamlio.dump(data))
    assert path.read_bytes() == (CRLF + "title: Growth\r\n").encode("utf-8")


def test_mixed_line_endings_are_refused():
    error = refused("a: 1\r\nb: 2\nc: 3\r\n")
    assert error.line == 2 and "line endings" in error.message
    assert refused("a: 1\nb: 2\rc: 3\n").line == 2
    same("a: 1\rb: 2\r")  # one kind, even an old one, is kept


# ---- the template -------------------------------------------------------------------------


def test_every_template_yaml_file_round_trips_byte_for_byte():
    paths = sorted(p for p in TEMPLATE.rglob("*") if p.suffix in (".yml", ".yaml"))
    assert len(paths) >= 6
    for path in paths:
        text = path.read_bytes().decode("utf-8")
        assert yamlio.dump(yamlio.load(text, path.name)) == text, path
