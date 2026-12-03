"""What a subagent's reply has to rest on, with a scripted conversation.

The server tests run the whole loop. Here each kind of reply meets each kind of run:
one that read the case, one that only searched it, one that only read a reference
page, and one that called nothing.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from meddataos.server import dispatch
from meddataos.server.findings import NOTHING_CITED
from test_server import _specialist_case

NOTE_READ = {
    "c1": {
        "tool": "fetch",
        "arguments": {"resource_id": "note:1", "view": "text"},
        "file": "completion.txt",
        "web_path": "/case/completion.txt",
        "modality": "note",
        "patient_id": "P1",
        "by": "notes",
        "span": {"start": 0, "end": 31, "origin": 0, "text": "Treatment completed"},
    }
}
CITED = json.dumps(
    {
        "response": "Treatment finished [cite:c1].",
        "citations": [
            {
                "kind": "note",
                "cite": "c1",
                "summary": "Completion note.",
                "evidence": [{"claim": "finished", "quote": "Treatment completed"}],
            }
        ],
    }
)
GAP = json.dumps(
    {
        "response": "The tumour is stage IV.",
        "citations": [],
        "abstentions": ["HPV status."],
    }
)
PROSE = "The tumour is stage IV."


class Scripted:
    """A conversation that gives the same reply however often it is sent back."""

    def __init__(self, reply: str, calls: dict, background_only: bool) -> None:
        self.text = reply
        self.calls = calls
        self.background_only = background_only
        self.messages: list[dict] = []

    async def reply(self) -> str:
        return self.text

    def own_calls(self) -> dict:
        return self.calls


def consult(reply: str, calls: dict | None = None, background_only: bool = False):
    conversation = Scripted(reply, calls or {}, background_only)

    with _specialist_case() as state:
        state.calls["s1"] = dict(conversation.calls)
        result = asyncio.run(dispatch.run_consult("notes", conversation, "s1"))

    return result, conversation


def test_a_cited_read_becomes_a_finding():
    result, _conversation = consult(CITED, NOTE_READ)

    assert result["status"] == "ok"
    assert [item["id"] for item in result["findings"]] == ["notes.1"]


@pytest.mark.parametrize(
    ("calls", "why"),
    [
        (NOTE_READ, "files were opened, so it must be the citation JSON"),
        # It searched, or called nothing: either way nothing backs the claim.
        ({}, "Nothing was read"),
    ],
)
def test_prose_that_rests_on_nothing_it_cites_is_refused(calls, why):
    result, conversation = consult(PROSE, calls)

    assert result["status"] == "error"
    assert why in conversation.messages[1]["content"]
    assert PROSE not in json.dumps(result)


@pytest.mark.parametrize("calls", [NOTE_READ, {}])
def test_a_gap_passes_without_its_prose(calls):
    result, _conversation = consult(GAP, calls)

    assert result["status"] == "ok"
    assert result["abstentions"] == ["HPV status."]
    assert result["result"] == NOTHING_CITED


def test_background_from_a_reference_page_is_plain_text():
    text = "Per Radiology Assistant, LR-5 means definite HCC."
    result, _conversation = consult(text, background_only=True)

    assert result["status"] == "ok"
    assert result["result"] == text
    # The router is told it is not about the patient.
    assert result["background"] is True


@pytest.mark.parametrize(
    ("calls", "background"),
    [
        (["reference_search", "reference_read"], True),
        # Listing the series says nothing about the patient.
        (["dicom_tree", "reference_read"], True),
        (["notes_search", "reference_read"], False),
        (["ledger_query", "reference_read"], False),
        (["reference_read", "fetch"], False),
        (["reference_read", "exec"], False),
        # It looked nothing up, so it is no reference answer.
        (["dicom_tree"], False),
        ([], False),
    ],
)
def test_a_run_is_background_only_when_it_saw_nothing_of_the_patient(calls, background):
    conversation = dispatch.Conversation(
        [], "s1", client=object(), tools=[], by="dicom", harness_tool_names=()
    )

    for name in calls:
        conversation._note_source(name, {"status": "ok"})

    assert conversation.background_only is background


def test_a_call_that_failed_showed_nothing():
    conversation = dispatch.Conversation(
        [], "s1", client=object(), tools=[], by="dicom", harness_tool_names=()
    )
    conversation._note_source("reference_read", {"status": "error"})
    conversation._note_source("fetch", {"status": "error", "cite": "c1"})

    assert not conversation.background_only
    assert conversation.tokens == []


def test_a_read_of_another_run_cannot_be_cited():
    # Two runs of one agent share its name; c1 belongs to the other one.
    result, conversation = consult(CITED, {})

    assert result["status"] == "error"
    assert (
        "'c1' is not a tool result from this question"
        in (conversation.messages[1]["content"])
    )


# ---------------------------------------------------------------------------
# A quote that does not support its sentence is not kept as a finding.
# ---------------------------------------------------------------------------

TWO_NOTE_READS = {
    "c1": {
        **NOTE_READ["c1"],
        "span": {
            **NOTE_READ["c1"]["span"],
            "text": "Treatment completed. Mucositis grade 2.",
        },
    },
}
SUPPORTED_AND_NOT = json.dumps(
    {
        "response": "Treatment finished [cite:c1]. A recurrence was found [cite:c2].",
        "citations": [
            {
                "kind": "note",
                "cite": "c1",
                "summary": "Completion note.",
                "evidence": [{"claim": "finished", "quote": "Treatment completed"}],
            },
            {
                "kind": "note",
                "cite": "c2",
                "summary": "Completion note.",
                "evidence": [{"claim": "recurrence", "quote": "Mucositis grade 2"}],
            },
        ],
    }
)


class Judge:
    """A model that finds any sentence about a recurrence unsupported."""

    url = "fake"
    last_usage = None

    def complete(self, messages, tools, response_format=None) -> dict:
        prompt = messages[-1]["content"]
        results = []

        for block in prompt.split("\n[")[1:]:
            item_id = int(block.split("]", 1)[0])
            sentence = block.split("SENTENCE:", 1)[1].split("\n", 1)[0]
            verdict = "unsupported" if "recurrence" in sentence else "supported"
            results.append({"id": item_id, "verdict": verdict, "reason": "r"})

        return {"role": "assistant", "content": json.dumps({"results": results})}


def test_a_finding_whose_quote_does_not_support_it_is_dropped(monkeypatch):
    monkeypatch.setattr(dispatch, "support_client", lambda: Judge())
    second = {**TWO_NOTE_READS["c1"], "arguments": {"resource_id": "note:2"}}
    result, _conversation = consult(
        SUPPORTED_AND_NOT, {"c1": TWO_NOTE_READS["c1"], "c2": second}
    )

    assert result["status"] == "ok"
    (kept,) = result["findings"]
    assert "finished" in kept["text"]
    assert "recurrence" not in json.dumps(result["findings"])


def test_a_kept_finding_carries_its_support_verdict(monkeypatch):
    monkeypatch.setattr(dispatch, "support_client", lambda: Judge())

    with _specialist_case() as state:
        conversation = Scripted(CITED, NOTE_READ, False)
        state.calls["s1"] = dict(NOTE_READ)
        asyncio.run(dispatch.run_consult("notes", conversation, "s1"))
        (finding,) = state.findings["s1"].values()

    assert finding.citation["support"]["verdict"] == "supported"


def test_a_reply_whose_every_quote_is_unsupported_is_sent_back(monkeypatch):
    monkeypatch.setattr(dispatch, "support_client", lambda: Judge())
    misread = CITED.replace("Treatment finished", "A recurrence was found")
    result, conversation = consult(misread, NOTE_READ)

    assert result["status"] == "error"
    assert "do not support" in conversation.messages[1]["content"]


# ---------------------------------------------------------------------------
# exec reads only the files an agent may read, like describe and fetch.
# ---------------------------------------------------------------------------


class Tools:
    """Harness tools that record what exec was given."""

    def __init__(self) -> None:
        self.case_paths: object = "not called"

    def run(self, name, arguments, workspace=None, case_root=None, case_paths=None):
        self.case_paths = case_paths
        return {"status": "ok", "name": name, "result": {"exit_code": 0}}

    def tool_digest(self, name: str) -> str:
        return ""


def _exec(by: str, scope, monkeypatch) -> object:
    tools = Tools()
    monkeypatch.setattr(dispatch, "harness_tools", lambda: tools)
    conversation = dispatch.Conversation(
        [],
        "s1",
        client=object(),
        tools=[{"type": "function", "function": {"name": "exec"}}],
        by=by,
        harness_tool_names={"exec"},
        scope=scope,
    )
    call = {"function": {"name": "exec", "arguments": json.dumps({"command": "ls"})}}

    with _specialist_case():
        asyncio.run(conversation._run_call(call))

    return tools.case_paths


def test_an_agent_that_reads_images_runs_code_on_the_images_only(monkeypatch):
    assert _exec("dicom", frozenset({"dicom"}), monkeypatch) == ["Neck CT"]


def test_an_agent_that_reads_notes_runs_code_on_the_notes_only(monkeypatch):
    assert _exec("notes", frozenset({"note"}), monkeypatch) == ["completion.txt"]


def test_the_router_runs_code_on_the_whole_case(monkeypatch):
    assert _exec("router", None, monkeypatch) is None
