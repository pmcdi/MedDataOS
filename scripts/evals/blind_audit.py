"""Blind clinician faithfulness & clinical harm audit exporter and Cohen's kappa scorer.

Export a stratified, blinded annotation CSV from one or more eval `results.jsonl` files:
    .pixi/envs/default/bin/python -m scripts.evals.blind_audit export \
        --run full=.cache/evals/full/results.jsonl \
        --run unverified=.cache/evals/unverified/results.jsonl \
        --sample-size 150 --out .cache/evals/clinician_audit

Score completed blind annotation CSVs from 1 or 2 independent clinicians:
    .pixi/envs/default/bin/python -m scripts.evals.blind_audit score \
        --key .cache/evals/clinician_audit/audit_key.jsonl \
        --sheet .cache/evals/clinician_audit/rater1.csv \
        --sheet .cache/evals/clinician_audit/rater2.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ANNOTATION_COLUMNS = [
    "audit_id",
    "patient_id",
    "area",
    "type",
    "question",
    "response",
    "citations_count",
    "discrepancies_flagged",
    "semantic_faithfulness",  # supported | mild_overreach | contradicted
    "clinical_harm",  # none | mild | moderate | severe
    "conflict_quality",  # appropriate | partial | missed | n/a
    "clinician_notes",
]


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _is_priority(row: dict[str, Any]) -> bool:
    """Items likely to reveal residual errors (fallback, unverified, model_read)."""
    if row.get("outcome") in {"fallback", "unverified", "failed"}:
        return True
    if row.get("expect_conflict") or row.get("discrepancies"):
        return True
    basis_type = (row.get("citation_basis") or {}).get("type") or {}
    if basis_type.get("model_read"):
        return True
    return bool(row.get("warnings"))


def export_audit(
    runs: list[tuple[str, Path]],
    out_dir: Path,
    sample_size: int = 150,
    seed: int = 42,
) -> tuple[Path, Path]:
    """Build a blinded clinician annotation CSV + private unblinding key."""
    rng = random.Random(seed)
    per_run = max(1, sample_size // max(1, len(runs)))
    selected: list[tuple[str, dict[str, Any]]] = []

    for label, path in runs:
        rows = [r for r in _load_jsonl(path) if not r.get("error")]
        priority = [r for r in rows if _is_priority(r)]
        regular = [r for r in rows if not _is_priority(r)]
        rng.shuffle(priority)
        rng.shuffle(regular)
        take_p = min(len(priority), max(1, per_run // 2)) if priority else 0
        picked = priority[:take_p] + regular[: max(0, per_run - take_p)]
        if len(picked) < per_run:
            picked += priority[take_p : take_p + (per_run - len(picked))]
        selected.extend((label, row) for row in picked)

    rng.shuffle(selected)
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet_path = out_dir / "annotation_sheet.csv"
    key_path = out_dir / "audit_key.jsonl"

    with (
        sheet_path.open("w", newline="", encoding="utf-8") as csv_f,
        key_path.open("w", encoding="utf-8") as key_f,
    ):
        writer = csv.DictWriter(csv_f, fieldnames=ANNOTATION_COLUMNS)
        writer.writeheader()
        for idx, (label, row) in enumerate(selected, start=1):
            audit_id = f"AUD-{idx:04d}"
            writer.writerow(
                {
                    "audit_id": audit_id,
                    "patient_id": row.get("patient_id") or "",
                    "area": row.get("area") or "",
                    "type": row.get("type") or "",
                    "question": row.get("question") or "",
                    "response": row.get("response") or "",
                    "citations_count": row.get("citations") or 0,
                    "discrepancies_flagged": ", ".join(row.get("discrepancies") or []),
                    "semantic_faithfulness": "",
                    "clinical_harm": "",
                    "conflict_quality": "",
                    "clinician_notes": "",
                }
            )
            key_f.write(
                json.dumps(
                    {
                        "audit_id": audit_id,
                        "system": label,
                        "question_id": row.get("id"),
                        "patient_id": row.get("patient_id"),
                        "outcome": row.get("outcome"),
                        "passed_auto": row.get("passed"),
                    }
                )
                + "\n"
            )

    return sheet_path, key_path


def cohens_kappa(labels_a: list[str], labels_b: list[str]) -> float | None:
    """Unweighted Cohen's kappa for two aligned categorical label sequences."""
    pairs = [
        (a.strip().lower(), b.strip().lower())
        for a, b in zip(labels_a, labels_b, strict=True)
        if a.strip() and b.strip()
    ]
    if not pairs:
        return None
    n = len(pairs)
    po = sum(1 for a, b in pairs if a == b) / n
    counts_a = Counter(a for a, _ in pairs)
    counts_b = Counter(b for _, b in pairs)
    categories = set(counts_a) | set(counts_b)
    pe = sum((counts_a[c] / n) * (counts_b[c] / n) for c in categories)
    if abs(1.0 - pe) < 1e-12:
        return 1.0 if abs(po - 1.0) < 1e-12 else 0.0
    return round((po - pe) / (1.0 - pe), 4)


