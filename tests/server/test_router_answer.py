"""What the router's final answer is held to before the page shows it.

A scripted conversation stands in for the router model. Each test reads what the
page was sent (the last assistant turn) and what the router was told when a
reply was refused.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from meddataos.core.datactrl import tools
from meddataos.harness.notes.schema import Fact
from meddataos.core.verifier.contract import Contract
from meddataos.server import dispatch
from meddataos.server.findings import Finding
from meddataos.server.state import Session, state

COMPLETION = "Treatment completed on 2006-02-13. Tolerated well."
FOLLOW_UP = "Patient seen in clinic. No new complaints."


def _note_read(token: str, text: str, name: str, by: str = "router") -> dict:
    return {
        "tool": "fetch",
        "arguments": {"resource_id": f"note:{token}", "view": "text"},
        "file": name,
        "web_path": f"/case/{name}",
        "modality": "note",
        "patient_id": "P1",
        "by": by,
        "span": {"start": 0, "end": len(text), "origin": 0, "text": text},
    }


def _note_citation(token: str, claim: str, quote: str) -> dict:
    return {
        "kind": "note",
        "cite": token,
        "summary": claim,
        "evidence": [{"claim": claim, "quote": quote}],
    }


class Scripted:
    """The router's replies, in order. The last one repeats."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.messages: list[dict] = []
        self.activity = "Thinking"

    async def reply(self) -> str:
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    def corrections(self) -> list[str]:
        return [item["content"] for item in self.messages if item["role"] == "user"]


READS = {
    "c1": _note_read("c1", COMPLETION, "completion.txt"),
    "c2": _note_read("c2", FOLLOW_UP, "follow-up.txt"),
}


class Question:
    """One open question whose router replies the test scripts."""

    def __init__(self, monkeypatch) -> None:
        self.monkeypatch = monkeypatch
        self.session = Session(
            history=[{"role": "user", "content": "How did treatment go?"}]
        )
        self.session.processing = True
        # What the page was pushed.
        self.pushed: list[dict] = []

        async def push(message: dict) -> None:
            self.pushed.append(message)

        monkeypatch.setattr(state, "sessions", {"s1": self.session})
        monkeypatch.setattr(state, "pending", {"s1"})
        monkeypatch.setattr(state, "runs", {})
        monkeypatch.setattr(state, "reads", {})
        monkeypatch.setattr(state, "findings", {})
        monkeypatch.setattr(state, "consults", {})
        monkeypatch.setattr(state, "calls", {})
        monkeypatch.setattr(state, "root", None)
        monkeypatch.setattr(state.hub, "broadcast", push)
        # No model judges quote support unless a test gives one.
        monkeypatch.setattr(dispatch, "support_client", lambda: None)
        # No ledger documents a death unless a test gives one.
        monkeypatch.setattr(dispatch, "documented_deaths", lambda: [])

    def judge(self, client) -> None:
        """Have this model judge whether quotes support their sentences."""
        self.monkeypatch.setattr(dispatch, "support_client", lambda: client)

    def run(
        self,
        replies: list[str],
        calls: dict | None = None,
        question: str | None = None,
    ) -> tuple[str, Scripted]:
        """Ask, with these reads made, and give back what the page shows."""
        if question is not None:
            self.session.history[0]["content"] = question

        state.calls["s1"] = dict(READS if calls is None else calls)
        conversation = Scripted(replies)
        self.monkeypatch.setattr(
            dispatch.Question, "_conversation", lambda _self: conversation
        )
        asyncio.run(dispatch.Question("s1").answer())
        assert self.session.history[-1]["role"] == "assistant"
        return self.session.history[-1]["content"], conversation

    @property
    def answers(self) -> list[dict]:
        """The answers the page was pushed, without status updates."""
        return [item for item in self.pushed if item.get("type") == "assistant"]

    @property
    def turn(self) -> dict:
        """The answer as the chat history keeps it."""
        return self.session.history[-1]


@pytest.fixture
def asked(monkeypatch) -> Question:
    return Question(monkeypatch)


@pytest.fixture
def question(asked):
    """Run a question with both notes read; see ``Question.run``."""
    return asked.run


GOOD = json.dumps(
    {
        "response": "Treatment was completed [cite:c1].",
        "citations": [_note_citation("c1", "completed", "Treatment completed")],
    }
)
# c1 is a real passage. c2's quote is in neither note.
ONE_MADE_UP = json.dumps(
    {
        "response": "Treatment was completed [cite:c1]. "
        "A recurrence was found [cite:c2].",
        "citations": [
            _note_citation("c1", "completed", "Treatment completed"),
            _note_citation("c2", "recurrence", "biopsy confirmed local recurrence"),
        ],
    }
)


