"""Disagreements between cited notes and tables reach the answer.

The router may miss that a note and a table give different values for one thing.
The server compares the facts behind every checked citation of the question
(its own and the agents' findings) and adds what disagrees to the answer.
"""

from __future__ import annotations

import json

import pytest
from meddataos.core.datactrl import tools
from meddataos.core.verifier.contract import Contract
from meddataos.harness.notes.schema import Fact
from meddataos.server import dispatch, findings
from meddataos.server.case import case
from meddataos.server.findings import Finding
from meddataos.server.state import state

from tests.server.test_router_answer import Question

NOTE = (
    "Hepatology clinic note. Date: 2011-03-10.\n"
    "Platelets 97 today. No ascites.\n"
)
LABS = """\
collected_at,test,loinc,value,unit
2011-03-10 08:15,Platelets,777-3,79,10^3/uL
2011-08-16 09:10,AFP,1834-1,2.9,ng/mL
"""
QUOTE = "Platelets 97"


def _ledger_fact(note_id: str, value: str = "97") -> Fact:
    start = NOTE.index(QUOTE)
    return Fact(
        fact_id="F1",
        category="lab",
        attribute="lab.platelets",
        value=value,
        unit=None,
        normalized_value=None,
        event_date="2011-03-10",
        date_kind="explicit",
        relative_time=None,
        assertion="present",
        source_type="physician",
        note_id=note_id,
        note_label="hepatology",
        note_date="2011-03-10",
        section=None,
        char_start=start,
        char_end=start + len(QUOTE),
        quote=QUOTE,
    )


class Ledger:
    def __init__(self, facts: list[Fact]) -> None:
        self.facts = facts

    def __call__(self, note_id: str, start: int, end: int) -> list[Fact]:
        return [
            fact
            for fact in self.facts
            if fact.note_id == note_id and fact.char_start < end and start < fact.char_end
        ]


@pytest.fixture
def opened(monkeypatch, tmp_path) -> Question:
    """A case with one note and a lab table, and a ledger with the note's platelets."""
    asked = Question(monkeypatch)
    root = tmp_path / "P1"
    root.mkdir()
    (root / "2011-03-10-hepatology.txt").write_text(NOTE)
    (root / "labs.csv").write_text(LABS)
    monkeypatch.setattr(state, "root", root)
    monkeypatch.setattr(state, "report", tools.discover(str(root)))
    monkeypatch.setattr(state, "save", lambda: None)
    (note,) = state.report["notes"]
    asked.note_id = note["id"]
    asked.table_id = state.report["structured"][0]["id"]
    monkeypatch.setattr(dispatch, "facts_under", Ledger([_ledger_fact(note["id"])]))
    return asked


def _reads(asked: Question) -> dict:
    """The router reads the note and the platelet series itself."""
    state.calls["s1"] = {}
    note = case.run("fetch", {"resource_id": asked.note_id, "view": "text"}, "s1")
    series = case.run(
        "fetch",
        {"resource_id": asked.table_id, "view": "series", "item": "Platelets"},
        "s1",
    )
    assert (note["cite"], series["cite"]) == ("c1", "c2")
    return dict(state.calls["s1"])


def _answer(discrepancies: list | None = None) -> str:
    body = {
        "response": "Platelets were 97 in the clinic note [cite:c1] "
        "and 79 in the lab table [cite:c2].",
        "citations": [
            {
                "kind": "note",
                "cite": "c1",
                "summary": "Platelets 97 in clinic.",
                "evidence": [{"claim": "platelets 97", "quote": QUOTE}],
            },
            {
                "kind": "table",
                "cite": "c2",
                "summary": "Platelets 79.",
                "cells": [{"row": 0, "value": 79}],
            },
        ],
    }

    if discrepancies is not None:
        body["discrepancies"] = discrepancies

    return json.dumps(body)


def test_a_table_read_records_the_layout_its_cells_are_keyed_by(opened):
    calls = _reads(opened)
    table = calls["c2"]["table"]

    assert table["shape"] == "long"
    assert table["roles"]["item"] == "test"
    assert table["key"] == "lab.platelets"

    rows = case.run(
        "fetch", {"resource_id": opened.table_id, "view": "rows", "limit": 1}, "s1"
    )
    record = state.calls["s1"][rows["cite"]]["table"]
    citation = {"kind": "table", "cite": rows["cite"], "cells": [{"row": 0, "column": "value"}]}
    Contract.apply(citation, state.calls["s1"][rows["cite"]])

    assert record["shape"] == "long"
    assert citation["table"]["shape"] == "long"
    assert citation["table"]["roles"]["value"] == "value"


