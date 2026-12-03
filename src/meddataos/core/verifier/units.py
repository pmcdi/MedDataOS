"""A unit written beside a cited number has to be the unit the read gives it.

The number rule finds 3.4 among what a table read returned. It does not see
"3.4 µmol/L" written for a bilirubin of 3.4 mg/dL. So a number followed by a unit
is held to the units the cited table reads give that number: one of them, or one
that means the same (10^3/uL and 10^9/L). A number the reads hold with no known
unit, or do not hold at all, is left to the number rule.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from meddataos.core.datactrl.utils import provenance
from meddataos.core.datactrl.utils.table import column_unit, parse_number

# Units a clinical number is written in. Longer spellings first, so mg/dL is not
# read as mg.
_UNITS = (
    r"mL/min/1\.73\s?m(?:2|²)",
    r"[x×]\s?10\^?\s?(?:9|12)\s?/\s?L",
    r"(?:[x×]\s?)?10\^?\s?(?:3|6)\s?/\s?[uµμ]L",
    r"10\^?\s?(?:9|12)\s?/\s?L",
    r"K\s?/\s?[uµμ]L",
    r"[uµμ]mol\s?/\s?L",
    r"[mnp]mol\s?/\s?L",
    r"mEq\s?/\s?L",
    r"(?:m|[uµμ])?IU\s?/\s?(?:m?L)",
    r"m?U\s?/\s?L",
    r"[uµμ]g\s?/\s?(?:dL|L|mL)",
    r"mcg\s?/\s?(?:dL|L|mL)",
    r"[mnp]g\s?/\s?(?:dL|L|mL)",
    r"g\s?/\s?(?:dL|L)",
    r"kg\s?/\s?m(?:2|²)",
    r"mL\s?/\s?min",
    r"mmHg",
    r"bpm",
    r"cGy",
    r"Gy",
    r"cm(?:3|³)",
    r"mL",
    r"cc",
    r"cm",
    r"mm",
    r"kg",
    r"lbs?",
    r"°\s?[CF]",
    r"%",
)
_WRITTEN = re.compile(
    rf"(?<![\w.])(?P<number>[-+−]?\d+(?:,\d{{3}})*(?:\.\d+)?)\s?(?P<unit>{'|'.join(_UNITS)})"
    r"(?![\w/^])",
    re.I,
)

# Spellings of one unit, after ``_plain``.
_SAME = (
    frozenset({"10^3/ul", "x10^3/ul", "10^9/l", "x10^9/l", "k/ul"}),
    frozenset({"10^6/ul", "x10^6/ul", "10^12/l", "x10^12/l"}),
    frozenset({"ng/ml", "ug/l", "mcg/l"}),
    frozenset({"u/l", "iu/l"}),
    frozenset({"mu/l", "miu/l", "uiu/ml"}),
    frozenset({"meq/l", "mmol/l"}),
    frozenset({"cm3", "cm³", "ml", "cc"}),
    frozenset({"lb", "lbs"}),
    frozenset({"kg/m2", "kg/m²"}),
)


def _plain(unit: str) -> str:
    text = unit.strip().lower().replace("µ", "u").replace("μ", "u").replace("×", "x")
    text = re.sub(r"\s+", "", text).replace("mcg/", "ug/")
    return re.sub(r"^10(\d)", r"10^\1", text.replace("x10", "x10^").replace("^^", "^"))


def same(one: str, other: str) -> bool:
    """Whether two spellings name one unit: µmol/L and umol/L, 10^3/uL and 10^9/L."""
    first, second = _plain(one), _plain(other)
    return first == second or any(first in group and second in group for group in _SAME)


def written(sentence: str) -> list[tuple[str, str]]:
    """Each number in a sentence that a unit follows, with that unit."""
    return [(match["number"], match["unit"]) for match in _WRITTEN.finditer(sentence)]


def _valued(table: dict) -> Iterator[tuple[float, str | None]]:
    """Each number a table read returned, with its unit when the read says it."""
    view = table.get("view")
    unit = table.get("unit") or None

    if view == "series":
        for name in ("points", "text_values", "other_units", "superseded"):
            for point in table.get(name) or []:
                if not isinstance(point, dict):
                    continue

                value = parse_number(point.get("value"))

                if value is not None:
                    yield value, point.get("unit") or unit

                reported = point.get("reported")

                if isinstance(reported, dict):
                    number = parse_number(reported.get("value"))

                    if number is not None:
                        yield number, reported.get("unit") or None

        for name, stat in (table.get("stats") or {}).items():
            if name in ("n", "days", "pct_change"):
                continue

            value = parse_number(stat.get("value") if isinstance(stat, dict) else stat)

            if value is not None:
                yield value, unit

        return

    if view == "rows":
        raw_roles = table.get("roles")
        roles: dict = raw_roles if isinstance(raw_roles, dict) else {}

        for row in (table.get("rows") or {}).values():
            if isinstance(row, dict):
                yield from _row_values(row, roles)

        return

    value = parse_number(table.get("value"))

    if value is not None:
        yield value, unit


def _row_values(row: dict, roles: dict) -> Iterator[tuple[float, str | None]]:
    unit_column = roles.get("unit") or next(
        (name for name in row if name.strip().lower() == "unit"), None
    )
    measured = {
        roles.get("value") or "value",
        roles.get("ref_low") or "ref_low",
        roles.get("ref_high") or "ref_high",
    }
    row_unit = str(row.get(unit_column) or "").strip() if unit_column else ""

    for name, raw in row.items():
        value = parse_number(raw)

        if value is None:
            continue

        if row_unit and name in measured:
            yield value, row_unit
        else:
            yield value, column_unit(name) or None


def problem(response: str, calls: dict[str, dict]) -> str | None:
    """A number written in a unit the table reads its sentence cites do not give it."""
    marker = re.compile(r"\[cite:([^\]]+)\]")

    for sentence in re.split(r"(?<=[.!?])\s+|\n+", response):
        tables = [
            table
            for token in dict.fromkeys(marker.findall(sentence))
            if isinstance(table := (calls.get(token) or {}).get("table"), dict)
        ]

        if not tables:
            continue

        words = marker.sub(" ", sentence).strip()
        values = [pair for table in tables for pair in _valued(table)]

        for number_text, unit in written(words):
            given = float(number_text.replace(",", "").replace("−", "-"))
            decimals = provenance.decimals_of(number_text)
            held = [
                held_unit
                for value, held_unit in values
                if provenance.rounds_to(abs(given), abs(value), decimals)
            ]

            # Not returned, or returned without a unit: the number rule's work.
            if not held or any(held_unit is None for held_unit in held):
                continue

            if not any(same(unit, held_unit) for held_unit in held if held_unit):
                returned = ", ".join(dict.fromkeys(str(item) for item in held))
                return (
                    f"The sentence {words!r} gives {number_text} {unit}, but the read "
                    f"it cites gives {number_text} in {returned}. Write the unit the "
                    "read gives, or convert with exec and cite that."
                )

    return None