def test_a_router_answer_with_one_made_up_quote_is_sent_back(question):
    shown, conversation = question([ONE_MADE_UP, GOOD])

    assert "recurrence" not in shown
    assert json.loads(shown)["response"] == "Treatment was completed [cite:c1]."
    (correction,) = conversation.corrections()
    assert "c2" in correction
    assert "not in the text that fetch returned" in correction


def test_a_router_answer_that_keeps_a_made_up_quote_is_never_shown(question):
    shown, _conversation = question([ONE_MADE_UP])

    assert "recurrence" not in shown
    assert shown.startswith("The agent could not produce an answer")


def test_a_quote_that_is_not_in_its_read_is_not_marked_as_checked():
    read = _note_read("c2", FOLLOW_UP, "follow-up.txt")
    citation = _note_citation("c2", "recurrence", "biopsy confirmed local recurrence")
    Contract.apply(citation, read)

    assert Contract.basis(citation, read, "router")["checked"] == "none"


def test_a_quote_found_in_its_read_is_marked_as_server_checked():
    read = _note_read("c1", COMPLETION, "completion.txt")
    citation = _note_citation("c1", "completed", "Treatment completed")
    Contract.apply(citation, read)

    assert Contract.basis(citation, read, "router") == {
        "type": "quote",
        "checked": "server",
        "by": "router",
    }


# ---------------------------------------------------------------------------
# An answer that read nothing about the patient says so.
# ---------------------------------------------------------------------------

PLAIN = "The patient has stage IV disease."


def test_a_plain_answer_that_read_nothing_is_marked_uncited(asked):
    shown, _conversation = asked.run([PLAIN], calls={})

    assert shown == PLAIN
    assert asked.turn["uncited"] is True
    (pushed,) = asked.answers
    assert pushed["uncited"] is True


def test_a_cited_answer_is_not_marked_uncited(asked):
    asked.run([GOOD])

    assert "uncited" not in asked.turn
    (pushed,) = asked.answers
    assert "uncited" not in pushed


def test_a_failed_answer_is_not_marked_uncited(asked):
    shown, _conversation = asked.run([ONE_MADE_UP])

    assert shown.startswith("The agent could not produce an answer")
    assert "uncited" not in asked.turn


# ---------------------------------------------------------------------------
# When the router cannot write a checked answer, the checked findings are shown.
# ---------------------------------------------------------------------------


def _finding(finding_id: str, text: str, file: str) -> Finding:
    return Finding(
        id=finding_id,
        specialist=finding_id.split(".")[0],
        text=text,
        citation={
            "id": finding_id,
            "finding": finding_id,
            "kind": "note",
            "file": file,
            "web_path": f"/case/{file}",
            "summary": text,
            "basis": {"type": "quote", "checked": "server", "by": "notes"},
        },
    )


def test_a_refused_answer_falls_back_to_the_checked_findings(asked):
    state.findings["s1"] = {
        "notes.1": _finding(
            "notes.1",
            "Treatment was completed on 2006-02-13 [cite:notes.1].",
            "completion.txt",
        ),
        "tabular.1": _finding(
            "tabular.1",
            "Hemoglobin was 98 g/L on 2006-02-10 [cite:tabular.1].",
            "labs.csv",
        ),
    }
    shown, conversation = asked.run([ONE_MADE_UP])

    answer = json.loads(shown)
    assert "Treatment was completed on 2006-02-13 [cite:notes.1]." in answer["response"]
    assert "Hemoglobin was 98 g/L on 2006-02-10 [cite:tabular.1]." in answer["response"]
    assert [item["id"] for item in answer["citations"]] == ["notes.1", "tabular.1"]
    # It says the router's own answer was refused, and shows nothing of it.
    assert "could not" in answer["response"]
    assert "recurrence" not in shown
    assert len(conversation.corrections()) == dispatch.Question.MAX_REVISIONS + 1


def test_a_fallback_drops_markers_that_name_no_checked_finding(asked):
    # The subagent's sentence also cited a read whose citation was dropped.
    state.findings["s1"] = {
        "notes.1": _finding(
            "notes.1",
            "Treatment was completed [cite:notes.1] and a scan followed [cite:c7].",
            "completion.txt",
        ),
    }
    shown, _conversation = asked.run([ONE_MADE_UP])

    answer = json.loads(shown)
    assert "[cite:c7]" not in answer["response"]
    assert "[cite:notes.1]" in answer["response"]