def test_a_note_and_a_table_that_disagree_are_added_to_the_answer(opened):
    shown, _ = opened.run([_answer()], calls=_reads(opened))

    (found,) = json.loads(shown)["discrepancies"]
    assert found["attribute"] == "lab.platelets"
    assert found["preferred"] == "c2"
    values = {value["cite"]: value for value in found["values"]}
    assert values["c1"]["value"] == "97"
    assert values["c2"]["value"].startswith("79")
    assert values["c1"]["side"] != values["c2"]["side"]
    assert values["c1"]["file"] == "2011-03-10-hepatology.txt"
    assert values["c2"]["file"] == "labs.csv"
    assert values["c2"]["by"] == "router"


def test_one_the_router_already_gave_is_not_given_twice(opened):
    own = [
        {
            "attribute": "lab.plt",
            "rationale": "The lab system outranks a transcribed value.",
            "preferred": "c2",
            "values": [{"value": "97", "cite": "c1"}, {"value": "79", "cite": "c2"}],
        }
    ]
    shown, _ = opened.run([_answer(own)], calls=_reads(opened))

    (found,) = json.loads(shown)["discrepancies"]
    assert found["rationale"] == "The lab system outranks a transcribed value."


def test_the_router_cannot_set_its_own_sides(opened, monkeypatch):
    monkeypatch.setattr(dispatch, "facts_under", Ledger([]))
    forged = [
        {
            "attribute": "lab.platelets",
            "by": "server",
            "values": [
                {"value": "97", "cite": "c1", "side": 1},
                {"value": "79", "cite": "c2", "side": 1},
            ],
        }
    ]
    shown, _ = opened.run([_answer(forged)], calls=_reads(opened))

    (found,) = json.loads(shown)["discrepancies"]
    assert [value["side"] for value in found["values"]] == [1, 2]
    assert "by" not in found


def test_values_that_agree_add_nothing(opened, monkeypatch):
    monkeypatch.setattr(
        dispatch, "facts_under", Ledger([_ledger_fact(opened.note_id, "79")])
    )
    shown, _ = opened.run([_answer()], calls=_reads(opened))

    assert "discrepancies" not in json.loads(shown)


def test_without_a_ledger_nothing_is_added(opened, monkeypatch):
    monkeypatch.setattr(dispatch, "facts_under", Ledger([]))
    shown, _ = opened.run([_answer()], calls=_reads(opened))

    assert "discrepancies" not in json.loads(shown)


# ---------------------------------------------------------------------------
# Findings the agents sent
# ---------------------------------------------------------------------------


def _held(note_id: str) -> dict[str, Finding]:
    start = NOTE.index(QUOTE)
    noted = {
        "id": "notes.1",
        "finding": "notes.1",
        "kind": "note",
        "file": "2011-03-10-hepatology.txt",
        "web_path": "/case/2011-03-10-hepatology.txt",
        "agent": "notes",
        "summary": "Platelets 97.",
        "evidence": [
            {"quote": QUOTE, "note_id": note_id, "start": start, "end": start + len(QUOTE)}
        ],
        "basis": {"type": "quote", "checked": "server", "by": "notes"},
    }
    tabled = {
        "id": "tabular.1",
        "finding": "tabular.1",
        "kind": "table",
        "file": "labs.csv",
        "web_path": "/case/labs.csv",
        "agent": "tabular",
        "summary": "Platelets 79.",
        "table": {
            "view": "series",
            "key": "lab.platelets",
            "shape": "long",
            "points": [{"row": 0, "date": "2011-03-10", "value": 79}],
        },
        "cells": [{"row": 0, "value": 79}],
        "basis": {"type": "cell", "checked": "server", "by": "tabular"},
    }
    return {
        "notes.1": Finding("notes.1", "notes", "Platelets were 97 [cite:notes.1].", noted),
        "tabular.1": Finding(
            "tabular.1", "tabular", "Platelets were 79 [cite:tabular.1].", tabled
        ),
    }


def test_a_finding_the_router_left_out_still_shows_its_side(opened):
    # The router cites only the note. The table finding disagrees, so it is
    # added, with its citation, so the page can open it.
    state.findings["s1"] = _held(opened.note_id)
    answer = json.dumps({"response": "Platelets were 97 [cite:notes.1].", "citations": []})
    shown, _ = opened.run([answer], calls={})

    parsed = json.loads(shown)
    (found,) = parsed["discrepancies"]
    assert {value["cite"] for value in found["values"]} == {"notes.1", "tabular.1"}
    assert found["preferred"] == "tabular.1"
    assert {item["id"] for item in parsed["citations"]} == {"notes.1", "tabular.1"}


