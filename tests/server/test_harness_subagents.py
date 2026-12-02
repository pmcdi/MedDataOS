"""--harness with subagents: what one is told, what it may open, what it may return.

One fake Responses endpoint plays the router and every subagent. The question names
a scenario, which the router passes on as the task. Nothing calls a real model.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest
from meddataos.server.findings import NOTHING_CITED
from test_harness_mode import as_chat, output_message
from test_server import (
    _cite_handle,
    case_folder,  # noqa: F401 - the fixture, shared with test_server
    cited_handle,
    running_server,
    send_chat,
    wait_for_answer,
)

INVENTED = "The patient has metastatic melanoma."


def function_call(name: str, arguments: dict) -> dict:
    return {
        "output": [
            {
                "type": "function_call",
                "call_id": f"call-{name}",
                "name": name,
                "arguments": json.dumps(arguments),
            }
        ]
    }


def listed_files(instructions: str) -> list[dict]:
    line = instructions.split("Case resources: ", 1)[1].split("\n", 1)[0]
    return json.loads(line)


def file_id(files: list[dict], modality: str) -> str:
    return next(item["id"] for item in files if item["modality"] == modality)


class FakeModels(BaseHTTPRequestHandler):
    """The router, and subagents that behave as the scenario says."""

    router: ClassVar[dict[str, list[dict]]] = {}
    subagent: ClassVar[dict[str, list[dict]]] = {}
    # What the router was told by each scenario's subagent.
    told: ClassVar[dict[str, dict]] = {}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        data = json.dumps(self.respond(body)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def respond(self, body: dict) -> dict:
        instructions = body.get("instructions", "")

        if instructions.startswith("You fill in the patient card"):
            return output_message("{}")

        scenario = body["input"][0]["content"]
        results = [
            json.loads(item["output"])
            for item in body["input"]
            if item.get("type") == "function_call_output"
        ]

        if instructions.startswith("You are a subagent"):
            FakeModels.subagent.setdefault(scenario, []).append(body)
            return getattr(self, f"play_{scenario}")(body, results)

        FakeModels.router.setdefault(scenario, []).append(body)
        return self.play_router(scenario, results)

    def play_router(self, scenario: str, results: list[dict]) -> dict:
        if not results:
            agent = "tabular" if scenario in ("scope", "ungranted") else "notes"
            return function_call("spawn_subagent", {"agent": agent, "task": scenario})

        if scenario == "disputed":
            return self.play_dispute(results)

        FakeModels.told[scenario] = results[-1]
        found = results[-1].get("findings") or []

        if not found:
            return output_message("Not documented.")

        return output_message(
            json.dumps(
                {
                    "response": f"It is on record [cite:{found[0]['id']}].",
                    "citations": [],
                }
            )
        )

    def play_dispute(self, results: list[dict]) -> dict:
        """Set an agent's finding against a table the router reads itself."""
        if len(results) == 1:
            router = FakeModels.router["disputed"][0]["instructions"]
            table = file_id(listed_files(router), "structured")
            return function_call("fetch", {"resource_id": table, "view": "rows"})

        finding, token = results[0]["findings"][0]["id"], results[1]["cite"]
        # First a value the table does not hold; the server sends it back.
        value = "9.9" if not self.sent_back(FakeModels.router["disputed"][-1]) else "13.1"
        return output_message(
            json.dumps(
                {
                    "response": (
                        f"The note says fatigue [cite:{finding}] and the table "
                        f"gives hemoglobin 13.1 [cite:{token}]."
                    ),
                    "citations": [
                        {"kind": "table", "cite": token, "summary": "Hemoglobin row."}
                    ],
                    "discrepancies": [
                        {
                            "attribute": "lab.hemoglobin",
                            "severity": "low",
                            "rationale": None,
                            "preferred": token,
                            "values": [
                                {"value": "fatigue", "cite": finding},
                                {"value": value, "cite": token},
                            ],
                        }
                    ],
                }
            )
        )

    # -- one subagent behaviour per scenario --------------------------------

    def read_the_note(self, body: dict) -> dict:
        note = file_id(listed_files(body["instructions"]), "note")
        return function_call("fetch", {"resource_id": note, "view": "text"})

    def play_cited(self, body: dict, results: list[dict]) -> dict:
        if not results:
            return self.read_the_note(body)

        messages = as_chat(body["input"])
        return output_message(cited_handle(_cite_handle(messages), messages))

    play_disputed = play_cited

    def play_prose(self, body: dict, results: list[dict]) -> dict:
        """Read the note, then claim something in prose; cite once sent back."""
        if results and not self.sent_back(body):
            return output_message(INVENTED)

        return self.play_cited(body, results)

    def play_unread(self, body: dict, results: list[dict]) -> dict:
        """Cite a file that was never opened; report a gap once sent back."""
        if self.sent_back(body):
            return output_message(
                json.dumps(
                    {
                        "response": "",
                        "citations": [],
                        "abstentions": ["No diagnosis is documented."],
                    }
                )
            )

        note = next(
            item
            for item in listed_files(body["instructions"])
            if item["modality"] == "note"
        )
        return output_message(
            json.dumps(
                {
                    "response": "The patient has metastatic melanoma [cite:1].",
                    "citations": [
                        {
                            "kind": "file",
                            "id": "1",
                            "file": "clinic_note.txt",
                            "web_path": note["web_path"],
                            "summary": "Invented.",
                        }
                    ],
                }
            )
        )

    def play_gap(self, body: dict, results: list[dict]) -> dict:
        """Read the note, then slip a claim in beside what is missing."""
        if not results:
            return self.read_the_note(body)

        return output_message(
            json.dumps(
                {
                    "response": INVENTED,
                    "citations": [],
                    "abstentions": ["HPV status is not documented."],
                    "needs": [
                        {"what": "AFP over time", "why": "trend", "from": "tabular"},
                        {"what": "a second opinion", "from": "oncologist"},
                        {"what": "its own help", "from": "notes"},
                    ],
                }
            )
        )

    def play_scope(self, body: dict, results: list[dict]) -> dict:
        """A table agent that tries a note before it reads its table."""
        if not results:
            router = FakeModels.router["scope"][0]["instructions"]
            note = file_id(listed_files(router), "note")
            return function_call("fetch", {"resource_id": note, "view": "text"})

        if len(results) == 1:
            table = file_id(listed_files(body["instructions"]), "structured")
            return function_call("fetch", {"resource_id": table, "view": "rows"})

        token = results[-1]["cite"]
        return output_message(
            json.dumps(
                {
                    "response": f"Hemoglobin was 13.1 [cite:{token}].",
                    "citations": [
                        {
                            "kind": "table",
                            "cite": token,
                            "summary": "Hemoglobin row.",
                            "cells": [{"row": 0, "column": "value", "value": "13.1"}],
                        }
                    ],
                }
            )
        )

    def play_ungranted(self, body: dict, results: list[dict]) -> dict:
        """A table agent that calls a case tool it was never offered."""
        if not results:
            return function_call("notes_search", {"query": "fatigue"})

        return output_message(
            json.dumps(
                {
                    "response": "",
                    "citations": [],
                    "abstentions": [json.dumps(results[-1])[:200]],
                }
            )
        )

    @staticmethod
    def sent_back(body: dict) -> bool:
        return any(
            str(item.get("content", "")).startswith("The server refused")
            for item in body["input"]
        )

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def ask(case_folder):  # noqa: F811 - the imported fixture
    model = ThreadingHTTPServer(("127.0.0.1", 0), FakeModels)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    answers: dict[str, dict] = {}

    try:
        with running_server(
            case_folder,
            harness=True,
            # Building the ledger would call the notes model, and the sandbox
            # would start containers; a developer's .env must not turn either on.
            HARNESS_LEDGER="off",
            HARNESS_SANDBOX="off",
            HARNESS_MODEL_API="responses",
            AZURE_OPENAI_ENDPOINT="",
            AZURE_OPENAI_REASONING_EFFORT="",
            OPENAI_BASE_URL=f"http://127.0.0.1:{model.server_address[1]}/v1",
            OPENAI_MODEL="fake-model",
        ) as server:

            def asked(scenario: str) -> dict:
                if scenario not in answers:
                    session = send_chat(server, scenario)["session_id"]
                    reply = wait_for_answer(server, session, timeout=30)
                    answers[scenario] = reply["history"][-1]

                return answers[scenario]

            yield asked
    finally:
        model.shutdown()