def test_a_fallback_shows_a_sentence_shared_by_two_findings_once(asked):
    shared = "Dose was 60 Gy [cite:notes.1] in 30 fractions [cite:notes.2]."
    state.findings["s1"] = {
        "notes.1": _finding("notes.1", shared, "plan.txt"),
        "notes.2": _finding("notes.2", shared, "plan.txt"),
    }
    shown, _conversation = asked.run([ONE_MADE_UP])

    assert json.loads(shown)["response"].count("60 Gy") == 1


def test_the_audit_records_a_fallback_as_its_own_outcome(asked, monkeypatch, tmp_path):
    # A fallback is not the router's answer: counting it as a success would hide
    # how often the router fails.
    audited: list[dict] = []
    monkeypatch.setattr(state, "root", tmp_path)
    monkeypatch.setattr(state, "save", lambda: None)
    monkeypatch.setattr(
        dispatch.store, "append_audit_run", lambda root, run: audited.append(run)
    )
    # What Question.start opens for the question.
    state.runs["s1"] = {
        "run_id": "r1",
        "question": "How did treatment go?",
        "refusals": [],
    }
    state.findings["s1"] = {
        "notes.1": _finding(
            "notes.1", "Treatment was completed [cite:notes.1].", "completion.txt"
        ),
    }
    asked.run([ONE_MADE_UP])

    (run,) = audited
    assert run["outcome"] == "fallback"


# ---------------------------------------------------------------------------
# A real quote under a claim it does not make is refused.
# ---------------------------------------------------------------------------


class Judge:
    """A model that finds a sentence unsupported when it holds these words."""

    def __init__(self, unsupported: str) -> None:
        self.unsupported = unsupported
        self.url = "fake"
        self.last_usage = None
        self.calls = 0

    def complete(self, messages, tools, response_format=None) -> dict:
        self.calls += 1
        prompt = messages[-1]["content"]
        results = []

        for block in prompt.split("\n[")[1:]:
            item_id = int(block.split("]", 1)[0])
            sentence = block.split("SENTENCE:", 1)[1].split("\n", 1)[0]
            verdict = "unsupported" if self.unsupported in sentence else "supported"
            results.append({"id": item_id, "verdict": verdict, "reason": "not said"})

        return {"role": "assistant", "content": json.dumps({"results": results})}


# "Treatment completed" is in the note, but it says nothing of a recurrence.
MISREAD = json.dumps(
    {
        "response": "A recurrence was found [cite:c1].",
        "citations": [_note_citation("c1", "recurrence", "Treatment completed")],
    }
)


def test_a_router_quote_that_does_not_support_its_sentence_is_sent_back(asked):
    asked.judge(Judge(unsupported="recurrence"))
    shown, conversation = asked.run([MISREAD, GOOD])

    assert "recurrence" not in shown
    (correction,) = conversation.corrections()
    assert "c1" in correction and "do not support" in correction


def test_a_router_quote_that_supports_its_sentence_carries_the_verdict(asked):
    asked.judge(Judge(unsupported="recurrence"))
    shown, conversation = asked.run([GOOD])

    (citation,) = json.loads(shown)["citations"]
    assert citation["support"]["verdict"] == "supported"
    assert conversation.corrections() == []


# ---------------------------------------------------------------------------
# A documented death is always in the answer, so none implies the patient lives.
# ---------------------------------------------------------------------------

FINAL_STATUS = (
    "Patient ID: P1\nDate: 2007-06-28\nNote Type: Follow-up\n\n"
    "The patient died on 2007-06-20 of recurrent disease.\n"
)
DIED = "The patient died on 2007-06-20"


@pytest.fixture
def died(asked, monkeypatch, tmp_path) -> Question:
    """A case whose ledger documents the patient's death in a final status note."""
    root = tmp_path / "P1"
    root.mkdir()
    (root / "2007-06-28-final-status.txt").write_text(FINAL_STATUS)
    monkeypatch.setattr(state, "root", root)
    monkeypatch.setattr(state, "report", tools.discover(str(root)))
    monkeypatch.setattr(state, "save", lambda: None)
    (note,) = state.report["notes"]
    start = FINAL_STATUS.index(DIED)
    death = Fact(
        fact_id="F1",
        category="outcome",
        attribute="outcome.vital_status",
        value="deceased",
        unit=None,
        normalized_value=None,
        event_date="2007-06-20",
        date_kind="explicit",
        relative_time=None,
        assertion="present",
        source_type="physician",
        note_id=note["id"],
        note_label="final status",
        note_date="2007-06-28",
        section=None,
        char_start=start,
        char_end=start + len(DIED),
        quote=DIED,
    )
    monkeypatch.setattr(dispatch, "documented_deaths", lambda: [death])
    return asked


