"""The router may not change a number an agent found.

An agent's finding was checked when the agent answered. The router writes the
answer from it, and a sentence citing a finding has to give its numbers and
dates as the finding holds them: in what its citation holds (the cells, the
quotes, the computed result) or in the agent's own sentence.
"""

from __future__ import annotations

import json

import pytest
from meddataos.server.findings import Finding
from meddataos.server.state import state

from tests.server.test_router_answer import READS, Question

AFP_SERIES = {
    "view": "series",
    "item": "AFP",
    "key": "lab.afp",
    "unit": "ng/mL",
    "points": [
        {"row": 5, "date": "2011-08-16", "value": 2.9, "unit": "ng/mL"},
        {"row": 6, "date": "2012-10-09", "value": 9.6, "unit": "ng/mL"},
    ],
    "stats": {"n": 2, "change": 6.7},
}


def _tabular() -> Finding:
    citation = {
        "id": "tabular.1",
        "finding": "tabular.1",
        "kind": "table",
        "file": "labs.csv",
        "web_path": "/case/labs.csv",
        "agent": "tabular",
        "summary": "AFP rose.",
        "table": AFP_SERIES,
        "cells": [{"row": 5, "value": 2.9}, {"row": 6, "value": 9.6}],
        "basis": {"type": "cell", "checked": "server", "by": "tabular"},
    }
    return Finding(
        "tabular.1",
        "tabular",
        "AFP rose from 2.9 on 2011-08-16 to 9.6 ng/mL on 2012-10-09 [cite:tabular.1].",
        citation,
    )


def _dicom() -> Finding:
    # A model's reading of a slice: nothing but the agent's sentence holds 3 cm.
    citation = {
        "id": "dicom.1",
        "finding": "dicom.1",
        "kind": "dicom",
        "file": "CT",
        "web_path": "/case/CT",
        "agent": "dicom",
        "summary": "A liver lesion.",
        "dicom": {"metadata": {"SliceThickness": "2.5"}},
        "basis": {"type": "model_read", "checked": "none", "by": "dicom"},
    }
    return Finding(
        "dicom.1", "dicom", "A lesion of about 3 cm is seen in segment 4a [cite:dicom.1].", citation
    )


@pytest.fixture
def held(monkeypatch) -> Question:
    asked = Question(monkeypatch)
    state.findings["s1"] = {"tabular.1": _tabular(), "dicom.1": _dicom()}
    return asked


def _answer(response: str, citations: list | None = None) -> str:
    return json.dumps({"response": response, "citations": citations or []})


def test_a_number_the_router_changed_is_sent_back(held):
    changed = _answer("AFP rose from 2.9 to 9.8 ng/mL [cite:tabular.1].")
    kept = _answer("AFP rose from 2.9 to 9.6 ng/mL [cite:tabular.1].")

    shown, conversation = held.run([changed, kept], calls={})

    assert json.loads(shown)["response"] == "AFP rose from 2.9 to 9.6 ng/mL [cite:tabular.1]."
    (correction,) = conversation.corrections()
    assert "9.8" in correction
    assert "tabular.1" in correction


def test_a_date_the_router_changed_is_sent_back(held):
    changed = _answer("AFP was 9.6 ng/mL on 2012-11-09 [cite:tabular.1].")

    shown, conversation = held.run([changed], calls={})

    assert "2012-11-09" not in shown
    assert "2012-11-09" in conversation.corrections()[0]


def test_numbers_given_as_the_finding_holds_them_pass(held):
    shown, conversation = held.run(
        [_answer("AFP rose by 6.7, from 2.9 to 9.6 ng/mL [cite:tabular.1].")], calls={}
    )

    assert conversation.corrections() == []
    assert "6.7" in json.loads(shown)["response"]


def test_rounding_a_finding_value_is_allowed(held):
    shown, conversation = held.run(
        [_answer("AFP rose to about 10 ng/mL [cite:tabular.1].")], calls={}
    )

    assert conversation.corrections() == []


def test_a_number_only_the_agents_sentence_gives_may_be_repeated(held):
    shown, conversation = held.run(
        [_answer("There is a lesion of about 3 cm [cite:dicom.1].")], calls={}
    )

    assert conversation.corrections() == []


def test_a_number_neither_the_finding_nor_its_agent_gave_is_sent_back(held):
    _shown, conversation = held.run(
        [_answer("There is a lesion of about 5 cm [cite:dicom.1].")], calls={}
    )

    assert "5" in conversation.corrections()[0]


def test_a_sentence_citing_a_finding_and_a_table_read_takes_numbers_from_either(held):
    table_read = {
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
            "points": [{"row": 2, "date": "2011-03-10", "value": 4.0}],
        },
    }
    cell = {"kind": "table", "cite": "c3", "summary": "Albumin 4.0.", "cells": [{"row": 2}]}
    good = _answer("AFP was 9.6 [cite:tabular.1] and albumin 4.0 [cite:c3].", [cell])
    bad = _answer("AFP was 9.6 [cite:tabular.1] and albumin 4.4 [cite:c3].", [cell])

    _shown, conversation = held.run([bad, good], calls={"c3": table_read})

    (correction,) = conversation.corrections()
    assert "4.4" in correction


def test_a_sentence_that_also_cites_an_own_note_read_is_not_judged_here(held):
    # A note read records no values to check against; that is its quote's work.
    quote = {
        "kind": "note",
        "cite": "c1",
        "summary": "Completed.",
        "evidence": [{"claim": "completed", "quote": "Treatment completed"}],
    }
    answer = _answer("Treatment completed [cite:c1], and AFP was 9.9 [cite:tabular.1].", [quote])

    _shown, conversation = held.run([answer], calls=READS)

    assert conversation.corrections() == []