# ---------------------------------------------------------------------------
# What a subagent is told and given
# ---------------------------------------------------------------------------


def test_the_router_cites_the_subagents_checked_finding(ask):
    final = ask("cited")
    answer = json.loads(final["content"])

    assert answer["response"] == "It is on record [cite:notes.1]."
    assert answer["citations"][0]["web_path"].endswith("clinic_note.txt")
    assert answer["citations"][0]["basis"] == {
        "type": "quote",
        "checked": "server",
        "by": "notes",
    }
    assert any(
        step.get("kind") == "subagent" and step.get("name") == "notes"
        for step in final["steps"]
    )
    # The subagent's own read is tagged with its name, for the page to nest it.
    assert any(
        step.get("name") == "fetch" and step.get("by") == "notes"
        for step in final["steps"]
    )


def test_a_subagent_gets_its_own_tools_and_its_own_kind_of_file(ask):
    ask("cited")
    router, subagent = FakeModels.router["cited"][0], FakeModels.subagent["cited"][0]
    router_tools = {tool["name"] for tool in router["tools"]}
    subagent_tools = {tool["name"] for tool in subagent["tools"]}

    assert "spawn_subagent" in router_tools
    # The ledger is off, so its tools are granted and not offered.
    assert subagent_tools == {"notes_search", "describe", "fetch"}
    assert {item["modality"] for item in listed_files(router["instructions"])} == {
        "note",
        "structured",
    }
    assert {item["modality"] for item in listed_files(subagent["instructions"])} == {
        "note"
    }


