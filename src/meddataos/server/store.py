"""SQLite persistence and audit runs for the open case under data/cases/."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from meddataos.server.state import APP_ROOT, Session, log

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    patient_id TEXT,
    history TEXT NOT NULL,
    uploaded_file TEXT
);

CREATE TABLE IF NOT EXISTS pins (
    patient_id TEXT NOT NULL,
    pin_id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (patient_id, pin_id)
);

CREATE TABLE IF NOT EXISTS reviews (
    patient_id TEXT NOT NULL,
    review_key TEXT NOT NULL,
    checklist_state TEXT NOT NULL,
    PRIMARY KEY (patient_id, review_key)
);

CREATE TABLE IF NOT EXISTS audit_runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    patient_id TEXT,
    question TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    duration_ms INTEGER,
    outcome TEXT NOT NULL,
    steps TEXT NOT NULL,
    calls TEXT NOT NULL,
    refusals TEXT NOT NULL,
    answer TEXT NOT NULL,
    citations TEXT NOT NULL,
    findings TEXT NOT NULL DEFAULT '[]',
    prev_hash TEXT NOT NULL DEFAULT '',
    run_hash TEXT NOT NULL DEFAULT '',
    warnings TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_audit_session ON audit_runs(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_audit_patient ON audit_runs(patient_id, started_at);
"""

# Columns added after the first schema, brought into an older store on open.
_ADDED_COLUMNS = (
    ("audit_runs", "findings", "TEXT NOT NULL DEFAULT '[]'"),
    ("audit_runs", "prev_hash", "TEXT NOT NULL DEFAULT ''"),
    ("audit_runs", "run_hash", "TEXT NOT NULL DEFAULT ''"),
    ("audit_runs", "warnings", "TEXT NOT NULL DEFAULT '[]'"),
)

# What a run's hash covers, in this order: every stored field of the run.
_HASHED = (
    "run_id",
    "session_id",
    "patient_id",
    "question",
    "started_at",
    "finished_at",
    "duration_ms",
    "outcome",
    "steps",
    "calls",
    "refusals",
    "answer",
    "citations",
    "findings",
    "warnings",
)
# Fields added after the chain began. An empty one is left out of the hash, so a
# run hashed before the field existed still matches.
_EMPTY_UNHASHED = {"findings": "[]", "warnings": "[]"}


def case_dir(root: Path) -> Path:
    """Folder for this case path under MEDDATAOS_STORE (default data/cases)."""
    digest = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    store = os.getenv("MEDDATAOS_STORE") or str(APP_ROOT / "data" / "cases")
    return Path(store).expanduser() / digest


def db_path(root: Path) -> Path:
    """SQLite file for ``root``."""
    return case_dir(root) / "store.db"


def _connect(root: Path) -> sqlite3.Connection:
    path = db_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(_SCHEMA)

    for table, column, kind in _ADDED_COLUMNS:
        present = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}

        if column not in present:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    connection.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('case', ?)",
        (str(root.resolve()),),
    )
    connection.commit()
    return connection


def _migrate_json(root: Path) -> None:
    """Import a legacy store.json into SQLite once."""
    legacy = case_dir(root) / "store.json"
    database = db_path(root)

    if not legacy.is_file() or database.is_file():
        return

    try:
        payload = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("server", f"could not migrate legacy store {legacy}: {exc}")
        return

    if not isinstance(payload, dict):
        return

    def table(key: str) -> dict:
        """One part of the legacy file, or nothing when it is not an object."""
        value = payload.get(key)
        return value if isinstance(value, dict) else {}

    pins, reviews = table("pins"), table("reviews")
    found = sessions_from_store(table("sessions"))

    save(root, found, pins, reviews)
    backup = legacy.with_suffix(".json.bak")

    try:
        legacy.replace(backup)
        log("server", f"migrated legacy store to {database}")
    except OSError as exc:
        log("server", f"could not rename legacy store {legacy}: {exc}")


def load(root: Path) -> dict:
    """Read sessions, pins, and reviews for ``root``."""
    _migrate_json(root)

    if not db_path(root).is_file():
        return {"sessions": {}, "pins": {}, "reviews": {}}

    try:
        with _connect(root) as connection:
            sessions = {
                row["session_id"]: {
                    "patient_id": row["patient_id"],
                    "history": json.loads(row["history"]),
                    "uploaded_file": row["uploaded_file"],
                }
                for row in connection.execute(
                    "SELECT session_id, patient_id, history, uploaded_file "
                    "FROM sessions"
                )
            }
            pins: dict[str, list] = {}

            for row in connection.execute("SELECT patient_id, pin_id, data FROM pins"):
                entry = json.loads(row["data"])
                pins.setdefault(row["patient_id"], []).append(entry)

            reviews: dict[str, dict] = {}

            for row in connection.execute(
                "SELECT patient_id, review_key, checklist_state FROM reviews"
            ):
                reviews.setdefault(row["patient_id"], {})[row["review_key"]] = (
                    json.loads(row["checklist_state"])
                )
    except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
        log("server", f"could not read case store {db_path(root)}: {exc}")
        return {"sessions": {}, "pins": {}, "reviews": {}}

    return {"sessions": sessions, "pins": pins, "reviews": reviews}


