"""Check saved answers again against the case folder, with no model.

    pixi run verify <case> [--run RUN_ID] [--session SESSION_ID] [--json]

Every answer the server delivers is kept in the case's audit with the exact
command behind each citation, the SHA-256 of each file it read, what each run of
code printed, and each finding's text. This repeats every cited read and checks:

- the audit chain: no run was changed, removed or put in after it was written;
- each file: it still has the hash it had when it was read;
- each quote: it is still at its place in the note;
- each cell: it still holds its value;
- each computed value: it is what the run printed (the run is not repeated),
  and what was printed still has its hash;
- each header field: the series still gives it;
- each sentence's numbers and dates: they are in what the sentence cites.

What a model judged cannot be repeated without one: a description of an image,
and whether a quote supports its sentence. Those are counted, not checked. The
audit chain shows a change only to someone who kept a later head hash where the
store's owner cannot rewrite it.

Exit status: 0 when every check passed, 1 when one failed, 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from meddataos.core.datactrl import tools
from meddataos.core.verifier import discrepancies
from meddataos.core.verifier.contract import Contract
from meddataos.server import digest, store
from meddataos.server.case import Case

PASS = "pass"
FAIL = "fail"
NOT_CHECKED = "not_checked"

# Reads that can be repeated cheaply. An image view is left alone: what a model
# saw in it is not something code can check.
_REPEATED = {"fetch", "describe"}


@dataclass
class Check:
    """One thing checked again, and how it came out."""

    what: str
    status: str
    detail: str = ""


@dataclass
class RunReport:
    """The checks of one saved answer."""

    run_id: str
    question: str
    outcome: str
    finished_at: str
    checks: list[Check] = field(default_factory=list)


@dataclass
class Report:
    """The checks of a case's saved answers."""

    case: str
    head: str
    unhashed: int
    runs: list[RunReport] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Whether no check failed."""
        return all(check.status != FAIL for run in self.runs for check in run.checks)

    def as_dict(self) -> dict:
        """The report as JSON-ready data."""
        return {**asdict(self), "ok": self.ok}


# ---------------------------------------------------------------------------
# The case and its audit
# ---------------------------------------------------------------------------


def check(
    root: Path, run_id: str | None = None, session_id: str | None = None
) -> Report:
    """Check the saved answers of the case at ``root``, oldest first."""
    rows = _resources(root)
    problems, unhashed = store.chain_problems(root)
    broken = {item["run_id"]: item["problem"] for item in problems}
    runs = store.list_audit_runs(root, session_id=session_id, limit=500)
    report = Report(str(root), store.chain_head(root), unhashed)

    for run in reversed(runs):
        if run_id and run["run_id"] != run_id:
            continue

        checked = RunReport(
            run["run_id"],
            run["question"],
            run["outcome"],
            run["finished_at"],
        )

        if not run.get("run_hash"):
            checked.checks.append(
                Check("audit chain", NOT_CHECKED, "the run predates hashing")
            )
        elif run["run_id"] in broken:
            checked.checks.append(Check("audit chain", FAIL, broken[run["run_id"]]))
        else:
            checked.checks.append(Check("audit chain", PASS))

        checked.checks += check_run(run, root, rows)
        report.runs.append(checked)

    return report


def _resources(root: Path) -> dict[str, dict]:
    """The case's files by resource id, opened afresh so edits are seen."""
    report = tools.discover(str(root))
    rows: dict[str, dict] = {}

    for kind in ("notes", "structured", "dicom"):
        for ref in report.get(kind) or []:
            if isinstance(ref, dict) and isinstance(ref.get("id"), str):
                rows[ref["id"]] = ref

    return rows