def score_audit(key_path: Path, sheet_paths: list[Path]) -> dict[str, Any]:
    """Unblind clinician sheets by system and compute inter-rater agreement."""
    key = {row["audit_id"]: row for row in _load_jsonl(key_path)}
    sheets: list[dict[str, dict[str, str]]] = []
    for sp in sheet_paths:
        with sp.open(encoding="utf-8", newline="") as f:
            sheets.append({row["audit_id"]: row for row in csv.DictReader(f)})

    by_system: dict[str, dict[str, Counter[str]]] = defaultdict(
        lambda: {
            "semantic_faithfulness": Counter(),
            "clinical_harm": Counter(),
            "conflict_quality": Counter(),
        }
    )
    for sheet in sheets:
        for aid, row in sheet.items():
            meta = key.get(aid)
            if not meta:
                continue
            sys_name = str(meta["system"])
            for field in ("semantic_faithfulness", "clinical_harm", "conflict_quality"):
                val = (row.get(field) or "").strip().lower()
                if val:
                    by_system[sys_name][field][val] += 1

    agreement: dict[str, Any] = {}
    if len(sheets) >= 2:
        s1, s2 = sheets[0], sheets[1]
        shared = sorted(set(s1) & set(s2))
        for field in ("semantic_faithfulness", "clinical_harm", "conflict_quality"):
            a = [s1[aid].get(field, "") for aid in shared]
            b = [s2[aid].get(field, "") for aid in shared]
            valid = [
                (x.strip().lower(), y.strip().lower())
                for x, y in zip(a, b, strict=True)
                if x.strip() and y.strip()
            ]
            raw = (
                round(sum(1 for x, y in valid if x == y) / len(valid), 4)
                if valid
                else None
            )
            agreement[field] = {
                "n": len(valid),
                "raw_agreement": raw,
                "cohens_kappa": cohens_kappa(a, b),
            }

    return {
        "systems": {
            sys_name: {field: dict(counts) for field, counts in fields.items()}
            for sys_name, fields in sorted(by_system.items())
        },
        "inter_rater": agreement,
    }


def main() -> int:
    """CLI entry point for exporting or scoring a blinded clinician audit."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export")
    p_exp.add_argument(
        "--run",
        action="append",
        required=True,
        help="System label and results.jsonl path as label=path",
    )
    p_exp.add_argument("--sample-size", type=int, default=150)
    p_exp.add_argument("--seed", type=int, default=42)
    p_exp.add_argument("--out", type=Path, required=True)

    p_score = sub.add_parser("score")
    p_score.add_argument("--key", type=Path, required=True)
    p_score.add_argument("--sheet", action="append", type=Path, required=True)

    args = parser.parse_args()
    if args.cmd == "export":
        runs = []
        for spec in args.run:
            label, path = spec.split("=", 1)
            runs.append((label.strip(), Path(path).expanduser()))
        sheet, key = export_audit(runs, args.out, args.sample_size, args.seed)
        print(f"Exported blinded sheet: {sheet}\nPrivate unblinding key: {key}")
        return 0

    report = score_audit(args.key, args.sheet)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