STATUS = "What is the patient's current status?"


@pytest.mark.parametrize(
    "question",
    [
        STATUS,
        "Is the patient alive?",
        "What was the outcome?",
        "When was the last follow-up?",
        "Summarize this case.",
        "Give me an overview of the treatment course.",
        "What medications is the patient currently on?",
    ],
)
def test_a_question_about_status_gets_a_documented_death(died, question):
    shown, _conversation = died.run([GOOD], question=question)

    assert json.loads(shown)["response"].endswith(
        "The notes document that the patient has died [cite:c3]."
    )


@pytest.mark.parametrize(
    "question",
    [
        "What was the hemoglobin on 2006-02-10?",
        "How did treatment go?",
        "What dose was prescribed?",
        "Which CT series has the GTVp contour?",
        "What is the smoking history?",
    ],
)
def test_a_question_about_something_else_gets_no_death_added(died, question):
    shown, _conversation = died.run([GOOD], question=question)

    assert json.loads(shown)["citations"][-1]["id"] == "c1"
    assert "died" not in shown


def test_the_added_death_cites_the_passage_the_server_read(died):
    shown, _conversation = died.run([GOOD], question=STATUS)

    answer = json.loads(shown)
    assert answer["response"].startswith("Treatment was completed [cite:c1].")
    assert answer["response"].endswith(
        "The notes document that the patient has died [cite:c3]."
    )
    added = next(item for item in answer["citations"] if item["id"] == "c3")
    assert added["evidence"][0]["quote"] == DIED
    assert added["web_path"].endswith("2007-06-28-final-status.txt")
    assert added["basis"] == {"type": "quote", "checked": "server", "by": "server"}


def test_an_answer_that_gives_the_death_is_left_as_it_is(died):
    says_so = json.dumps(
        {
            "response": "Treatment was completed before the patient died [cite:c1].",
            "citations": [_note_citation("c1", "completed", "Treatment completed")],
        }
    )
    shown, _conversation = died.run([says_so], question=STATUS)

    assert [item["id"] for item in json.loads(shown)["citations"]] == ["c1"]


def test_a_plain_answer_gets_no_death_added(died):
    shown, _conversation = died.run(
        ["Hello. Ask me about this patient."], calls={}, question=STATUS
    )

    assert shown == "Hello. Ask me about this patient."


def test_a_fallback_answer_gets_the_death_too(died):
    state.findings["s1"] = {
        "notes.1": _finding(
            "notes.1", "Treatment was completed [cite:notes.1].", "completion.txt"
        ),
    }
    shown, _conversation = died.run([ONE_MADE_UP], question=STATUS)

    assert (
        "The notes document that the patient has died" in json.loads(shown)["response"]
    )


def test_an_interval_from_notes_computed_by_exec_can_be_cited():
    # What the clinical-timeline skill tells the notes agent to send: the days
    # between two note dates, printed by a script, citing that run and both reads.
    from meddataos.core.verifier import Answer

    calls = {
        "c1": _note_read("c1", "Radiotherapy started 2006-01-17.", "start.txt"),
        "c2": _note_read("c2", "Radiotherapy completed 2006-02-13.", "end.txt"),
        "c3": {
            "tool": "exec",
            "arguments": {"command": "python scripts/days.py"},
            "file": "exec",
            "web_path": "",
            "modality": "derived",
            "by": "notes",
            "output": {"exit_code": 0, "stdout": "days: 27\n", "stderr": ""},
        },
    }
    reply = {
        "response": "Radiotherapy lasted 27 days [cite:c3].",
        "citations": [
            {
                "kind": "derived",
                "cite": "c3",
                "summary": "Days from the start to the end of radiotherapy.",
                "method": "Days between the start and completion note dates.",
                "result": {"value": 27, "unit": "days"},
                "inputs": [
                    {"cite": "c3", "label": "computation"},
                    {"cite": "c1", "label": "start date"},
                    {"cite": "c2", "label": "end date"},
                ],
            }
        ],
    }

    assert Answer(json.dumps(reply), [], [], calls).problem is None


def test_a_reply_with_broken_json_is_told_so_in_plain_words():
    from meddataos.core.verifier import Answer

    problem = Answer('{"response": "x [cite:c1]", ', [], [], READS).problem

    assert problem is not None and "the JSON is invalid" in problem
