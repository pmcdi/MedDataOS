"""Each audit run is hashed with the one before it, so a changed record shows.

A run's hash covers everything stored for it and the previous run's hash. Change
any field of any run, or drop one, and every hash from there on stops matching.
That shows a change only to someone who kept a later hash (the head) somewhere
the database's owner cannot rewrite: anyone who can write the database can
rebuild the whole chain.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from meddataos.server import store


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDDATAOS_STORE", str(tmp_path / "store"))
    folder = tmp_path / "P1"
    folder.mkdir()
    return folder


def _run(n: int, **extra) -> dict:
    return {
        "run_id": f"r{n}",
        "session_id": "s1",
        "patient_id": "P1",
        "question": f"Question {n}?",
        "started_at": f"2026-12-02T10:0{n}:00+00:00",
        "finished_at": f"2026-12-02T10:0{n}:30+00:00",
        "duration_ms": 30000,
        "outcome": "success",
        "steps": [],
        "calls": [{"cite": "c1", "tool": "fetch", "sha256": "ab" * 32}],
        "refusals": [],
        "answer": json.dumps({"response": f"Answer {n} [cite:c1].", "citations": []}),
        "citations": [],
        **extra,
    }


def test_each_run_is_chained_to_the_one_before(root):
    store.append_audit_run(root, _run(1))
    store.append_audit_run(root, _run(2, findings=[{"id": "notes.1", "text": "t"}]))

    second, first = store.list_audit_runs(root)

    assert first["prev_hash"] == ""
    assert second["prev_hash"] == first["run_hash"]
    assert len(first["run_hash"]) == 64
    assert second["findings"] == [{"id": "notes.1", "text": "t"}]
    assert store.chain_problems(root) == ([], 0)


def test_a_changed_answer_breaks_the_chain_from_that_run_on(root):
    for n in (1, 2, 3):
        store.append_audit_run(root, _run(n))

    with sqlite3.connect(store.db_path(root)) as connection:
        connection.execute(
            "UPDATE audit_runs SET answer = ? WHERE run_id = 'r2'", ("Edited.",)
        )

    problems, _ = store.chain_problems(root)

    assert [problem["run_id"] for problem in problems] == ["r2"]
    assert "does not match" in problems[0]["problem"]


def test_a_dropped_run_shows(root):
    for n in (1, 2, 3):
        store.append_audit_run(root, _run(n))

    with sqlite3.connect(store.db_path(root)) as connection:
        connection.execute("DELETE FROM audit_runs WHERE run_id = 'r2'")

    problems, _ = store.chain_problems(root)

    assert [problem["run_id"] for problem in problems] == ["r3"]
    assert "previous run" in problems[0]["problem"]


def test_the_head_is_the_last_runs_hash(root):
    store.append_audit_run(root, _run(1))
    store.append_audit_run(root, _run(2))

    newest = store.list_audit_runs(root)[0]

    assert store.chain_head(root) == newest["run_hash"]


OLD_SCHEMA = """
CREATE TABLE audit_runs (
    run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, patient_id TEXT,
    question TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
    duration_ms INTEGER, outcome TEXT NOT NULL, steps TEXT NOT NULL,
    calls TEXT NOT NULL, refusals TEXT NOT NULL, answer TEXT NOT NULL,
    citations TEXT NOT NULL
);
"""


def test_a_store_from_before_hashing_is_brought_up_to_date(root):
    path = store.db_path(root)
    path.parent.mkdir(parents=True)

    with sqlite3.connect(path) as connection:
        connection.executescript(OLD_SCHEMA)
        connection.execute(
            "INSERT INTO audit_runs VALUES "
            "('r0','s1','P1','Old?','2026-11-01','2026-11-01',1,'success',"
            "'[]','[]','[]','Old answer.','[]')"
        )

    store.append_audit_run(root, _run(1))
    newest, oldest = store.list_audit_runs(root)

    assert oldest["run_hash"] == "" and oldest["findings"] == []
    assert newest["prev_hash"] == ""
    assert store.chain_problems(root) == ([], 1)


def test_warnings_are_kept_and_covered_by_the_hash(root):
    warning = {"by": "notes", "check": "quote_numbers", "problem": "70 is not quoted"}
    store.append_audit_run(root, _run(1, warnings=[warning]))

    (run,) = store.list_audit_runs(root)
    assert run["warnings"] == [warning]

    with sqlite3.connect(store.db_path(root)) as connection:
        connection.execute("UPDATE audit_runs SET warnings = '[]'")

    problems, _ = store.chain_problems(root)
    assert [problem["run_id"] for problem in problems] == ["r1"]