def check_run(
    run: dict, root: Path, rows: dict[str, dict] | None = None
) -> list[Check]:
    """The checks of one saved answer, without its place in the audit chain."""
    rows = _resources(root) if rows is None else rows
    checks = _file_checks(run.get("calls") or [], root, rows)

    try:
        answer = json.loads(run.get("answer") or "")
    except json.JSONDecodeError:
        return checks

    if not isinstance(answer, dict) or not isinstance(answer.get("citations"), list):
        return checks

    outputs = {
        str(call.get("cite")): call
        for call in run.get("calls") or []
        if isinstance(call, dict) and call.get("cite")
    }
    said = {
        str(item.get("id")): str(item.get("text") or "")
        for item in run.get("findings") or []
        if isinstance(item, dict)
    }
    calls: dict[str, dict] = {}
    held: dict[str, list] = {}
    unsaid: list[str] = []

    for citation in answer["citations"]:
        if not isinstance(citation, dict):
            continue

        found, record = _citation_checks(citation, root, rows, outputs)
        checks += found
        name = str(citation.get("id") or citation.get("cite") or "")

        if citation.get("finding") and name in said:
            text = Contract._MARKER.sub(" ", said[name])
            held[name] = discrepancies.holding(
                [*discrepancies.record_of(citation), text]
            )
        elif citation.get("finding"):
            # A run saved before findings were kept: what its agent wrote is
            # unknown, so a sentence citing it is not judged.
            unsaid.append(name)
        elif record is not None:
            calls[name] = record

    response = str(answer.get("response") or "")
    problem = Contract.sentence_numbers_problem(response, calls, held)
    detail = problem or (
        f"sentences citing {', '.join(unsaid)} were not judged: the run predates "
        "keeping what agents wrote"
        if unsaid
        else ""
    )
    checks.append(Check("numbers", FAIL if problem else PASS, detail))
    return checks


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def _file_checks(calls: list, root: Path, rows: dict[str, dict]) -> list[Check]:
    """Whether each file the answer's question read still has its hash."""
    checks: list[Check] = []
    seen: set[str] = set()

    for call in calls:
        if not isinstance(call, dict) or not call.get("sha256"):
            continue

        resource_id = (call.get("arguments") or {}).get("resource_id")
        ref = rows.get(resource_id) if isinstance(resource_id, str) else None
        name = str(call.get("file") or resource_id)

        if not isinstance(resource_id, str) or resource_id in seen:
            continue

        seen.add(resource_id)

        if ref is None or not isinstance(ref.get("path"), str):
            checks.append(Check(f"file {name}", FAIL, "it is no longer in the case"))
            continue

        now = digest.of_path(root / ref["path"])

        if now == call["sha256"]:
            checks.append(Check(f"file {name}", PASS, "unchanged"))
        else:
            checks.append(
                Check(f"file {name}", FAIL, "it changed after the answer read it")
            )

    return checks


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------


def _citation_checks(
    citation: dict, root: Path, rows: dict[str, dict], outputs: dict[str, dict]
) -> tuple[list[Check], dict | None]:
    """Checks of one citation, and the repeated read behind it, when there is one."""
    name = str(citation.get("id") or citation.get("cite") or "?")
    basis = _object(citation.get("basis"))

    if basis.get("type") == "model_read":
        return [Check(f"image read {name}", NOT_CHECKED, "a model looked at it")], None

    command = _object(citation.get("command"))
    tool = command.get("tool")
    arguments = _object(command.get("arguments"))

    if tool in _REPEATED:
        return _read_checks(citation, name, str(tool), arguments, root, rows)

    run = outputs.get(str(citation.get("cite") or ""))

    if run is not None and run.get("modality") == "derived":
        return _run_checks(citation, name, run)

    return [], None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _repeat(
    tool: str, arguments: dict, root: Path, rows: dict[str, dict]
) -> tuple[dict | None, str]:
    """The record a repeated read gives, as the server keeps one, or why not."""
    ref = rows.get(str(arguments.get("resource_id")))

    if ref is None:
        return None, "its file is no longer in the case"

    if ref.get("modality") == "dicom" and arguments.get("view") not in (
        None,
        "metadata",
    ):
        return None, ""

    try:
        result = json.loads(tools.dispatch(tool, {**arguments, "root": str(root)}))
    except Exception as exc:  # noqa: BLE001 - a read that fails now is a finding
        return None, f"the read fails now: {exc}"

    record: dict[str, Any] = {"tool": tool, "arguments": arguments}
    table = Case._call_table(ref, tool, result)
    span = Case._call_span(ref, tool, arguments, result)

    if table:
        record["table"] = table

    if span:
        record["span"] = span

    if ref.get("modality") == "dicom":
        raw = result.get("summary") if tool == "describe" else result.get("data")
        metadata = (
            raw.get("metadata") if tool == "fetch" and isinstance(raw, dict) else raw
        )
        record["metadata"] = Case._dicom_metadata(metadata)

    return record, ""


def _read_checks(
    citation: dict,
    name: str,
    tool: str,
    arguments: dict,
    root: Path,
    rows: dict[str, dict],
) -> tuple[list[Check], dict | None]:
    record, why = _repeat(tool, arguments, root, rows)

    if record is None:
        return ([Check(f"read {name}", FAIL, why)] if why else []), None

    checks = (
        _quote_checks(citation, name, record)
        + _cell_checks(citation, name, record)
        + _metadata_checks(citation, name, record)
    )

    if citation.get("kind") == "derived" and record.get("table"):
        value = (citation.get("result") or {}).get("value")
        returned = Contract.returned(value, [record["table"]])
        checks.append(
            Check(
                f"computed {name}",
                PASS if returned else FAIL,
                "" if returned else f"the read no longer returns {value!r}",
            )
        )

    return checks, record


