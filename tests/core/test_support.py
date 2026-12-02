"""Whether a citation's quotes support the sentence that cites them.

The deterministic checks say a quote is a real passage of its note. They cannot
say that the passage says what the sentence claims: "Treatment completed" is a
real passage, and it does not support "A recurrence was found". A model judges
that, in one batched call, and a sentence it finds unsupported is refused.

A fake client stands in for the model: it is the boundary the check calls out
through, and the tests read what it was asked.
"""

from __future__ import annotations

import json

from meddataos.core.model import ModelError
from meddataos.core.verifier import support

NOTE = (
    "Radiation Oncology Completion Note. Date: 2006-02-13. "
    "Treatment completed as planned, 70 Gy in 35 fractions to the larynx. "
    "Tolerated well with grade 2 mucositis."
)


def _read(text: str = NOTE) -> dict:
    return {
        "tool": "fetch",
        "file": "completion.txt",
        "web_path": "/case/completion.txt",
        "modality": "note",
        "span": {
            "start": 0,
            "end": len(text),
            "origin": 0,
            "text": text,
            "note_date": "2006-02-13",
        },
    }


def _citation(token: str, quote: str) -> dict:
    return {
        "kind": "note",
        "cite": token,
        "summary": "s",
        "evidence": [{"claim": "c", "quote": quote}],
    }


class Judge:
    """A model that rules on each item by the words of its sentence."""

    def __init__(self, unsupported: str = "", partial: str = "", reply=None):
        self.unsupported = unsupported
        self.partial = partial
        self.reply = reply
        self.asked: list[list[dict]] = []
        self.url = "fake"
        self.last_usage = None

    def complete(self, messages, tools, response_format=None) -> dict:
        self.asked.append(messages)

        if isinstance(self.reply, Exception):
            raise self.reply

        if self.reply is not None:
            return {"role": "assistant", "content": self.reply}

        prompt = messages[-1]["content"]
        results = []

        for block in prompt.split("\n[")[1:]:
            item_id = int(block.split("]", 1)[0])
            sentence = block.split("SENTENCE:", 1)[1].split("\n", 1)[0]
            verdict = "supported"

            if self.unsupported and self.unsupported in sentence:
                verdict = "unsupported"
            elif self.partial and self.partial in sentence:
                verdict = "partial"

            results.append({"id": item_id, "verdict": verdict, "reason": "r"})

        return {"role": "assistant", "content": json.dumps({"results": results})}

    @property
    def prompt(self) -> str:
        (messages,) = self.asked
        return messages[-1]["content"]


def test_a_real_quote_under_a_claim_it_does_not_make_is_unsupported():
    judge = Judge(unsupported="recurrence")
    result = support.check(
        "Treatment was completed [cite:c1]. A recurrence was found [cite:c2].",
        [
            _citation("c1", "Treatment completed"),
            _citation("c2", "Treatment completed"),
        ],
        {"c1": _read(), "c2": _read()},
        judge,
    )

    assert result.ran
    assert set(result.problems) == {"c2"}
    assert "A recurrence was found" in result.problems["c2"]
    assert result.verdicts == {"c1": "supported", "c2": "unsupported"}


def test_a_partly_supported_sentence_passes_and_says_so():
    judge = Judge(partial="well")
    result = support.check(
        "Treatment went well [cite:c1].",
        [_citation("c1", "Treatment completed")],
        {"c1": _read()},
        judge,
    )

    assert result.problems == {}
    assert result.verdicts == {"c1": "partial"}


def test_the_judge_sees_the_sentence_the_quote_and_the_words_around_it():
    judge = Judge()
    support.check(
        "Intro sentence without a citation. Treatment was completed [cite:c1].",
        [_citation("c1", "Treatment completed")],
        {"c1": _read()},
        judge,
    )

    prompt = judge.prompt
    assert "SENTENCE: Treatment was completed." in prompt
    assert "Intro sentence" not in prompt
    assert '"Treatment completed"' in prompt
    # Context from the same note, beyond the quote itself.
    assert "70 Gy in 35 fractions" in prompt
    assert "completion.txt" in prompt and "2006-02-13" in prompt


def test_one_call_judges_every_quoted_citation():
    judge = Judge()
    support.check(
        "Completed [cite:c1]. Mucositis grade 2 [cite:c2].",
        [_citation("c1", "Treatment completed"), _citation("c2", "grade 2 mucositis")],
        {"c1": _read(), "c2": _read()},
        judge,
    )

    assert len(judge.asked) == 1


def test_a_quote_that_is_not_in_its_note_is_not_sent_to_the_judge():
    # The contract refuses it already; judging it would only cost a call.
    judge = Judge()
    result = support.check(
        "A recurrence was found [cite:c1].",
        [_citation("c1", "biopsy confirmed recurrence")],
        {"c1": _read()},
        judge,
    )

    assert judge.asked == []
    assert result.problems == {}


def test_citations_without_quotes_need_no_judge():
    judge = Judge()
    result = support.check(
        "Hemoglobin was 98 g/L [cite:c1].",
        [{"kind": "table", "cite": "c1", "summary": "s", "cells": [{"row": 1}]}],
        {"c1": {"tool": "fetch", "modality": "structured"}},
        judge,
    )

    assert judge.asked == []
    assert result.problems == {} and result.verdicts == {}


def test_a_finding_spliced_in_by_the_server_is_not_judged_again():
    judge = Judge(unsupported="recurrence")
    finding = {**_citation("c1", "Treatment completed"), "finding": "notes.1"}
    result = support.check(
        "A recurrence was found [cite:c1].", [finding], {"c1": _read()}, judge
    )

    assert judge.asked == []
    assert result.problems == {}


def test_a_judge_that_fails_leaves_the_deterministic_checks_alone():
    judge = Judge(reply=ModelError("down"))
    result = support.check(
        "A recurrence was found [cite:c1].",
        [_citation("c1", "Treatment completed")],
        {"c1": _read()},
        judge,
    )

    assert not result.ran
    assert result.problems == {}


def test_a_reply_that_is_not_json_judges_nothing():
    judge = Judge(reply="I think they are fine.")
    result = support.check(
        "A recurrence was found [cite:c1].",
        [_citation("c1", "Treatment completed")],
        {"c1": _read()},
        judge,
    )

    assert not result.ran
    assert result.problems == {}


def test_a_verdict_the_judge_left_out_is_not_a_refusal():
    judge = Judge(reply=json.dumps({"results": []}))
    result = support.check(
        "A recurrence was found [cite:c1].",
        [_citation("c1", "Treatment completed")],
        {"c1": _read()},
        judge,
    )

    assert result.problems == {}
    assert result.verdicts == {}
