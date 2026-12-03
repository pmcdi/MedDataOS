"""What cited notes and tables disagree on, worked out by the server.

The facts come from checked citations, never from what an agent says: the
ledger facts inside a verified quote, and the catalog key of a cited cell.
The comparison is the one main's facts store made; its cases are kept here.
"""

from __future__ import annotations

from meddataos.harness.notes.schema import Fact
from meddataos.server.facts import (
    NOTES,
    TABLES,
    FactStore,
    canonical_key,
    dicom_facts,
    from_citations,
    note_facts,
    table_facts,
)


def note(key, value, cite, date, assertion="present", label="note"):
    return {
        "key": key,
        "value": value,
        "cite": cite,
        "date": date,
        "assertion": assertion,
        "source_type": "physician",
        "label": label,
    }


def cell(key, value, cite, date=None, source_type="registry", unit=None):
    return {
        "key": key,
        "value": value,
        "cite": cite,
        "date": date,
        "source_type": source_type,
        "label": "table.csv",
        "unit": unit,
    }


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------


def test_keys_are_brought_to_one_spelling():
    assert canonical_key("Lab.T_Bili") == "lab.bilirubin_total"
    assert canonical_key("lab.plt") == "lab.platelets"
    assert canonical_key("social.smoking_status") == "social_history.smoking"
    assert canonical_key("lab.afp") == "lab.afp"


def test_a_table_breaks_a_tie_between_two_notes():
    store = FactStore()
    store.add(
        NOTES,
        [
            note("social_history.smoking", "Currently smokes daily", "notes.1", "2005-12-15"),
            note("social_history.smoking", "Never smoked", "notes.2", "2006-01-17", "negated"),
        ],
    )
    store.add(TABLES, [cell("social_history.smoking", "Current", "tabular.1")])

    (found,) = store.discrepancies()

    assert found["attribute"] == "social_history.smoking"
    assert found["kind"] == "cross_source_assertion"
    assert [(v["cite"], v["value"], v["side"]) for v in found["values"]] == [
        ("notes.1", "Currently smokes daily", 1),
        ("tabular.1", "Current", 1),
        ("notes.2", "Never smoked", 2),
    ]
    # The later note would win on recency alone. Two sources agreeing outweighs it.
    assert found["preferred"] == "notes.1"
    assert "is recorded by notes and tables" in found["rationale"]


def test_an_age_one_year_apart_is_low_severity_and_the_table_sides_with_one_note():
    store = FactStore()
    store.add(
        NOTES,
        [
            note("demographics.age", "72", "notes.1", "2011-03-14"),
            note("age", "71", "notes.1", "2011-03-14"),
        ],
    )
    store.add(TABLES, [cell("demographics.age", "71", "tabular.2")])

    (found,) = store.discrepancies()

    assert (found["attribute"], found["kind"], found["severity"]) == (
        "demographics.age",
        "cross_source",
        "low",
    )
    sides = {v["value"]: v["side"] for v in found["values"]}
    assert sides["72"] != sides["71"]
    assert "'71' is recorded by notes and tables" in found["rationale"]


def test_a_lab_value_is_compared_only_on_the_same_date():
    store = FactStore()
    store.add(NOTES, [note("lab.afp", "6.0", "notes.1", "2011-03-10")])
    store.add(
        TABLES,
        [
            cell("lab.afp", 6.0, "tabular.1", "2011-03-10", "lab_table", "ng/mL"),
            cell("lab.afp", 212.0, "tabular.1", "2013-11-05", "lab_table", "ng/mL"),
        ],
    )

    assert store.discrepancies() == []

    store.add(TABLES, [cell("lab.platelets", 79, "tabular.2", "2011-03-10", "lab_table")])
    store.add(NOTES, [note("lab.plt", "97", "notes.2", "2011-03-10")])
    (found,) = store.discrepancies()

    assert found["attribute"] == "lab.platelets"
    # The lab system's own result outranks a value transcribed into a note.
    assert found["preferred"] == "tabular.2"
    assert "lab table" in found["rationale"]