def _quote_checks(citation: dict, name: str, record: dict) -> list[Check]:
    span = record.get("span")

    if not isinstance(span, dict):
        return []

    text = str(span.get("text") or "")
    origin = Contract.as_int(span.get("origin")) or 0
    checks: list[Check] = []

    for item in citation.get("evidence") or []:
        if not isinstance(item, dict) or not isinstance(item.get("quote"), str):
            continue

        start, end = (
            Contract.as_int(item.get("start")),
            Contract.as_int(item.get("end")),
        )

        if start is None or end is None:
            checks.append(
                Check(f"quote {name}", NOT_CHECKED, "the server never placed it")
            )
            continue

        found = text[start - origin : end - origin]

        if found == item["quote"]:
            checks.append(Check(f"quote {name}", PASS))
        else:
            checks.append(
                Check(
                    f"quote {name}",
                    FAIL,
                    f"characters {start}-{end} now read {found[:80]!r}",
                )
            )

    return checks


def _cell_checks(citation: dict, name: str, record: dict) -> list[Check]:
    table = record.get("table")

    if not isinstance(table, dict):
        return []

    checks: list[Check] = []

    for cell in citation.get("cells") or []:
        if not isinstance(cell, dict):
            continue

        _checked, problem = Contract._cell(table, cell)
        what = f"cell {name} row {cell.get('row')}"
        checks.append(Check(what, FAIL if problem else PASS, problem or ""))

    return checks


def _metadata_checks(citation: dict, name: str, record: dict) -> list[Check]:
    saved = ((citation.get("dicom") or {}).get("metadata")) or {}
    now = record.get("metadata")

    if not saved or not isinstance(now, dict):
        return []

    fields = citation.get("fields") or list(saved)
    changed = [
        field_name
        for field_name in fields
        if field_name in saved and str(saved[field_name]) != str(now.get(field_name))
    ]
    detail = f"changed: {', '.join(changed)}" if changed else ""
    return [Check(f"metadata {name}", FAIL if changed else PASS, detail)]


def _run_checks(
    citation: dict, name: str, run: dict
) -> tuple[list[Check], dict | None]:
    """A computed value against what its run printed, kept in the audit."""
    output = run.get("output")
    token = str(run.get("cite"))

    if output is None:
        why = (
            "what the run printed was too large to keep; only its hash was"
            if run.get("output_sha256")
            else "the run predates keeping what runs printed"
        )
        return [Check(f"computed {name}", NOT_CHECKED, why)], None

    checks: list[Check] = []

    if run.get("output_sha256"):
        same = digest.of_value(output) == run["output_sha256"]
        checks.append(
            Check(
                f"output {token}",
                PASS if same else FAIL,
                ""
                if same
                else "what was kept does not match the hash taken at the run",
            )
        )

    if citation.get("kind") == "derived":
        value = (citation.get("result") or {}).get("value")
        printed = Contract.returned(value, [output])
        checks.append(
            Check(
                f"computed {name}",
                PASS if printed else FAIL,
                "the run is not repeated"
                if printed
                else f"the run did not print {value!r}",
            )
        )

    return checks, {
        "tool": run.get("tool"),
        "arguments": run.get("arguments") or {},
        "output": output,
    }


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

_MARKS = {PASS: "pass", FAIL: "FAIL", NOT_CHECKED: "----"}


def _print(report: Report) -> None:
    print(f"Case: {report.case}")
    print(
        f"Audit head: {report.head or '(no hashed runs)'}"
        "  (keep it where the store's owner cannot change it)"
    )

    if report.unhashed:
        print(f"{report.unhashed} run(s) predate hashing.")

    counts = {PASS: 0, FAIL: 0, NOT_CHECKED: 0}

    for run in report.runs:
        print(f"\nRun {run.run_id}  {run.finished_at}  ({run.outcome})")
        print(f"  {run.question[:100]}")

        for item in run.checks:
            counts[item.status] += 1
            detail = f": {item.detail}" if item.detail else ""
            print(f"  {_MARKS[item.status]}  {item.what}{detail}")

    print(
        f"\n{counts[PASS]} passed, {counts[FAIL]} failed, {counts[NOT_CHECKED]} not "
        "checked (a model judged them, or they cannot be repeated)."
    )
    print("All checks passed." if report.ok else "Some checks failed.")


def main(argv: list[str] | None = None) -> int:
    """Check a case's saved answers; see the module docstring."""
    parser = argparse.ArgumentParser(
        prog="verify",
        description="Check saved answers again against the case folder, with no model.",
    )
    parser.add_argument("case", type=Path, help="the case folder the server opened")
    parser.add_argument("--run", help="check only this run id")
    parser.add_argument("--session", help="check only this chat session")
    parser.add_argument("--store", help="the store folder (default MEDDATAOS_STORE)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)

    if args.store:
        os.environ["MEDDATAOS_STORE"] = args.store

    root = args.case.expanduser().resolve()

    if not root.is_dir():
        print(f"verify: {root} is not a folder", file=sys.stderr)
        return 2

    if not store.db_path(root).is_file():
        print(f"verify: no saved answers for {root}", file=sys.stderr)
        return 2

    report = check(root, run_id=args.run, session_id=args.session)

    if args.run and not report.runs:
        print(f"verify: no run {args.run}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        _print(report)

    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
