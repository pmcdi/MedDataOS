"""Opt-in ablation toggles: HARNESS_VERIFY and HARNESS_CHECK_NUMBERS."""

from __future__ import annotations

import json
from unittest.mock import patch

from meddataos.core.verifier.answer import Answer
from meddataos.server import dispatch
from meddataos.server.state import state


def test_check_numbers_toggle_controls_sentence_numbers_and_units():
    calls = {
        "c1": {
            "tool": "fetch",
            "arguments": {"resource_id": "t1", "view": "series", "item": "Bilirubin"},
            "web_path": "labs.csv",
            "file": "labs.csv",
            "modality": "structured",
            "table": {
                "view": "series",
                "value_column": "value",
                "points": [
                    {"row": 1, "value": 2.4, "unit": "mg/dL", "date": "2020-07-22"}
                ],
            },
        }
    }
    reply = json.dumps(
        {
            "response": "Bilirubin was 9.9 mg/dL on 2020-07-22 [cite:c1].",
            "citations": [
                {
                    "cite": "c1",
                    "kind": "table",
                    "summary": "Bilirubin",
                    "cells": [{"row": 1, "column": "value", "value": 2.4}],
                }
            ],
        }
    )
    opened = [{"web_path": "labs.csv"}]

    # Default (check_numbers=True) refuses the hallucinated 9.9.
    strict = Answer(reply, opened, [], calls)
    assert strict.problem is not None
    assert "9.9" in strict.problem

    # Ablation (check_numbers=False) skips sentence-number/unit checks only.
    relaxed = Answer(reply, opened, [], calls, check_numbers=False)
    assert relaxed.problem is None


def test_env_helpers_default_on_and_respect_off(monkeypatch):
    monkeypatch.delenv("HARNESS_VERIFY", raising=False)
    monkeypatch.delenv("HARNESS_CHECK_NUMBERS", raising=False)
    assert dispatch.verify_enabled() is True
    assert dispatch.check_numbers_enabled() is True

    monkeypatch.setenv("HARNESS_VERIFY", "off")
    monkeypatch.setenv("HARNESS_CHECK_NUMBERS", "off")
    assert dispatch.verify_enabled() is False
    assert dispatch.check_numbers_enabled() is False


def test_harness_verify_off_delivers_first_attempt_and_logs_warning(monkeypatch):
    import asyncio

    monkeypatch.setenv("HARNESS_VERIFY", "off")
    monkeypatch.setenv("HARNESS_SUPPORT_CHECK", "off")

    sid = state.new_session("SYN-TEST")
    state.sessions[sid].add("user", "What is AFP?")
    state.pending.add(sid)
    state.reads[sid] = [{"web_path": "labs.csv"}]
    state.calls[sid] = {
        "c1": {
            "tool": "fetch",
            "arguments": {},
            "web_path": "labs.csv",
            "file": "labs.csv",
            "by": "router",
        }
    }
    state.runs[sid] = {
        "run_id": "test-run-verify-off",
        "question": "What is AFP?",
        "started_at": "2026-12-08T00:00:00+00:00",
        "refusals": [],
    }

    delivered: list[tuple[str, dict]] = []

    class FakeConversation:
        def __init__(self):
            self.messages = []
            self.activity = ""
            self.calls = 0

        async def reply(self) -> str:
            self.calls += 1
            return "AFP is 42 without any citation JSON."

    q = dispatch.Question(sid)
    fake_conv = FakeConversation()

    async def fake_deliver(message: str, **kwargs):
        delivered.append((message, kwargs))

    with (
        patch.object(q, "_conversation", return_value=fake_conv),
        patch.object(q, "_deliver", side_effect=fake_deliver),
    ):
        asyncio.run(q.answer())

    # Delivered immediately on attempt 1 with outcome="unverified" and logged warning.
    assert fake_conv.calls == 1
    assert len(delivered) == 1
    assert delivered[0][1].get("outcome") == "unverified"
    warnings = state.runs[sid].get("warnings") or []
    assert any(w.get("check") == "verify_off" for w in warnings)

    # Clean up global state
    state.pending.discard(sid)
    state.reads.pop(sid, None)
    state.calls.pop(sid, None)
    state.runs.pop(sid, None)
    state.sessions.pop(sid, None)