def test_disagreement_inside_one_kind_of_source_is_left_to_it():
    # The ledger finds note against note; the server compares notes with tables.
    store = FactStore()
    store.add(
        NOTES,
        [
            note("tumor.location", "segment 4a", "notes.1", "2011-03-18"),
            note("tumor.location", "segment 8", "notes.2", "2011-04-14"),
        ],
    )

    assert store.discrepancies() == []


def test_a_negated_finding_reads_as_one():
    store = FactStore()
    store.add(NOTES, [note("imaging.ascites", "ascites", "notes.1", "2011-03-14", "negated")])
    store.add(
        TABLES,
        [cell("imaging.ascites", "ascites", "tabular.1", "2011-03-18", "chart_table")],
    )

    (found,) = store.discrepancies()

    assert sorted(v["value"] for v in found["values"]) == ["ascites", "no ascites"]


def test_unusable_facts_are_left_out():
    store = FactStore()
    kept = store.add(
        TABLES,
        [
            {"key": "lab.afp", "value": None, "cite": "tabular.1"},
            {"key": "lab.afp", "value": 6.0},
            {"value": 6.0, "cite": "tabular.1"},
            cell("lab.afp", 6.0, "tabular.1", "2011-03-10"),
            cell("lab.afp", 6.0, "tabular.1", "2011-03-10"),
        ],
    )

    assert kept == 1 and len(store) == 1


def test_an_age_in_whole_years_matches_the_same_age_with_decimals():
    store = FactStore()
    store.add(NOTES, [note("demographics.age", "87-year-old", "notes.1", "2005-12-15")])
    store.add(TABLES, [cell("demographics.age", "87.3", "tabular.1")])

    assert store.discrepancies() == []

    store.add(TABLES, [cell("demographics.age", "88.1", "tabular.2")])

    assert [item["attribute"] for item in store.discrepancies()] == ["demographics.age"]


def test_severities_are_ones_the_page_draws():
    store = FactStore()
    store.add(NOTES, [note("tumor.size_cm", "3.87", "notes.1", "2011-03-18")])
    store.add(TABLES, [cell("tumor.size_cm", "6.2", "tabular.1", None, "chart_table")])

    (found,) = store.discrepancies()

    assert found["severity"] in {"high", "medium", "low"}


# ---------------------------------------------------------------------------
# Facts behind a checked table citation
# ---------------------------------------------------------------------------

LAB_SERIES = {
    "view": "series",
    "item": "Platelets",
    "key": "lab.platelets",
    "unit": "10^3/uL",
    "shape": "long",
    "points": [{"row": 4, "date": "2011-04-15", "value": 68, "unit": "10^3/uL"}],
    "superseded": [{"row": 3, "date": "2011-04-15", "value": 61, "unit": "10^3/uL"}],
}


def _table_citation(table: dict, cells: list[dict], cite: str = "tabular.1") -> dict:
    return {"kind": "table", "id": cite, "file": "labs.csv", "table": table, "cells": cells}


def test_a_series_point_is_a_fact_under_the_series_key():
    (fact,) = table_facts(_table_citation(LAB_SERIES, [{"row": 4}]))

    assert fact == {
        "key": "lab.platelets",
        "value": 68,
        "unit": "10^3/uL",
        "date": "2011-04-15",
        "source_type": "lab_table",
        "label": "labs.csv",
        "cite": "tabular.1",
    }


def test_a_superseded_point_is_not_what_the_table_gives():
    assert table_facts(_table_citation(LAB_SERIES, [{"row": 3}])) == []


def test_a_series_without_a_known_key_gives_nothing():
    unknown = {**LAB_SERIES, "key": None}

    assert table_facts(_table_citation(unknown, [{"row": 4}])) == []


VITALS_ROWS = {
    "view": "rows",
    "shape": "wide",
    "roles": {"time": "visit_date"},
    "columns": ["visit_date", "weight_kg", "notes"],
    "rows": {"1": {"visit_date": "2011-06-01", "weight_kg": "80", "notes": "ok"}},
}


def test_a_wide_table_cell_is_keyed_by_its_column_and_dated_by_its_row():
    (fact,) = table_facts(
        _table_citation(VITALS_ROWS, [{"row": 1, "column": "weight_kg", "value": "80"}])
    )

    assert (fact["key"], fact["value"], fact["unit"], fact["date"]) == (
        "vital.weight",
        "80",
        "kg",
        "2011-06-01",
    )
    assert fact["source_type"] == "chart_table"


