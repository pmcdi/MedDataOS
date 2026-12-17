"""Smoke-test every curated benchmark folder through meddataos.core.datactrl.Case.

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.verify_cases
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from meddataos.core.datactrl import Case


def verify_root(root: Path, cohorts: list[str] | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {"cohorts": {}, "totals": {"cases": 0, "ok": 0, "failed": 0}}
    target_cohorts = cohorts or [
        d.name for d in sorted(root.iterdir()) if d.is_dir() and not d.name.startswith("_")
    ]

    for cohort in target_cohorts:
        cdir = root / cohort
        if not cdir.is_dir():
            continue
        entries = []
        for case_dir in sorted(
            p for p in cdir.iterdir() if p.is_dir() and not p.name.startswith(".")
        ):
            report["totals"]["cases"] += 1
            try:
                case = Case(case_dir)
                inv = case.discover()
                by_mod: dict[str, int] = {}
                for res in inv.resources:
                    key = str(res.modality.value if hasattr(res.modality, "value") else res.modality)
                    by_mod[key] = by_mod.get(key, 0) + 1
                unknown = getattr(inv, "unknown", None) or getattr(inv, "unknown_files", ())
                entries.append(
                    {
                        "case_id": case_dir.name,
                        "ok": True,
                        "resources": by_mod,
                        "unknown": len(unknown),
                    }
                )
                report["totals"]["ok"] += 1
            except Exception as exc:  # noqa: BLE001
                entries.append({"case_id": case_dir.name, "ok": False, "error": str(exc)})
                report["totals"]["failed"] += 1
        report["cohorts"][cohort] = entries
        ok_n = sum(1 for e in entries if e["ok"])
        print(f"  {cohort:14s}: {ok_n}/{len(entries)} cases cleanly ingested by datactrl")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/benchmark"))
    parser.add_argument("--cohorts", default="", help="Comma-separated cohort names")
    args = parser.parse_args()

    cohorts = [c.strip() for c in args.cohorts.split(",") if c.strip()] or None
    report = verify_root(args.root, cohorts)
    out_path = args.root / "datactrl_verification.json"
    out_path.write_text(json.dumps(report, indent=2))
    print(f"\nVerified {report['totals']['ok']}/{report['totals']['cases']} cases -> {out_path}")
    return 0 if report["totals"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
