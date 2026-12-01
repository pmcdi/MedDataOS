"""Sources that disagree: what each value is checked against."""

from __future__ import annotations

import pytest
from meddataos.core.verifier import discrepancies

NOTE = {
    "id": "notes.1",
    "kind": "note",
    "file": "path.pdf",
    "evidence": [{"quote": "3.2 cm mass, resected March 14, 2011"}],
    "basis": {"type": "quote", "checked": "server", "by": "notes"},
}
TABLE = {
    "id": "tabular.1",
    "kind": "table",
    "file": "registry.csv",
    "table": {"view": "rows", "rows": {"0": {"size": "3.87", "date": "2011-03-14"}}},
    # No cells were named, so its basis is not "cell". What the read returned stands.
    "basis": {"type": "file", "checked": "none", "by": "tabular"},
}
RECORDS = {item["id"]: discrepancies.record_of(item) for item in (NOTE, TABLE)}


def disagreement(**changes) -> list[dict]:
    item = {
        "attribute": "tumor.size_cm",
        "severity": "high",
        "preferred": "notes.1",
        "values": [
            {"value": "3.2", "unit": "cm", "cite": "notes.1"},
            {"value": 3.87, "date": "2011-03-14", "cite": "tabular.1"},
        ],
    }
    return [{**item, **changes}]


def values(*pairs: tuple) -> list[dict]:
    return [{"value": value, "cite": cite} for value, cite in pairs]


def test_values_their_citations_hold_pass():
    dated = values(("2011-03-14", "notes.1"), ("3.87", "tabular.1"))

    assert discrepancies.problem(disagreement(), RECORDS) is None
    # The quote writes the date in words.
    assert discrepancies.problem(disagreement(values=dated), RECORDS) is None
    assert discrepancies.problem(None, RECORDS) is None
    assert discrepancies.problem([], RECORDS) is None


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"values": values(("4.1", "notes.1"), ("3.87", "tabular.1"))}, "4.1 is not"),
        # A value has to be in its own source, not in the other one.
        ({"values": values(("3.87", "notes.1"), ("3.2", "tabular.1"))}, "3.87 is not"),
        ({"values": values(("3.2", "c9"), ("3.87", "tabular.1"))}, "c9 is not a cit"),
        ({"values": values(("3.2", "notes.1"), ("14", "notes.1"))}, "one citation"),
        ({"values": values(("3.2", "notes.1"), ("3.20", "tabular.1"))}, "agree"),
        ({"preferred": "c4"}, "preferred is c4"),
        # A difference is arithmetic nobody returned.
        ({"rationale": "They differ by 0.67 cm."}, "rationale gives 0.67"),
        ({"values": values(("3.2", "notes.1"))}, "discrepancies.0.values"),
        ({"severity": "dire"}, "discrepancies.0.severity"),
    ],
)
def test_one_that_cannot_be_shown_is_sent_back(changes, why):
    problem = discrepancies.problem(disagreement(**changes), RECORDS)

    assert why in problem
    assert "or leave it out" in problem


def test_a_rationale_may_repeat_either_side():
    text = "Pathology gives 3.2 and the registry 3.87."

    assert discrepancies.problem(disagreement(rationale=text), RECORDS) is None


@pytest.mark.parametrize(
    ("citation", "call"),
    [
        # A model's reading of a slice, and quotes nobody located.
        ({"kind": "imaging", "dicom": {"previews": [{}]}}, None),
        ({**NOTE, "basis": {"checked": "none"}}, None),
        ({"kind": "note", "evidence": NOTE["evidence"]}, {"modality": "note"}),
        # A computed value with nothing behind it to compare with.
        ({"kind": "derived", "result": {"value": 3.2}}, {"modality": "dicom"}),
        # The router's own citation is checked by its call, not by what it wrote.
        ({"kind": "table", "table": TABLE["table"]}, {"modality": "structured"}),
    ],
)
def test_what_nobody_checked_backs_no_number(citation, call):
    record = discrepancies.record_of(citation, call)
    records = {"c1": record, "tabular.1": RECORDS["tabular.1"]}
    disputed = values(("3.2", "c1"), ("3.87", "tabular.1"))

    problem = discrepancies.problem(disagreement(values=disputed, preferred=None), records)

    assert "3.2 is not in what c1 holds" in problem


def test_a_header_value_is_held_and_an_identifier_is_not():
    metadata = {"StudyDate": "2004-02-24", "PatientID": "77"}
    record = discrepancies.record_of(
        {"kind": "imaging"}, {"dicom": {"metadata": metadata}}
    )

    assert discrepancies._unsupported("2004-02-24", record) == []
    assert discrepancies._unsupported("77", record) == ["77"]


def test_the_server_says_the_file_and_the_side_of_each_value():
    item = disagreement(
        values=[
            {"value": "3.2", "unit": "cm", "cite": "notes.1", "file": "forged.txt"},
            {"value": "3.87", "cite": "tabular.1"},
            {"value": "3.20", "cite": "tabular.1"},
        ]
    )
    (shown,) = discrepancies.finished(item, [NOTE, TABLE])

    assert [value["side"] for value in shown["values"]] == [1, 2, 1]
    assert [value["file"] for value in shown["values"]][:2] == ["path.pdf", "registry.csv"]


def test_the_same_number_in_another_unit_is_another_value():
    item = disagreement(
        values=[
            {"value": "3.2", "unit": "cm", "cite": "notes.1"},
            {"value": "3.2", "unit": "mm", "cite": "tabular.1"},
        ]
    )
    (shown,) = discrepancies.finished(item, [NOTE, TABLE])

    assert [value["side"] for value in shown["values"]] == [1, 2]