def test_a_column_with_no_known_meaning_gives_nothing():
    cited = _table_citation(VITALS_ROWS, [{"row": 1, "column": "notes", "value": "ok"}])

    assert table_facts(cited) == []


RECORD_ROWS = {
    "view": "rows",
    "shape": "record",
    "roles": {"start": "rt_start"},
    "columns": ["age", "rt_start"],
    "rows": {"0": {"age": "71", "rt_start": "2006-01-17"}},
}


def test_a_one_row_record_is_a_registry_and_its_dates_are_not_measurement_dates():
    (fact,) = table_facts(_table_citation(RECORD_ROWS, [{"row": 0, "column": "age"}]))

    assert (fact["key"], fact["value"], fact["source_type"]) == (
        "demographics.age",
        "71",
        "registry",
    )
    assert "date" not in fact


LAB_ROWS = {
    "view": "rows",
    "shape": "long",
    "roles": {
        "item": "test",
        "value": "value",
        "unit": "unit",
        "time": "collected_at",
        "code": "loinc",
    },
    "columns": ["collected_at", "test", "loinc", "value", "unit"],
    "rows": {
        "0": {
            "collected_at": "2011-03-10 08:15",
            "test": "Bilirubin, total",
            "loinc": "1975-2",
            "value": "3.4",
            "unit": "mg/dL",
        }
    },
}


def test_a_long_lab_table_value_is_keyed_by_the_test_on_its_row():
    (fact,) = table_facts(_table_citation(LAB_ROWS, [{"row": 0, "column": "value"}]))

    assert (fact["key"], fact["value"], fact["unit"], fact["date"]) == (
        "lab.bilirubin_total",
        "3.4",
        "mg/dL",
        "2011-03-10",
    )
    assert fact["source_type"] == "lab_table"


def test_a_table_citation_without_cells_gives_nothing():
    assert table_facts({"kind": "table", "id": "c1", "table": LAB_SERIES}) == []
    assert table_facts({"kind": "note", "id": "c1"}) == []


# ---------------------------------------------------------------------------
# Facts behind a checked note citation
# ---------------------------------------------------------------------------


def _fact(attribute, value, start, end, note_id="note:1", **extra) -> Fact:
    fields = {
        "fact_id": f"F{start}",
        "category": attribute.split(".")[0],
        "attribute": attribute,
        "value": value,
        "unit": None,
        "normalized_value": None,
        "event_date": "2011-03-10",
        "date_kind": "explicit",
        "relative_time": None,
        "assertion": "present",
        "source_type": "physician",
        "note_id": note_id,
        "note_label": "hepatology",
        "note_date": "2011-03-10",
        "section": None,
        "char_start": start,
        "char_end": end,
        "quote": value,
    }
    return Fact(**{**fields, **extra})


class Ledger:
    """The ledger's facts, looked up as the server does: inside a passage."""

    def __init__(self, facts: list[Fact]) -> None:
        self.facts = facts
        self.asked: list[tuple] = []

    def __call__(self, note_id: str, start: int, end: int) -> list[Fact]:
        self.asked.append((note_id, start, end))
        return [
            fact
            for fact in self.facts
            if fact.note_id == note_id and fact.char_start < end and start < fact.char_end
        ]


def _note_citation(*evidence: dict, cite: str = "notes.1") -> dict:
    return {"kind": "note", "id": cite, "evidence": list(evidence)}


def test_ledger_facts_inside_a_verified_quote_are_the_note_facts():
    ledger = Ledger(
        [
            _fact("lab.platelets", "97", 40, 52),
            _fact("demographics.age", "72", 200, 210),
        ]
    )
    cited = _note_citation({"quote": "Platelets 97", "note_id": "note:1", "start": 38, "end": 60})

    (fact,) = note_facts(cited, ledger)

    assert fact == {
        "key": "lab.platelets",
        "value": "97",
        "cite": "notes.1",
        "date": "2011-03-10",
        "source_type": "physician",
        "assertion": "present",
        "label": "hepatology",
    }


