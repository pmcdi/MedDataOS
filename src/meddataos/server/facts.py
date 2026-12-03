"""What the cited sources disagree on, found by the server from checked citations.

A note citation's quotes and a table citation's cells were checked against the
file when they were accepted. The keyed values behind them are worked out here,
not taken from what an agent says: for a note, the ledger facts that lie inside
a verified quote; for a table, the catalog key of a cited cell or series point;
for a series header the server read, the patient's sex. A key such as
``lab.platelets`` means the same thing whichever file it came from, so values
from notes, tables and headers can be compared.

The comparison is the notes ledger's own (``conflicts.cross_source_conflicts``):
a static attribute across all dates, a time-varying one only on the same date,
numbers within measurement tolerance, and sources ranked by reliability.
Disagreement inside one kind of source is left to that source: the ledger finds
note against note.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from meddataos.core.datactrl.utils.table import (
    COLUMN_KEYS,
    column_name_key,
    column_unit,
    find_analyte,
    parse_when,
)
from meddataos.core.verifier.contract import Contract
from meddataos.harness.notes.conflicts import (
    _NEGATION_TOKENS,
    _content_tokens,
    cross_source_conflicts,
)
from meddataos.harness.notes.schema import (
    Fact,
    make_fact_id,
    normalize_attribute,
    normalize_value,
)

# Ledger facts inside a passage of a note: (note id, start, end) -> facts.
FactsUnder = Callable[[str, int, int], list[Fact]]

# Keys sources use for one thing, brought to the key the table catalog uses.
_KEY_ALIASES = {
    "lab.bilirubin": "lab.bilirubin_total",
    "lab.total_bilirubin": "lab.bilirubin_total",
    "lab.t_bili": "lab.bilirubin_total",
    "lab.tbili": "lab.bilirubin_total",
    "lab.alb": "lab.albumin",
    "lab.cr": "lab.creatinine",
    "lab.creat": "lab.creatinine",
    "lab.plt": "lab.platelets",
    "lab.hgb": "lab.hemoglobin",
    "lab.hb": "lab.hemoglobin",
    "lab.haemoglobin": "lab.hemoglobin",
    "lab.white_blood_cells": "lab.wbc",
    "lab.alpha_fetoprotein": "lab.afp",
    "lab.prothrombin_time": "lab.pt",
    "vital.weight_kg": "vital.weight",
    "vital.height_cm": "vital.height",
    "demographics.age_at_diagnosis": "demographics.age",
    "rt.total_dose": "rt.dose_gy",
    "rt.total_dose_gy": "rt.dose_gy",
    "rt.number_of_fractions": "rt.fractions",
    "performance_status.ecog": "performance.ecog",
}

# How reliable a table is, by its layout: a lab export reports results as the
# lab gave them, a one-row record was abstracted afterwards.
_TABLE_SOURCE_TYPES = {"long": "lab_table", "record": "registry"}
_DEFAULT_TABLE_SOURCE_TYPE = "chart_table"

# The kinds of source compared with each other.
NOTES = "notes"
TABLES = "tables"
IMAGES = "image headers"

# Header fields compared with the notes: only ones that do not depend on the
# study date. Images and notes shift dates differently when de-identified, so an
# age or a weight at the study date cannot be compared with a note's.
_HEADER_SEX = {"M": "M", "F": "F"}

# The page's severities; the ledger's "info" is measurement-level detail.
_SEVERITY = {"high": "high", "medium": "medium", "low": "low", "info": "low"}


def canonical_key(key: str) -> str:
    """A fact key as every source should spell it."""
    normalised = normalize_attribute(key)
    return _KEY_ALIASES.get(normalised, normalised)


# ---------------------------------------------------------------------------
# Facts behind a checked citation
# ---------------------------------------------------------------------------


def table_facts(citation: dict) -> list[dict]:
    """Keyed values of the cells a checked table citation names.

    A series point carries the series key, its unit and its date. A cell from
    ``rows`` is keyed by its column name, or for a long lab table's value column
    by the test on its row; its date is the row's time, except in a one-row
    record, whose date columns are fields of the record.
    """
    table = citation.get("table")
    cells = citation.get("cells")

    if not isinstance(table, dict) or not isinstance(cells, list):
        return []

    shape = str(table.get("shape") or "")
    raw_roles = table.get("roles")
    roles: dict = raw_roles if isinstance(raw_roles, dict) else {}
    found: list[dict] = []
    base = {
        "source_type": _TABLE_SOURCE_TYPES.get(shape, _DEFAULT_TABLE_SOURCE_TYPE),
        "label": str(citation.get("file") or "table"),
        "cite": str(citation.get("id") or citation.get("cite") or ""),
    }

    for cell in cells:
        if not isinstance(cell, dict):
            continue

        row = Contract.as_int(cell.get("row"))

        if row is None:
            continue

        if table.get("view") == "series":
            fact = _series_fact(table, row)
        elif table.get("view") == "rows":
            fact = _row_fact(table, shape, roles, row, cell.get("column"))
        else:
            fact = None

        if fact is not None and fact not in found:
            found.append({**base, **fact})

    return found


def _series_fact(table: dict, row: int) -> dict | None:
    # Only a point the series stands by: a superseded or other-unit one is not
    # the value the table gives.
    point = next(
        (
            point
            for name in ("points", "text_values")
            for point in table.get(name) or []
            if isinstance(point, dict) and point.get("row") == row
        ),
        None,
    )

    if point is None or not table.get("key"):
        return None

    value = point.get("value", point.get("text"))
    return _fact_entry(
        str(table["key"]),
        value,
        point.get("unit") or table.get("unit"),
        point.get("date"),
    )


def _row_fact(
    table: dict, shape: str, roles: dict, row: int, column: object
) -> dict | None:
    record = (table.get("rows") or {}).get(str(row))

    if not isinstance(record, dict) or not isinstance(column, str):
        return None

    name = next((key for key in record if key.casefold() == column.casefold()), None)

    if name is None:
        return None

    if shape == "long" and name == roles.get("value"):
        known = find_analyte(
            record.get(roles.get("item", "")), record.get(roles.get("code", ""))
        )
        key = known.key if known else None
        unit = record.get(roles.get("unit", "")) or (known.unit if known else None)
    else:
        key = COLUMN_KEYS.get(column_name_key(name))
        unit = column_unit(name) or None

    time_column = None if shape == "record" else roles.get("time")
    when = parse_when(record.get(time_column)) if time_column else None
    return _fact_entry(
        key, record.get(name), unit, when.date().isoformat() if when else None
    )


def _fact_entry(
    key: str | None, value: object, unit: object, day: object
) -> dict | None:
    if not key or value is None or str(value).strip() == "":
        return None

    fact: dict = {"key": key, "value": value}

    if unit:
        fact["unit"] = str(unit)

    if day:
        fact["date"] = str(day)

    return fact


def note_facts(citation: dict, facts_under: FactsUnder | None) -> list[dict]:
    """Ledger facts that lie inside a verified quote of a checked note citation.

    Only a quote the server found in its note has file offsets, so a quote the
    model made up brings no facts.
    """
    if facts_under is None:
        return []

    found: list[dict] = []
    seen: set[str] = set()
    cite = str(citation.get("id") or citation.get("cite") or "")

    for item in citation.get("evidence") or []:
        if not isinstance(item, dict):
            continue

        note_id = item.get("note_id")
        start, end = (
            Contract.as_int(item.get("start")),
            Contract.as_int(item.get("end")),
        )

        if not isinstance(note_id, str) or start is None or end is None or end <= start:
            continue

        for fact in facts_under(note_id, start, end):
            if fact.fact_id in seen:
                continue

            seen.add(fact.fact_id)
            entry = {
                "key": fact.attribute,
                "value": fact.value,
                "cite": cite,
                "date": fact.event_date or fact.note_date,
                "source_type": fact.source_type,
                "assertion": fact.assertion,
                "label": fact.note_label,
            }

            if fact.unit:
                entry["unit"] = fact.unit

            found.append({key: value for key, value in entry.items() if value})

    return found


def dicom_facts(citation: dict) -> list[dict]:
    """Keyed values of the header fields a checked series citation read.

    The header is what the server read (``Contract.apply`` keeps no header a
    model wrote). Only the patient's sex is compared: it does not depend on the
    study date. "O" and a missing value say nothing to compare.
    """
    dicom = citation.get("dicom")
    metadata = dicom.get("metadata") if isinstance(dicom, dict) else None

    if not isinstance(metadata, dict):
        return []

    sex = _HEADER_SEX.get(str(metadata.get("PatientSex") or "").strip().upper())

    if sex is None:
        return []

    return [
        {
            "key": "demographics.sex",
            "value": sex,
            "cite": str(citation.get("id") or citation.get("cite") or ""),
            "source_type": "image_header",
            "label": str(citation.get("file") or "series"),
        }
    ]


def from_citations(
    citations: Iterable[dict], facts_under: FactsUnder | None
) -> FactStore:
    """The facts behind checked citations, by the kind of source each came from."""
    store = FactStore()

    for citation in citations:
        if not isinstance(citation, dict):
            continue

        store.add(TABLES, table_facts(citation))
        store.add(NOTES, note_facts(citation, facts_under))
        store.add(IMAGES, dicom_facts(citation))

    return store


# ---------------------------------------------------------------------------
# Comparing them
# ---------------------------------------------------------------------------


class FactStore:
    """Keyed facts by the kind of source that holds them, each tied to its cite."""

    def __init__(self) -> None:
        """Start empty."""
        self._by_source: dict[str, list[Fact]] = {}
        self._cite: dict[str, str] = {}

    def add(self, source: str, facts: list[dict[str, Any]]) -> int:
        """Add facts from one kind of source. Returns how many were usable."""
        kept = 0

        for item in facts:
            fact = self._fact(item)

            if fact is None or fact.fact_id in self._cite:
                continue

            self._by_source.setdefault(source, []).append(fact)
            self._cite[fact.fact_id] = str(item["cite"])
            kept += 1

        return kept

    @staticmethod
    def _fact(item: dict[str, Any]) -> Fact | None:
        key, cite = item.get("key"), item.get("cite")

        if not isinstance(key, str) or not isinstance(cite, str) or not cite:
            return None

        if item.get("value") in (None, ""):
            return None

        attribute = canonical_key(key)
        value = str(item["value"]).strip()
        unit = str(item["unit"]).strip() if item.get("unit") else None
        day = str(item["date"]).strip() if item.get("date") else None
        return Fact(
            fact_id=make_fact_id(cite, 0, 0, attribute, f"{value}|{day}"),
            category=attribute.split(".", 1)[0],
            attribute=attribute,
            value=value,
            unit=unit,
            normalized_value=normalize_value(attribute, value, unit),
            event_date=day,
            date_kind="explicit" if day else "unknown",
            relative_time=None,
            assertion=str(item.get("assertion") or "present"),
            source_type=str(item.get("source_type") or "unknown"),
            note_id=cite,
            note_label=str(item.get("label") or cite),
            note_date=day,
            section=None,
            char_start=0,
            char_end=0,
            quote="",
        )

    def __len__(self) -> int:
        """How many facts the store holds."""
        return sum(len(facts) for facts in self._by_source.values())

    def discrepancies(self) -> list[dict[str, Any]]:
        """What the sources disagree on, in the shape of an answer's discrepancies.

        Each value names the citation it came from (``cite``) and its ``side``:
        values within measurement tolerance of each other share a side.
        """
        found = []

        for conflict in cross_source_conflicts(self._by_source):
            values = [
                {
                    "value": self._shown(value),
                    "date": value.get("note_date"),
                    "cite": self._cite[value["fact_id"]],
                    "side": value["side"] + 1,
                }
                for value in conflict["values"]
            ]
            found.append(
                {
                    "attribute": conflict["attribute"],
                    "kind": conflict["kind"],
                    "severity": _SEVERITY.get(conflict["severity"], "low"),
                    "rationale": conflict["rationale"],
                    "values": [
                        {key: item for key, item in value.items() if item is not None}
                        for value in values
                    ],
                    "preferred": self._cite[conflict["preferred"]["fact_id"]],
                }
            )

        return found

    @staticmethod
    def _shown(value: dict[str, Any]) -> str:
        """The value as written. A negated finding that does not say so gets "no"."""
        text = str(value.get("value") or "")

        if value.get("assertion") != "negated" or not text:
            return text

        return text if _content_tokens(text) & _NEGATION_TOKENS else f"no {text}"
