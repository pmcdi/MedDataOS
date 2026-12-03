"""A saved answer is checked again against the case folder, with no model.

``verify`` reads the audit of a case and repeats every read an answer cites: a
quote has to be at its place in the note, a cell has to hold its value, a
computed value has to be what was printed, and each sentence's numbers have to
be in what it cites. It also says whether the files and the audit itself are
unchanged. What a model judged (an image it looked at, whether a quote supports
its sentence) cannot be repeated without one, and is counted, not checked.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from meddataos.core.datactrl import tools
from meddataos.server import dispatch, store, verify
from meddataos.server.case import case
from meddataos.server.findings import Finding
from meddataos.server.state import state

from tests.server.test_router_answer import Question

NOTE = "Hepatology clinic note. Date: 2011-03-10.\nPlatelets 97 today. No ascites.\n"
LABS = """\
collected_at,test,loinc,value,unit
2011-03-10 08:15,Platelets,777-3,97,10^3/uL
2011-08-16 09:10,AFP,1834-1,2.9,ng/mL
"""
NOTE_NAME = "2011-03-10-hepatology.txt"


@pytest.fixture
def opened(monkeypatch, tmp_path) -> Question:
    """A case with one note and a lab table, whose audit is a real store."""
    monkeypatch.setenv("MEDDATAOS_STORE", str(tmp_path / "store"))
    asked = Question(monkeypatch)
    root = tmp_path / "P1"
    root.mkdir()
    (root / NOTE_NAME).write_text(NOTE)
    (root / "labs.csv").write_text(LABS)
    monkeypatch.setattr(state, "root", root)
    monkeypatch.setattr(state, "report", tools.discover(str(root)))
    monkeypatch.setattr(state, "save", lambda: None)
    asked.root = root
    asked.note_id = state.report["notes"][0]["id"]
    asked.table_id = state.report["structured"][0]["id"]
    return asked


def _ask(asked: Question, response: str, citations: list, *, exec_output=None) -> dict:
    """The router reads the note and the platelets, answers, and the run is saved."""
    state.calls["s1"] = {}
    state.runs["s1"] = {
        "run_id": f"r{len(store.list_audit_runs(asked.root)) + 1}",
        "question": "What were the platelets?",
        "started_at": "2026-12-03T10:00:00+00:00",
        "refusals": [],
    }
    case.run("fetch", {"resource_id": asked.note_id, "view": "text"}, "s1")
    case.run(
        "fetch",
        {"resource_id": asked.table_id, "view": "series", "item": "Platelets"},
        "s1",
    )

    if exec_output is not None:
        case.remember_output("s1", "exec", {"command": "python v.py"}, exec_output)

    calls = dict(state.calls["s1"])
    asked.run([json.dumps({"response": response, "citations": citations})], calls=calls)
    return store.list_audit_runs(asked.root)[0]


QUOTED = {
    "kind": "note",
    "cite": "c1",
    "summary": "Platelets 97 in clinic.",
    "evidence": [{"claim": "platelets 97", "quote": "Platelets 97 today"}],
}
CELL = {
    "kind": "table",
    "cite": "c2",
    "summary": "Platelets 97.",
    "cells": [{"row": 0, "value": 97}],
}
ANSWER = "Platelets were 97 in clinic [cite:c1], and the lab gave 97 [cite:c2]."


def _checks(report: verify.Report, status: str) -> list[str]:
    return [check.what for run in report.runs for check in run.checks if check.status == status]


def test_an_unchanged_case_passes_every_check(opened):
    _ask(opened, ANSWER, [QUOTED, CELL])

    report = verify.check(opened.root)

    assert report.ok
    assert _checks(report, "fail") == []
    passed = _checks(report, "pass")
    assert "audit chain" in passed
    assert any(item.startswith("file") for item in passed)
    assert any(item.startswith("quote") for item in passed)
    assert any(item.startswith("cell") for item in passed)
    assert "numbers" in passed
    assert report.head == store.chain_head(opened.root)


def test_a_note_edited_after_the_answer_fails_its_file_and_its_quote(opened):
    _ask(opened, ANSWER, [QUOTED, CELL])
    (opened.root / NOTE_NAME).write_text(NOTE.replace("Platelets 97", "Platelets 79"))

    report = verify.check(opened.root)

    assert not report.ok
    failed = _checks(report, "fail")
    assert any(item.startswith(f"file {NOTE_NAME}") for item in failed)
    assert any(item.startswith("quote") for item in failed)


def test_a_table_edited_after_the_answer_fails_its_cell(opened):
    _ask(opened, ANSWER, [QUOTED, CELL])
    (opened.root / "labs.csv").write_text(LABS.replace(",97,", ",79,"))

    failed = _checks(verify.check(opened.root), "fail")

    assert any(item.startswith("cell") for item in failed)
    assert any(item.startswith("file labs.csv") for item in failed)


def test_an_audit_edited_after_the_fact_fails_its_chain(opened):
    _ask(opened, ANSWER, [QUOTED, CELL])

    with sqlite3.connect(store.db_path(opened.root)) as connection:
        connection.execute("UPDATE audit_runs SET question = 'Something else?'")

    failed = _checks(verify.check(opened.root), "fail")

    assert "audit chain" in failed


def test_a_computed_value_is_checked_against_what_was_printed(opened):
    printed = {"exit_code": 0, "stdout": "volume_ml: 12.5\n", "stderr": ""}
    derived = {
        "kind": "derived",
        "cite": "c3",
        "summary": "Volume.",
        "method": "Voxel count times voxel volume.",
        "result": {"value": 12.5, "unit": "mL"},
        "inputs": [{"cite": "c3", "label": "computation"}],
    }
    _ask(opened, "The volume is 12.5 mL [cite:c3].", [derived], exec_output=printed)

    report = verify.check(opened.root)

    assert report.ok
    passed = _checks(report, "pass")
    assert any(item.startswith("computed") for item in passed)
    assert any(item.startswith("output") for item in passed)


def test_findings_are_checked_with_what_their_agents_wrote(opened):
    start = NOTE.index("Platelets 97 today")
    citation = {
        "kind": "note",
        "cite": "c9",
        "summary": "Platelets 97.",
        "evidence": [{"quote": "Platelets 97 today", "note_id": opened.note_id}],
    }
    read = {
        "tool": "fetch",
        "arguments": {"resource_id": opened.note_id, "view": "span", "start": start, "end": start + 30},
        "file": NOTE_NAME,
        "web_path": f"/case/{NOTE_NAME}",
        "modality": "note",
        "patient_id": "P1",
        "by": "notes",
        "span": {"start": start, "end": start + 30, "origin": start, "text": NOTE[start : start + 30]},
    }
    from meddataos.core.verifier.contract import Contract

    Contract.apply(citation, read)
    citation.update(
        id="notes.1",
        finding="notes.1",
        agent="notes",
        basis={"type": "quote", "checked": "server", "by": "notes"},
    )
    state.findings["s1"] = {
        "notes.1": Finding("notes.1", "notes", "Platelets were 97 [cite:notes.1].", citation)
    }
    _ask(opened, "Platelets were 97 [cite:notes.1].", [])

    report = verify.check(opened.root)

    assert report.ok
    assert any(item.startswith("quote") for item in _checks(report, "pass"))
    assert "numbers" in _checks(report, "pass")


def test_what_only_a_model_could_judge_is_counted_not_checked(opened, monkeypatch):
    _ask(opened, ANSWER, [QUOTED, CELL])
    run = store.list_audit_runs(opened.root)[0]
    answer = json.loads(run["answer"])
    answer["citations"].append(
        {"id": "dicom.1", "kind": "dicom", "basis": {"type": "model_read", "checked": "none"}}
    )

    checks = verify.check_run({**run, "answer": json.dumps(answer)}, opened.root)

    assert [check.what for check in checks if check.status == "not_checked"] == [
        "image read dicom.1"
    ]


def test_a_plain_answer_has_nothing_to_check_again(opened):
    state.runs["s1"] = {"run_id": "r1", "question": "Hi", "started_at": "t", "refusals": []}
    opened.run(["Hello, I can answer questions about this patient."], calls={})

    report = verify.check(opened.root)

    assert report.ok
    assert _checks(report, "fail") == []


def test_the_command_line_exits_nonzero_on_a_failure(opened, capsys):
    _ask(opened, ANSWER, [QUOTED, CELL])
    capsys.readouterr()  # The server's log lines from asking.

    assert verify.main([str(opened.root)]) == 0
    assert "All checks passed" in capsys.readouterr().out

    (opened.root / NOTE_NAME).write_text("Rewritten.")

    assert verify.main([str(opened.root), "--json"]) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is False
    assert printed["runs"][0]["checks"]


def test_the_command_line_can_check_one_run(opened, capsys):
    first = _ask(opened, ANSWER, [QUOTED, CELL])
    _ask(opened, ANSWER, [QUOTED, CELL])
    capsys.readouterr()  # The server's log lines from asking.

    assert verify.main([str(opened.root), "--run", first["run_id"], "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in printed["runs"]] == [first["run_id"]]


def test_a_run_saved_before_findings_were_kept_is_not_judged_on_them(opened):
    test_findings_are_checked_with_what_their_agents_wrote(opened)
    run = store.list_audit_runs(opened.root)[0]
    answer = json.loads(run["answer"])
    answer["response"] = "Platelets were 12 [cite:notes.1]."

    checks = verify.check_run({**run, "answer": json.dumps(answer), "findings": []}, opened.root)
    (numbers,) = [check for check in checks if check.what == "numbers"]

    assert numbers.status == "pass"
    assert "notes.1 were not judged" in numbers.detail


def test_a_run_saved_before_outputs_were_kept_says_so(opened):
    test_a_computed_value_is_checked_against_what_was_printed(opened)
    run = store.list_audit_runs(opened.root)[0]
    calls = [
        {key: value for key, value in call.items() if key not in ("output", "output_sha256")}
        for call in run["calls"]
    ]

    checks = verify.check_run({**run, "calls": calls}, opened.root)
    (computed,) = [check for check in checks if check.what == "computed c3"]

    assert computed.status == "not_checked"
    assert "predates" in computed.detail
