"""Numbers in a sentence that cites a note have to be in the quotes it cites.

A sentence cited to a note was only held to its quote being real: "Treatment was
completed with 70 Gy [cite:c1]" passed on the quote "Treatment completed". Now its
numbers and dates have to be in the quotes it cites, or in the other reads and
findings of the sentence.

Quotes paraphrase ("fifty-one Gy", "~22 mo"), so the rule starts by logging what
it would refuse (``HARNESS_QUOTE_NUMBERS=log``, the default), saved with the run
for review. ``enforce`` sends such an answer back; ``off`` does neither.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from meddataos.core.verifier import Answer
from meddataos.server import dispatch, store
from meddataos.server.state import state

from tests.server.test_router_answer import Question, _note_citation, _note_read

COMPLETION = "Treatment completed on 2006-02-13. Tolerated well with grade 2 mucositis."
WRITTEN = "Radiotherapy completed on February 13, 2006, as planned."
READS = {
    "c1": _note_read("c1", COMPLETION, "completion.txt"),
    "c2": _note_read("c2", WRITTEN, "letter.txt"),
    "c3": {
        "tool": "fetch",
        "arguments": {"resource_id": "t", "view": "series", "item": "Albumin"},
        "file": "labs.csv",
        "web_path": "/case/labs.csv",
        "modality": "structured",
        "patient_id": "P1",
        "by": "router",
        "table": {
            "view": "series",
            "key": "lab.albumin",
            "points": [{"row": 2, "date": "2006-02-13", "value": 4.0}],
        },
    },
    "c4": {
        "tool": "fetch",
        "arguments": {"resource_id": "d", "view": "preview"},
        "file": "CT",
        "web_path": "/case/CT",
        "modality": "dicom",
        "patient_id": "P1",
        "by": "router",
        "dicom": {"previews": [{"web_path": "/case/CT", "slice_index": 40}]},
    },
}

COMPLETED = _note_citation("c1", "completed", "Treatment completed on 2006-02-13")
MADE_UP_DOSE = json.dumps(
    {
        "response": "Treatment was completed with 70 Gy [cite:c1].",
        "citations": [COMPLETED],
    }
)
QUOTED_DATE = json.dumps(
    {
        "response": "Treatment was completed on 2006-02-13 [cite:c1].",
        "citations": [COMPLETED],
    }
)


@pytest.fixture
def asked(monkeypatch) -> Question:
    asked = Question(monkeypatch)
    audited: list[dict] = []
    monkeypatch.setattr(state, "root", object())
    monkeypatch.setattr(state, "save", lambda: None)
    monkeypatch.setattr(store, "append_audit_run", lambda root, run: audited.append(run))
    state.runs["s1"] = {"run_id": "r1", "question": "q", "started_at": "t", "refusals": []}
    asked.audited = audited
    return asked


def _mode(monkeypatch, mode: str) -> None:
    monkeypatch.setenv("HARNESS_QUOTE_NUMBERS", mode)


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


def _problem(response: str, citations: list) -> str | None:
    text = json.dumps({"response": response, "citations": citations})
    return Answer(text, [], [], READS).quote_number_problem


def test_a_number_the_quote_does_not_give_is_found():
    problem = _problem("Treatment was completed with 70 Gy [cite:c1].", [COMPLETED])

    assert problem is not None
    assert "70" in problem and "quote" in problem


def test_numbers_and_dates_in_the_quote_pass():
    assert _problem("Treatment was completed on 2006-02-13 [cite:c1].", [COMPLETED]) is None


def test_a_date_the_quote_writes_in_words_may_be_given_as_iso():
    written = _note_citation("c2", "completed", "completed on February 13, 2006")

    assert _problem("Radiotherapy ended on 2006-02-13 [cite:c2].", [written]) is None


def test_a_sentence_citing_a_note_and_a_table_takes_numbers_from_either():
    cell = {"kind": "table", "cite": "c3", "summary": "Albumin 4.0.", "cells": [{"row": 2}]}
    good = "Treatment completed on 2006-02-13 [cite:c1], with albumin 4.0 [cite:c3]."
    bad = "Treatment completed on 2006-02-13 [cite:c1], with albumin 4.4 [cite:c3]."

    assert _problem(good, [COMPLETED, cell]) is None
    assert "4.4" in (_problem(bad, [COMPLETED, cell]) or "")


def test_a_sentence_that_also_cites_an_image_read_is_not_judged():
    # What a model saw on a slice holds nothing to check a number against.
    image = {"kind": "dicom", "cite": "c4", "summary": "A lesion."}
    sentence = "Treatment completed [cite:c1], and the lesion was 3 cm [cite:c4]."

    assert _problem(sentence, [COMPLETED, image]) is None


def test_the_rule_is_not_applied_unless_asked_to():
    assert Answer(MADE_UP_DOSE, [], [], READS).problem is None
    refused = Answer(MADE_UP_DOSE, [], [], READS, quote_numbers=True).problem

    assert refused is not None and "70" in refused


# ---------------------------------------------------------------------------
# The router
# ---------------------------------------------------------------------------


def test_by_default_a_router_answer_is_delivered_and_the_warning_saved(asked):
    shown, conversation = asked.run([MADE_UP_DOSE], calls=READS)

    assert conversation.corrections() == []
    assert "70 Gy" in json.loads(shown)["response"]
    (run,) = asked.audited
    (warning,) = run["warnings"]
    assert warning["by"] == "router"
    assert "70" in warning["problem"]


def test_enforced_a_router_answer_is_sent_back(asked, monkeypatch):
    _mode(monkeypatch, "enforce")
    shown, conversation = asked.run([MADE_UP_DOSE, QUOTED_DATE], calls=READS)

    (correction,) = conversation.corrections()
    assert "70" in correction
    assert json.loads(shown)["response"] == "Treatment was completed on 2006-02-13 [cite:c1]."
    assert asked.audited[0]["warnings"] == []


def test_off_nothing_is_saved(asked, monkeypatch):
    _mode(monkeypatch, "off")
    asked.run([MADE_UP_DOSE], calls=READS)

    assert asked.audited[0]["warnings"] == []


# ---------------------------------------------------------------------------
# An agent
# ---------------------------------------------------------------------------


class Consulted:
    background_only = False

    def __init__(self, reply: str, calls: dict) -> None:
        self.text = reply
        self.calls = calls
        self.messages: list[dict] = []

    async def reply(self) -> str:
        return self.text

    def own_calls(self) -> dict:
        return self.calls


def _consult(monkeypatch) -> dict:
    monkeypatch.setattr(state, "pending", {"s1"})
    monkeypatch.setattr(state, "findings", {})
    monkeypatch.setattr(state, "calls", {"s1": dict(READS)})
    monkeypatch.setattr(state, "runs", {"s1": {"refusals": []}})
    monkeypatch.setattr(dispatch, "support_client", lambda: None)
    conversation = Consulted(MADE_UP_DOSE, {"c1": READS["c1"]})
    return asyncio.run(dispatch.run_consult("notes", conversation, "s1"))


def test_by_default_an_agents_finding_is_kept_and_the_warning_saved(monkeypatch):
    result = _consult(monkeypatch)

    assert result["status"] == "ok"
    (warning,) = state.runs["s1"]["warnings"]
    assert warning["by"] == "notes"


def test_enforced_an_agents_reply_is_sent_back(monkeypatch):
    _mode(monkeypatch, "enforce")
    result = _consult(monkeypatch)

    assert result["status"] == "error"
    assert "70" in result["message"]
