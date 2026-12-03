"""A unit written beside a cited number has to be the unit the read gives it.

The number rule says 3.4 came from the read. It does not see "3.4 µmol/L" written
for a bilirubin of 3.4 mg/dL: the same number in a unit seventeen times smaller.
So a number followed by a unit, when the read returned that number with a known
unit, has to carry that unit or one that means the same.
"""

from __future__ import annotations

import json

import pytest
from meddataos.core.datactrl import Case
from meddataos.core.verifier import Answer, units
from meddataos.server.case import case as server_case

LABS = """\
collected_at,test,loinc,value,unit,ref_low,ref_high,flag,status
2011-03-10 08:15,AFP,1834-1,6.0,ng/mL,0.0,6.0,,final
2011-03-10 08:15,"Bilirubin, total",1975-2,0.5,mg/dL,0.2,1.2,,final
2011-04-15 06:10,Platelets,777-3,68,10^3/uL,150,400,L,final
"""
VITALS = "visit_date,weight_kg,bmi\n2011-03-10,80,28.7\n"


@pytest.fixture(scope="module")
def calls(tmp_path_factory) -> dict[str, dict]:
    root = tmp_path_factory.mktemp("units") / "P1"
    root.mkdir()
    (root / "labs.csv").write_text(LABS)
    (root / "vitals.csv").write_text(VITALS)
    opened = Case.open(root)
    tables = {table.label: table for table in opened.report.structured}

    def call(label: str, **arguments) -> dict:
        table = tables[label]
        result = opened.fetch(table.id, **arguments)
        return {
            "tool": "fetch",
            "arguments": {"resource_id": table.id, **arguments},
            "file": label,
            "web_path": f"/case/{label}",
            "modality": "structured",
            "by": "router",
            "table": server_case._call_table({"modality": "structured"}, "fetch", result),
        }

    return {
        "c1": call("labs.csv", view="rows", limit=3),
        "c2": call("labs.csv", view="series", item="Platelets"),
        "c3": call("vitals.csv", view="rows", limit=1),
        "c4": {
            "tool": "fetch",
            "arguments": {"resource_id": "note:1", "view": "text"},
            "file": "note.txt",
            "web_path": "/case/note.txt",
            "modality": "note",
            "by": "router",
            "span": {"start": 0, "end": 30, "origin": 0, "text": "Bilirubin elevated on review."},
        },
    }


def _cell(token: str, row: int, column: str | None = None) -> dict:
    cell = {"row": row, **({"column": column} if column else {})}
    return {"kind": "table", "cite": token, "summary": "s", "cells": [cell]}


def _problem(calls: dict, response: str, *citations: dict) -> str | None:
    text = json.dumps({"response": response, "citations": list(citations)})
    return Answer(text, [], [], calls).problem


def test_the_unit_the_read_gives_passes(calls):
    assert _problem(calls, "Bilirubin was 0.5 mg/dL [cite:c1].", _cell("c1", 1, "value")) is None


def test_another_unit_for_the_same_number_is_refused(calls):
    problem = _problem(calls, "Bilirubin was 0.5 µmol/L [cite:c1].", _cell("c1", 1, "value"))

    assert problem is not None
    assert "0.5 µmol/L" in problem and "mg/dL" in problem


@pytest.mark.parametrize(
    "written",
    ["0.5 mg/dl", "0.5 MG/DL", "0.5mg/dL"],
)
def test_a_unit_spelled_another_way_is_the_same_unit(calls, written):
    response = f"Bilirubin was {written} [cite:c1]."

    assert _problem(calls, response, _cell("c1", 1, "value")) is None


def test_units_that_mean_the_same_pass(calls):
    # 10^3/uL and 10^9/L are one count: thousands per microlitre.
    response = "Platelets were 68 x10^9/L [cite:c2]."

    assert _problem(calls, response, _cell("c2", 2)) is None


def test_a_series_point_carries_its_unit(calls):
    response = "Platelets were 68 mg/dL [cite:c2]."

    assert "10^3/uL" in (_problem(calls, response, _cell("c2", 2)) or "")


def test_a_wide_table_column_gives_its_unit(calls):
    good = "Weight was 80 kg [cite:c3]."
    bad = "Weight was 80 lb [cite:c3]."
    cited = _cell("c3", 0, "weight_kg")

    assert _problem(calls, good, cited) is None
    assert "kg" in (_problem(calls, bad, cited) or "")


def test_a_number_written_without_a_unit_is_left_to_the_number_rule(calls):
    assert _problem(calls, "Bilirubin was 0.5 [cite:c1].", _cell("c1", 1, "value")) is None


def test_a_sentence_that_also_cites_a_note_is_still_held_to_the_table_unit(calls):
    note = {
        "kind": "note",
        "cite": "c4",
        "summary": "s",
        "evidence": [{"claim": "c", "quote": "Bilirubin elevated"}],
    }
    response = "Bilirubin elevated [cite:c4], at 0.5 µmol/L [cite:c1]."

    assert "mg/dL" in (_problem(calls, response, note, _cell("c1", 1, "value")) or "")


def test_a_number_the_read_has_in_two_units_passes_in_either():
    table = {
        "view": "series",
        "unit": "mg/dL",
        "points": [
            {"row": 1, "value": 3.4, "unit": "mg/dL", "reported": {"value": 58, "unit": "umol/L"}}
        ],
    }
    calls = {"c1": {"table": table}}

    assert units.problem("Bilirubin was 58 µmol/L [cite:c1].", calls) is None
    assert units.problem("Bilirubin was 3.4 mg/dL [cite:c1].", calls) is None
    assert units.problem("Bilirubin was 3.4 µmol/L [cite:c1].", calls) is not None


def test_a_value_whose_unit_the_read_does_not_say_is_not_judged():
    table = {"view": "rows", "columns": ["score"], "rows": {"0": {"score": "4.0"}}}

    assert units.problem("The score was 4.0 mg/dL [cite:c1].", {"c1": {"table": table}}) is None


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("µmol/L", "umol/L", True),
        ("μmol/L", "umol/l", True),
        ("10^3/uL", "10^9/L", True),
        ("K/uL", "10^3/µL", True),
        ("ng/mL", "µg/L", True),
        ("U/L", "IU/L", True),
        ("cGy", "Gy", False),
        ("mg/dL", "mmol/L", False),
        ("cm³", "mL", True),
    ],
)
def test_which_units_mean_the_same(one, other, same):
    assert units.same(one, other) is same