def test_a_subagents_prompt_is_rules_then_role_then_skills_then_this_run(ask):
    ask("cited")
    prompt = FakeModels.subagent["cited"][0]["instructions"]
    parts = [
        "You are a subagent.",
        "# Chart abstractor",
        "Skill: chart-evidence",
        "Skill: source-conflicts",
        "This run:",
    ]
    places = [prompt.index(part) for part in parts]

    assert places == sorted(places)
    # Other agents' skills are not its own.
    assert "Skill: table-reading" not in prompt

    run = prompt.split("This run:")[1]

    assert "Cite only these: case reads (describe, fetch)." in run
    assert "You have 16 turns" in run
    assert "Not yours: lab tables, trends and computed scores (tabular)" in run
    # Who else it can name in a need: the agents with something to read here.
    assert "tabular: Table analyst." in run
    assert "dicom: Imaging analyst." not in run


def test_a_subagent_is_told_which_tools_its_skills_name_that_it_cannot_call(ask):
    ask("cited")
    run = FakeModels.subagent["cited"][0]["instructions"].split("This run:")[1]

    # notes is not granted exec, and the ledger is off, so notes_timeline is not
    # offered. clinical-timeline names both as routes to an interval.
    assert "Tools your skills name that you cannot call:" in run
    assert "notes_timeline, exec (clinical-timeline)" in run
    # A tool it holds is never listed.
    assert "fetch (" not in run