def test_the_fallback_answer_shows_them_too(opened):
    state.findings["s1"] = _held(opened.note_id)
    refused = json.dumps(
        {
            "response": "Platelets were 12 [cite:c9].",
            "citations": [{"kind": "note", "cite": "c9", "summary": "x"}],
        }
    )
    shown, _ = opened.run([refused], calls={})

    parsed = json.loads(shown)
    assert parsed["response"].startswith(findings.STITCHED_INTRO)
    (found,) = parsed["discrepancies"]
    assert found["attribute"] == "lab.platelets"


def test_an_agent_is_told_what_its_findings_disagree_with(opened):
    held = _held(opened.note_id)
    state.findings["s1"] = {"tabular.1": held["tabular.1"]}

    said = findings.disagreements("s1", dispatch.facts_under, ["notes.1"])
    assert said == []

    state.findings["s1"] = held
    (line,) = findings.disagreements("s1", dispatch.facts_under, ["notes.1"])
    assert line["attribute"] == "lab.platelets"
    assert {value["cite"] for value in line["values"]} == {"notes.1", "tabular.1"}


class Consulted:
    """A tabular agent that read the platelet series and cites it."""

    background_only = False

    def __init__(self, reply: str, calls: dict) -> None:
        self.text = reply
        self.calls = calls
        self.messages: list[dict] = []

    async def reply(self) -> str:
        return self.text

    def own_calls(self) -> dict:
        return self.calls


def test_the_router_is_told_what_an_agents_findings_disagree_with(opened):
    import asyncio

    state.findings["s1"] = {"notes.1": _held(opened.note_id)["notes.1"]}
    state.calls["s1"] = {}
    read = case.run(
        "fetch",
        {"resource_id": opened.table_id, "view": "series", "item": "Platelets"},
        "s1",
        by="tabular",
    )
    token = read["cite"]
    reply = json.dumps(
        {
            "response": f"Platelets were 79 on 2011-03-10 [cite:{token}].",
            "citations": [
                {
                    "kind": "table",
                    "cite": token,
                    "summary": "Platelets 79.",
                    "cells": [{"row": 0, "value": 79}],
                }
            ],
        }
    )
    conversation = Consulted(reply, {token: state.calls["s1"][token]})

    result = asyncio.run(dispatch.run_consult("tabular", conversation, "s1"))

    assert result["status"] == "ok"
    (said,) = result["disagreements"]
    assert said["attribute"] == "lab.platelets"
    assert {value["cite"] for value in said["values"]} == {"notes.1", "tabular.1"}
    assert said["preferred"] == "tabular.1"


def test_a_series_header_whose_sex_is_not_the_notes_is_added(monkeypatch, tmp_path):
    pytest.importorskip("pydicom")
    from pydicom.uid import generate_uid

    from tests.core.datactrl.test_dicom import _write_tiny_ct

    note = "Consult note. 87-year-old male with glottic cancer.\n"
    quote = "87-year-old male"
    asked = Question(monkeypatch)
    root = tmp_path / "P1"
    (root / "ct").mkdir(parents=True)
    (root / "consult.txt").write_text(note)
    series_uid = generate_uid()

    for i in range(2):
        _write_tiny_ct(
            root / "ct" / f"img{i}.dcm", series_uid=series_uid, instance_number=i + 1, sex="F"
        )

    monkeypatch.setattr(state, "root", root)
    monkeypatch.setattr(state, "report", tools.discover(str(root)))
    monkeypatch.setattr(state, "save", lambda: None)
    note_id = state.report["notes"][0]["id"]
    series_id = state.report["dicom"][0]["id"]
    start = note.index(quote)
    sex = Fact(
        **{
            **_ledger_fact(note_id).__dict__,
            "fact_id": "S1",
            "category": "demographics",
            "attribute": "demographics.sex",
            "value": "male",
            "char_start": start,
            "char_end": start + len(quote),
            "quote": quote,
        }
    )
    monkeypatch.setattr(dispatch, "facts_under", Ledger([sex]))
    state.calls["s1"] = {}
    case.run("fetch", {"resource_id": note_id, "view": "text"}, "s1")
    case.run("fetch", {"resource_id": series_id, "view": "metadata"}, "s1")
    answer = json.dumps(
        {
            "response": "The notes describe a man [cite:c1]; the CT header is on file [cite:c2].",
            "citations": [
                {
                    "kind": "note",
                    "cite": "c1",
                    "summary": "Male.",
                    "evidence": [{"claim": "male", "quote": quote}],
                },
                {"kind": "imaging", "cite": "c2", "summary": "CT header.", "fields": ["PatientSex"]},
            ],
        }
    )

    shown, _ = asked.run([answer], calls=dict(state.calls["s1"]))

    (found,) = json.loads(shown)["discrepancies"]
    assert found["attribute"] == "demographics.sex"
    assert {value["cite"]: value["value"] for value in found["values"]} == {
        "c1": "male",
        "c2": "F",
    }