def save(root: Path, sessions: dict[str, Session], pins: dict, reviews: dict) -> None:
    """Write sessions, pins, and reviews for ``root``. Audit runs are append-only."""
    try:
        with _connect(root) as connection:
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM pins")
            connection.execute("DELETE FROM reviews")

            for session_id, session in sessions.items():
                connection.execute(
                    """
                    INSERT INTO sessions(session_id, patient_id, history, uploaded_file)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        session.patient_id,
                        json.dumps(session.history, ensure_ascii=False),
                        session.uploaded_file,
                    ),
                )

            for patient_id, patient_pins in pins.items():
                if not isinstance(patient_pins, list):
                    continue

                for pin in patient_pins:
                    if not isinstance(pin, dict) or not pin.get("pin_id"):
                        continue

                    connection.execute(
                        """
                        INSERT INTO pins(patient_id, pin_id, data)
                        VALUES (?, ?, ?)
                        """,
                        (
                            patient_id,
                            pin["pin_id"],
                            json.dumps(pin, ensure_ascii=False),
                        ),
                    )

            for patient_id, patient_reviews in reviews.items():
                if not isinstance(patient_reviews, dict):
                    continue

                for key, checklist in patient_reviews.items():
                    connection.execute(
                        """
                        INSERT INTO reviews(patient_id, review_key, checklist_state)
                        VALUES (?, ?, ?)
                        """,
                        (
                            patient_id,
                            key,
                            json.dumps(checklist, ensure_ascii=False),
                        ),
                    )

            connection.commit()
    except (OSError, sqlite3.Error) as exc:
        log("server", f"could not write case store {db_path(root)}: {exc}")


def sessions_from_store(raw: dict) -> dict[str, Session]:
    """Build Session objects from stored data. In-flight flags stay clear."""
    found: dict[str, Session] = {}

    for session_id, entry in raw.items():
        if not isinstance(session_id, str) or not isinstance(entry, dict):
            continue

        history = entry.get("history")
        uploaded = entry.get("uploaded_file")
        found[session_id] = Session(
            patient_id=entry.get("patient_id"),
            history=list(history) if isinstance(history, list) else [],
            processing=False,
            uploaded_file=uploaded if isinstance(uploaded, str) else None,
        )

    return found


def run_digest(prev_hash: str, values: dict) -> str:
    """The hash of one stored run: its fields as stored, after the previous hash."""
    fields = {
        name: values.get(name)
        for name in _HASHED
        if values.get(name) != _EMPTY_UNHASHED.get(name)
    }
    encoded = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{prev_hash}\n{encoded}".encode()).hexdigest()


def append_audit_run(root: Path, record: dict) -> str:
    """Append one answered question audit record. Returns ``run_id``.

    The run is hashed with the hash of the run stored before it, so a run
    changed or removed later breaks the chain (``chain_problems``).
    """
    run_id = record.get("run_id") or uuid4().hex
    values = {
        "run_id": run_id,
        "session_id": record["session_id"],
        "patient_id": record.get("patient_id"),
        "question": record["question"],
        "started_at": record["started_at"],
        "finished_at": record.get("finished_at") or datetime.now(UTC).isoformat(),
        "duration_ms": record.get("duration_ms"),
        "outcome": record.get("outcome", "success"),
        "steps": json.dumps(record.get("steps") or [], ensure_ascii=False),
        "calls": json.dumps(record.get("calls") or [], ensure_ascii=False),
        "refusals": json.dumps(record.get("refusals") or [], ensure_ascii=False),
        "answer": record.get("answer") or "",
        "citations": json.dumps(record.get("citations") or [], ensure_ascii=False),
        "findings": json.dumps(record.get("findings") or [], ensure_ascii=False),
        "warnings": json.dumps(record.get("warnings") or [], ensure_ascii=False),
    }

    try:
        with _connect(root) as connection:
            # Read the last hash and write the next run as one step, so two
            # answers finishing together cannot chain to the same run.
            connection.execute("BEGIN IMMEDIATE")
            last = connection.execute(
                "SELECT run_hash FROM audit_runs ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            prev_hash = last["run_hash"] if last is not None else ""
            columns = [*_HASHED, "prev_hash", "run_hash"]
            connection.execute(
                f"INSERT INTO audit_runs({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                (
                    *(values[name] for name in _HASHED),
                    prev_hash,
                    run_digest(prev_hash, values),
                ),
            )
            connection.commit()
    except (OSError, sqlite3.Error) as exc:
        log("server", f"could not write audit run to {db_path(root)}: {exc}")

    return run_id


def chain_problems(root: Path) -> tuple[list[dict], int]:
    """Runs whose hash does not hold, and how many runs predate hashing.

    A run's hash must match its stored fields, and its ``prev_hash`` must be the
    hash of the run stored before it. A run from before hashing has neither.
    """
    if not db_path(root).is_file():
        return [], 0

    with _connect(root) as connection:
        rows = connection.execute(
            f"SELECT {', '.join(_HASHED)}, prev_hash, run_hash "
            "FROM audit_runs ORDER BY rowid"
        ).fetchall()

    problems: list[dict] = []
    unhashed = 0
    previous = ""

    for row in rows:
        values = dict(row)

        if not values["run_hash"]:
            unhashed += 1
            previous = ""
            continue

        if values["prev_hash"] != previous:
            problems.append(
                {
                    "run_id": values["run_id"],
                    "problem": "it does not follow the previous run: a run before "
                    "it was changed, removed or put in",
                }
            )
        elif run_digest(previous, values) != values["run_hash"]:
            problems.append(
                {
                    "run_id": values["run_id"],
                    "problem": "its hash does not match its content: the run was "
                    "changed after it was written",
                }
            )

        previous = values["run_hash"]

    return problems, unhashed


def chain_head(root: Path) -> str:
    """The hash of the last run stored, or empty when there is none.

    Kept somewhere the store's owner cannot change, it shows any later edit.
    """
    if not db_path(root).is_file():
        return ""

    with _connect(root) as connection:
        last = connection.execute(
            "SELECT run_hash FROM audit_runs ORDER BY rowid DESC LIMIT 1"
        ).fetchone()

    return str(last["run_hash"]) if last is not None else ""


def list_audit_runs(
    root: Path,
    *,
    session_id: str | None = None,
    patient_id: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Return audit runs newest first, optionally scoped to one session or patient."""
    if not db_path(root).is_file():
        return []

    limit = max(1, min(int(limit), 500))
    query = (
        "SELECT run_id, session_id, patient_id, question, started_at, finished_at, "
        "duration_ms, outcome, steps, calls, refusals, answer, citations, "
        "findings, warnings, prev_hash, run_hash "
        "FROM audit_runs"
    )
    params: list = []
    clauses: list[str] = []

    if session_id:
        clauses.append("session_id = ?")
        params.append(session_id)

    if patient_id:
        clauses.append("patient_id = ?")
        params.append(patient_id)

    if clauses:
        query += " WHERE " + " AND ".join(clauses)

    query += " ORDER BY started_at DESC LIMIT ?"
    params.append(limit)

    try:
        with _connect(root) as connection:
            rows = connection.execute(query, params).fetchall()
    except (OSError, sqlite3.Error) as exc:
        log("server", f"could not read audit runs from {db_path(root)}: {exc}")
        return []

    runs = []

    for row in rows:
        runs.append(
            {
                "run_id": row["run_id"],
                "session_id": row["session_id"],
                "patient_id": row["patient_id"],
                "question": row["question"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "duration_ms": row["duration_ms"],
                "outcome": row["outcome"],
                "steps": json.loads(row["steps"]),
                "calls": json.loads(row["calls"]),
                "refusals": json.loads(row["refusals"]),
                "answer": row["answer"],
                "citations": json.loads(row["citations"]),
                "findings": json.loads(row["findings"]),
                "warnings": json.loads(row["warnings"]),
                "prev_hash": row["prev_hash"],
                "run_hash": row["run_hash"],
            }
        )

    return runs


# What a run printed is kept up to this size, so a saved answer can be checked
# against it; a larger output is kept as its hash alone.
MAX_AUDIT_OUTPUT = 20_000


def calls_for_audit(calls: dict[str, dict]) -> list[dict]:
    """Each call: how to repeat it, and the hashes of what it read or printed.

    File bodies and note text are left out: the case folder holds them, and the
    hash says whether it still holds the same ones.
    """
    found = []

    for token, record in calls.items():
        if not isinstance(record, dict):
            continue

        entry = {
            "cite": token,
            "tool": record.get("tool"),
            "arguments": record.get("arguments") or {},
            "web_path": record.get("web_path"),
            "modality": record.get("modality"),
            "file": record.get("file"),
            "by": record.get("by", "router"),
        }

        for name in ("sha256", "output_sha256", "tool_digest"):
            if record.get(name):
                entry[name] = record[name]

        output = record.get("output")

        if output is not None:
            encoded = json.dumps(output, ensure_ascii=False)

            if len(encoded) <= MAX_AUDIT_OUTPUT:
                entry["output"] = output

        found.append(entry)

    return found


def citations_for_audit(message: str) -> list[dict]:
    """Citation summaries from a delivered answer, without evidence quotes."""
    try:
        parsed = json.loads(message)
    except json.JSONDecodeError:
        return []

    citations = parsed.get("citations") if isinstance(parsed, dict) else None

    if not isinstance(citations, list):
        return []

    kept = []

    for item in citations:
        if not isinstance(item, dict):
            continue

        kept.append(
            {
                key: item[key]
                for key in (
                    "cite",
                    "id",
                    "kind",
                    "web_path",
                    "summary",
                    "agent",
                    "inputs",
                    "finding",
                    "basis",
                )
                if key in item
            }
        )

    return kept