def test_the_router_is_offered_the_agents_this_case_has_files_for(ask):
    ask("cited")
    spawn = next(
        tool
        for tool in FakeModels.router["cited"][0]["tools"]
        if tool["name"] == "spawn_subagent"
    )

    # The case holds a note and a table, and no imaging.
    assert spawn["parameters"]["properties"]["agent"]["enum"] == [
        "notes",
        "tabular",
    ]
    assert "Skills now: table-reading, clinical-scores." in spawn["description"]

    # No agent sees another kind of file, so the router does the comparing.
    prompt = FakeModels.router["cited"][0]["instructions"]
    assert "Comparing sources is your work" in prompt
    assert "source-conflicts:" in prompt
    assert "Not for values or grades written in notes (notes)" in spawn["description"]
    assert "mcp__" not in spawn["description"]


def test_an_agent_opens_only_the_kinds_of_file_it_reads(ask):
    final = ask("scope")
    refused, read = (step for step in final["steps"] if step.get("name") in ("fetch",))

    assert refused["status"] == "error"
    assert "tabular does not read note files" in refused["detail"]
    assert read["status"] == "done"
    # The refused read left no cite token behind, so nothing can rest on it.
    assert FakeModels.told["scope"]["findings"][0]["id"] == "tabular.1"
    assert FakeModels.told["scope"]["findings"][0]["file"] == "labs.csv"


def test_a_tool_that_was_not_granted_does_not_run(ask):
    # The grant is what may run, not only what is offered: a model can name a tool
    # that was never in its list.
    final = ask("ungranted")
    step = next(step for step in final["steps"] if step.get("name") == "notes_search")

    assert step["status"] == "error"
    assert "tabular is not granted notes_search" in step["detail"]
    assert "Plan: follow-up" not in json.dumps(FakeModels.told["ungranted"])


def test_the_router_sets_a_finding_against_its_own_read_and_the_value_is_checked(ask):
    answer = json.loads(ask("disputed")["content"])
    (shown,) = answer["discrepancies"]
    note, table = shown["values"]
    refusal = FakeModels.router["disputed"][-1]["input"][-1]["content"]

    assert "9.9 is not in what" in refusal
    assert (note["value"], note["file"], note["by"]) == (
        "fatigue",
        "clinic_note.txt",
        "notes",
    )
    assert (table["value"], table["file"], table["by"]) == ("13.1", "labs.csv", "router")
    assert [note["side"], table["side"]] == [1, 2]
    assert shown["preferred"] == table["cite"]
    # Every value opens its source.
    assert {note["cite"], table["cite"]} == {c["id"] for c in answer["citations"]}


# ---------------------------------------------------------------------------
# What a subagent may return
# ---------------------------------------------------------------------------


def test_prose_about_a_file_it_read_is_sent_back_for_citations(ask):
    answer = json.loads(ask("prose")["content"])
    calls = FakeModels.subagent["prose"]

    # Read, claim in prose, then cite.
    assert len(calls) == 3
    correction = calls[-1]["input"][-1]["content"]
    assert "files were opened, so it must be the citation JSON" in correction
    assert answer["response"] == "It is on record [cite:notes.1]."
    assert INVENTED not in json.dumps(FakeModels.told["prose"])


def test_a_file_it_never_opened_is_not_evidence(ask):
    final = ask("unread")
    told = FakeModels.told["unread"]

    assert "findings" not in told
    assert told["abstentions"] == ["No diagnosis is documented."]
    assert final["content"] == "Not documented."
    correction = FakeModels.subagent["unread"][-1]["input"][-1]["content"]
    assert "is not an opened file" in correction


def test_only_the_gaps_of_an_uncited_reply_reach_the_router(ask):
    ask("gap")
    told = FakeModels.told["gap"]

    assert told["status"] == "ok"
    assert told["result"] == NOTHING_CITED
    assert told["abstentions"] == ["HPV status is not documented."]
    assert INVENTED not in json.dumps(told)


def test_a_need_names_only_an_agent_the_router_can_ask(ask):
    ask("gap")

    assert FakeModels.told["gap"]["needs"] == [
        {"what": "AFP over time", "why": "trend", "from": "tabular"},
        {"what": "a second opinion"},
        {"what": "its own help"},
    ]