def test_a_quote_the_server_did_not_place_brings_no_facts():
    # A made-up quote is never placed in its note, so it has no offsets.
    ledger = Ledger([_fact("lab.platelets", "97", 40, 52)])
    cited = _note_citation({"quote": "Platelets 97", "note_id": "note:1"})

    assert note_facts(cited, ledger) == []
    assert ledger.asked == []


def test_a_fact_from_another_note_is_not_behind_the_quote():
    ledger = Ledger([_fact("lab.platelets", "97", 40, 52, note_id="note:2")])
    cited = _note_citation({"quote": "x", "note_id": "note:1", "start": 38, "end": 60})

    assert note_facts(cited, ledger) == []


def test_without_a_ledger_a_note_has_no_facts():
    cited = _note_citation({"quote": "x", "note_id": "note:1", "start": 0, "end": 9})

    assert note_facts(cited, None) == []


def test_a_note_and_a_lab_table_that_disagree_on_one_day_are_found():
    ledger = Ledger([_fact("lab.plt", "97", 40, 52, event_date="2011-04-15")])
    cited_note = _note_citation({"quote": "Plt 97", "note_id": "note:1", "start": 40, "end": 52})
    cited_table = _table_citation(LAB_SERIES, [{"row": 4}], cite="c3")

    (found,) = from_citations([cited_note, cited_table], ledger).discrepancies()

    assert found["attribute"] == "lab.platelets"
    assert {v["cite"]: v["value"] for v in found["values"]} == {
        "notes.1": "97",
        "c3": "68 10^3/uL",
    }
    assert found["preferred"] == "c3"
    assert len({v["side"] for v in found["values"]}) == 2


def test_a_note_and_a_table_that_agree_are_no_discrepancy():
    ledger = Ledger([_fact("lab.platelets", "68", 40, 52, event_date="2011-04-15")])
    cited_note = _note_citation({"quote": "Plt 68", "note_id": "note:1", "start": 40, "end": 52})
    cited_table = _table_citation(LAB_SERIES, [{"row": 4}], cite="c3")

    assert from_citations([cited_note, cited_table], ledger).discrepancies() == []


# ---------------------------------------------------------------------------
# Facts behind a checked header read
# ---------------------------------------------------------------------------


def _series(sex: str | None, **metadata) -> dict:
    fields = {"Modality": "CT", "StudyDate": "20060108", **metadata}

    if sex is not None:
        fields["PatientSex"] = sex

    return {"kind": "dicom", "id": "dicom.1", "file": "CT", "dicom": {"metadata": fields}}


def test_the_sex_in_a_series_header_is_a_fact():
    (fact,) = dicom_facts(_series("F"))

    assert (fact["key"], fact["value"], fact["cite"], fact["source_type"]) == (
        "demographics.sex",
        "F",
        "dicom.1",
        "image_header",
    )
    assert "date" not in fact


def test_only_a_sex_the_header_states_is_a_fact():
    assert dicom_facts(_series(None)) == []
    assert dicom_facts(_series("O")) == []
    assert dicom_facts({"kind": "dicom", "id": "dicom.1"}) == []


def test_fields_that_depend_on_the_date_are_not_facts():
    # Images and notes shift dates differently when de-identified: an age or a
    # weight at the study date cannot be compared with a note's.
    found = dicom_facts(_series("M", PatientAge="071Y", PatientWeight="90.7"))

    assert [fact["key"] for fact in found] == ["demographics.sex"]


def test_a_header_whose_sex_is_not_the_notes_is_found():
    ledger = Ledger([_fact("demographics.sex", "male", 40, 52)])
    cited_note = _note_citation({"quote": "87-year-old male", "note_id": "note:1", "start": 38, "end": 60})

    (found,) = from_citations([cited_note, _series("F")], ledger).discrepancies()

    assert found["attribute"] == "demographics.sex"
    assert {v["cite"]: v["value"] for v in found["values"]} == {"notes.1": "male", "dicom.1": "F"}
    assert found["severity"] in {"high", "medium", "low"}


def test_a_header_that_agrees_with_the_notes_is_no_discrepancy():
    ledger = Ledger([_fact("demographics.sex", "male", 40, 52)])
    cited_note = _note_citation({"quote": "87-year-old male", "note_id": "note:1", "start": 38, "end": 60})

    assert from_citations([cited_note, _series("M")], ledger).discrepancies() == []
