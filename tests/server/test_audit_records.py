"""What the audit keeps so a saved answer can be checked again without a model.

Each read records the SHA-256 of the file it opened; a run of code records the
hash of what it printed, and an MCP tool the hash of its definition. The audit
keeps those, the arguments to repeat each read, and the agents' findings.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from meddataos.core.datactrl import tools
from meddataos.harness import mcp
from meddataos.harness.mcp_config import fingerprints
from meddataos.server import digest, dispatch, store
from meddataos.server.case import case
from meddataos.server.findings import Finding
from meddataos.server.state import state

from tests.harness.test_mcp_hardening import fake_server, tool
from tests.server.test_router_answer import Question

NOTE = "Clinic note. Platelets 97 today.\n"


def test_a_file_is_hashed_by_its_bytes(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text(NOTE)

    assert digest.of_path(path) == hashlib.sha256(NOTE.encode()).hexdigest()
    assert digest.of_path(tmp_path / "missing.txt") is None


def test_a_series_folder_changes_when_any_slice_does(tmp_path):
    series = tmp_path / "CT"
    series.mkdir()
    (series / "1.dcm").write_bytes(b"one")
    (series / "2.dcm").write_bytes(b"two")
    before = digest.of_path(series)

    (series / "2.dcm").write_bytes(b"TWO")
    edited = digest.of_path(series)
    (series / "2.dcm").rename(series / "3.dcm")
    renamed = digest.of_path(series)

    assert len({before, edited, renamed}) == 3


def test_a_value_hashes_the_same_whatever_the_key_order():
    assert digest.of_value({"a": 1, "b": [2]}) == digest.of_value({"b": [2], "a": 1})


@pytest.fixture
def opened(monkeypatch, tmp_path) -> Question:
    asked = Question(monkeypatch)
    root = tmp_path / "P1"
    root.mkdir()
    (root / "clinic.txt").write_text(NOTE)
    monkeypatch.setattr(state, "root", root)
    monkeypatch.setattr(state, "report", tools.discover(str(root)))
    monkeypatch.setattr(state, "save", lambda: None)
    state.calls["s1"] = {}
    return asked


def test_a_read_records_the_hash_of_the_file_it_opened(opened):
    (note,) = state.report["notes"]
    read = case.run("fetch", {"resource_id": note["id"], "view": "text"}, "s1")

    record = state.calls["s1"][read["cite"]]
    assert record["sha256"] == hashlib.sha256(NOTE.encode()).hexdigest()


def test_a_run_records_the_hash_of_what_it_printed_and_of_its_tool(opened):
    printed = {"stdout": "volume_ml=12.5\n", "exit_code": 0}
    token = case.remember_output(
        "s1", "mcp__seg__segment", {"path": "x"}, printed, "dicom", tool_digest="d" * 64
    )

    record = state.calls["s1"][token]
    assert record["output_sha256"] == digest.of_value(printed)
    assert record["tool_digest"] == "d" * 64


def test_an_mcp_tool_keeps_the_hash_of_its_definition():
    hub = mcp.McpHub([])
    listed = [tool("segment", "Segment a CT.", {"type": "object"})]
    hub._register(fake_server("seg"), listed)

    assert hub.tools["mcp__seg__segment"].digest == fingerprints(listed)["segment"]


def test_the_audit_keeps_how_to_repeat_each_read_and_what_it_found():
    calls = {
        "c1": {
            "tool": "fetch",
            "arguments": {"resource_id": "note:1", "view": "text"},
            "file": "clinic.txt",
            "web_path": "/case/clinic.txt",
            "modality": "note",
            "by": "notes",
            "sha256": "a" * 64,
            "span": {"text": "long note text"},
        },
        "c2": {
            "tool": "exec",
            "arguments": {"command": "python v.py"},
            "file": "exec run",
            "web_path": "",
            "modality": "derived",
            "by": "router",
            "output": {"stdout": "12.5"},
            "output_sha256": "b" * 64,
        },
    }

    read, run = store.calls_for_audit(calls)

    assert read["arguments"] == {"resource_id": "note:1", "view": "text"}
    assert read["sha256"] == "a" * 64
    assert "span" not in read and "output" not in read
    assert run["output"] == {"stdout": "12.5"}
    assert run["output_sha256"] == "b" * 64


def test_a_large_output_is_kept_as_its_hash_alone():
    calls = {
        "c1": {
            "tool": "exec",
            "arguments": {},
            "modality": "derived",
            "output": {"stdout": "x" * (store.MAX_AUDIT_OUTPUT + 1)},
            "output_sha256": "b" * 64,
        }
    }

    (run,) = store.calls_for_audit(calls)

    assert "output" not in run
    assert run["output_sha256"] == "b" * 64


def test_a_delivered_answer_audits_the_findings_behind_it(monkeypatch):
    asked = Question(monkeypatch)
    audited: list[dict] = []
    monkeypatch.setattr(state, "root", object())
    monkeypatch.setattr(state, "save", lambda: None)
    monkeypatch.setattr(store, "append_audit_run", lambda root, run: audited.append(run))
    state.runs["s1"] = {"run_id": "r1", "question": "q", "started_at": "t", "refusals": []}
    citation = {
        "id": "notes.1",
        "finding": "notes.1",
        "kind": "note",
        "file": "clinic.txt",
        "web_path": "/case/clinic.txt",
        "summary": "Platelets 97.",
        "basis": {"type": "quote", "checked": "server", "by": "notes"},
    }
    state.findings["s1"] = {
        "notes.1": Finding("notes.1", "notes", "Platelets were 97 [cite:notes.1].", citation)
    }
    answer = json.dumps({"response": "Platelets were 97 [cite:notes.1].", "citations": []})

    asked.run([answer], calls={})

    (run,) = audited
    assert run["findings"] == [
        {"id": "notes.1", "agent": "notes", "text": "Platelets were 97 [cite:notes.1]."}
    ]
