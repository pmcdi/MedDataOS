"""A question whose setup fails still ends, and a bad model API stops startup.

Setting up a question builds the model client, and that raises on an unknown
HARNESS_MODEL_API. Raised before the question's error handling, it left the chat
busy for good, and every later message was refused as still processing.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys

import pytest
from meddataos.server import dispatch
from meddataos.server.state import Session, state


@pytest.fixture
def server(monkeypatch):
    """The startup module, without leaving a developer's .env behind.

    Importing it loads .env into the environment, which would turn on the
    sandbox or the ledger for every test that runs after this one.
    """
    before = dict(os.environ)
    module = importlib.import_module("meddataos.server.server")
    # main sets these; registered now so they are put back afterwards.
    monkeypatch.setattr(state, "harness", state.harness)
    monkeypatch.setattr(state, "agent_url", state.agent_url)

    yield module

    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def open_question(monkeypatch):
    """One chat with a question waiting, as the chat route leaves it."""
    session = Session(history=[{"role": "user", "content": "How big is GTVp?"}])
    session.processing = True
    monkeypatch.setattr(state, "sessions", {"s1": session})
    monkeypatch.setattr(state, "pending", {"s1"})
    monkeypatch.setattr(state, "runs", {})
    monkeypatch.setattr(state, "calls", {})
    # No case on disk: nothing is saved or audited.
    monkeypatch.setattr(state, "root", None)
    return session


def test_a_question_whose_setup_fails_is_answered_and_frees_the_chat(
    open_question, monkeypatch
):
    # Where it really fails: building the conversation builds the model client.
    def unknown_api(*args, **kwargs):
        raise ValueError("Unknown HARNESS_MODEL_API='response'")

    monkeypatch.setattr(dispatch, "Conversation", unknown_api)

    asyncio.run(dispatch.Question("s1").answer())

    assert open_question.processing is False
    assert "s1" not in state.pending
    assert open_question.history[-1]["role"] == "assistant"
    assert "Unknown HARNESS_MODEL_API" in open_question.history[-1]["content"]


def test_an_unknown_model_api_stops_startup(server, monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_MODEL_API", "response")
    monkeypatch.setattr(sys, "argv", ["meddataos", str(tmp_path)])

    with pytest.raises(SystemExit) as stopped:
        server.main()

    assert "HARNESS_MODEL_API='response' is not known" in str(stopped.value)
    assert "chat or responses" in str(stopped.value)


class Opened(Exception):
    """Startup reached the case folder: every check before it passed."""


def test_an_external_agent_does_not_need_a_harness_model_api(
    server, monkeypatch, tmp_path
):
    # With --agent-url the harness model is never used, so its setting is not
    # checked. Startup goes on to open the folder.
    monkeypatch.setenv("HARNESS_MODEL_API", "response")
    monkeypatch.setattr(
        sys, "argv", ["meddataos", str(tmp_path), "--agent-url", "http://agent"]
    )

    def reached(folder):
        raise Opened(folder)

    monkeypatch.setattr(state, "open", reached)

    with pytest.raises(Opened):
        server.main()
