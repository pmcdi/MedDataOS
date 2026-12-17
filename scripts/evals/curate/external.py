"""Curate external benchmark anchors (LongHealth + MedCalc-Bench) as local MedDataOS case folders.

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.external --all
    .pixi/envs/default/bin/python -m scripts.evals.curate.external --longhealth
    .pixi/envs/default/bin/python -m scripts.evals.curate.external --medcalc --medcalc-count 150
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

LONGHEALTH_URL = (
    "https://raw.githubusercontent.com/kbressem/LongHealth/main/data/benchmark_v5.json"
)
MEDCALC_CANDIDATE_URLS = [
    "https://huggingface.co/datasets/ncbi/MedCalc-Bench-v1.2/resolve/main/test_data.csv",
    "https://raw.githubusercontent.com/ncbi-nlp/MedCalc-Bench/main/dataset/test_data.csv",
    "https://huggingface.co/datasets/nsk7153/MedCalc-Bench-Verified/resolve/main/test_data.csv",
]

RAW_CACHE = Path("data/benchmark/_raw/external")


def download_bytes(client: httpx.Client, url: str) -> bytes:
    resp = client.get(url, timeout=180.0, follow_redirects=True)
    resp.raise_for_status()
    return resp.content


def curate_longhealth(client: httpx.Client, out_dir: Path) -> None:
    RAW_CACHE.mkdir(parents=True, exist_ok=True)
    cache = RAW_CACHE / "longhealth_v5.json"
    if cache.exists():
        raw = json.loads(cache.read_text())
    else:
        print(f"[longhealth] downloading {LONGHEALTH_URL}")
        content = download_bytes(client, LONGHEALTH_URL)
        cache.write_bytes(content)
        raw = json.loads(content.decode("utf-8"))

    out_dir.mkdir(parents=True, exist_ok=True)
    questions: list[dict[str, Any]] = []
    manifest: list[dict[str, Any]] = []

    for patient_key, pdata in sorted(raw.items()):
        pid = f"LH-{patient_key}"
        case_dir = out_dir / pid
        notes_dir = case_dir / "Notes"
        notes_dir.mkdir(parents=True, exist_ok=True)

        texts = pdata.get("texts") or {}
        for idx, (doc_key, body) in enumerate(sorted(texts.items()), start=1):
            fname = f"{idx:02d}_{doc_key}.txt"
            (notes_dir / fname).write_text(str(body))

        p_questions = pdata.get("questions") or []
        for q_idx, q in enumerate(p_questions, start=1):
            options = {
                letter: q.get(f"answer_{letter.lower()}")
                for letter in ("A", "B", "C", "D", "E")
                if q.get(f"answer_{letter.lower()}") is not None
            }
            questions.append(
                {
                    "id": f"lh-{patient_key}-q{q_idx:02d}",
                    "patient_id": pid,
                    "benchmark": "LongHealth",
                    "diagnosis": pdata.get("diagnosis"),
                    "question": q.get("question"),
                    "options": options,
                    "correct": q.get("correct"),
                    "answer_location": q.get("answer_location"),
                }
            )

        manifest.append(
            {
                "patient_id": pid,
                "source_key": patient_key,
                "diagnosis": pdata.get("diagnosis"),
                "note_count": len(texts),
                "question_count": len(p_questions),
            }
        )

    (out_dir / "questions.json").write_text(json.dumps(questions, indent=2))
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(
        f"[longhealth] curated {len(manifest)} patients, {len(questions)} questions -> {out_dir}"
    )


def curate_medcalc(
    client: httpx.Client, out_dir: Path, count: int = 150, seed: int = 42
) -> None:
    RAW_CACHE.mkdir(parents=True, exist_ok=True)
    cache = RAW_CACHE / "medcalc_test.csv"
    if cache.exists():
        csv_text = cache.read_text(encoding="utf-8")
    else:
        csv_text = ""
        last_err: Exception | None = None
        for url in MEDCALC_CANDIDATE_URLS:
            try:
                print(f"[medcalc] trying {url}")
                content = download_bytes(client, url)
                decoded = content.decode("utf-8", errors="replace")
                if "Calculator Name" in decoded or "Patient Note" in decoded:
                    cache.write_bytes(content)
                    csv_text = decoded
                    break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                print(f"  failed: {exc}")
        if not csv_text:
            raise RuntimeError(f"Could not download MedCalc-Bench test_data.csv: {last_err}")

    rows = list(csv.DictReader(io.StringIO(csv_text)))
    print(f"[medcalc] loaded {len(rows)} test instances")

    # Stratified sampling across Calculator Name so all clinical calculators are represented
    rng = random.Random(seed)
    by_calc: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        calc = (row.get("Calculator Name") or "unknown").strip()
        by_calc[calc].append(row)

    for calc in by_calc:
        rng.shuffle(by_calc[calc])

    # Prioritize calculators overlapping MedDataOS's core clinical focus first, then round-robin all
    priority_terms = ("meld", "child-pugh", "fib-4", "bmi", "body mass", "cockcroft", "ckd-epi", "cha2ds2", "wells", "anion gap", "calcium")
    calc_names = sorted(
        by_calc.keys(),
        key=lambda name: (
            not any(t in name.lower() for t in priority_terms),
            name.lower(),
        ),
    )

    selected: list[dict[str, str]] = []
    idx = 0
    while len(selected) < min(count, len(rows)) and any(by_calc.values()):
        cname = calc_names[idx % len(calc_names)]
        if by_calc[cname]:
            selected.append(by_calc[cname].pop(0))
        idx += 1

    out_dir.mkdir(parents=True, exist_ok=True)
    questions: list[dict[str, Any]] = []
    calc_counts: dict[str, int] = defaultdict(int)

    for row in selected:
        row_num = (row.get("Row Number") or str(len(questions) + 1)).strip()
        pid = f"MC-{int(row_num):04d}" if row_num.isdigit() else f"MC-{row_num}"
        case_dir = out_dir / pid
        case_dir.mkdir(parents=True, exist_ok=True)
        # Keep ONLY the raw patient note (no ground-truth entity leakage!)
        (case_dir / "clinical_vignette.txt").write_text(row.get("Patient Note") or "")

        calc_name = (row.get("Calculator Name") or "").strip()
        calc_counts[calc_name] += 1
        questions.append(
            {
                "id": f"medcalc-{pid.lower()}",
                "patient_id": pid,
                "benchmark": "MedCalc-Bench",
                "calculator_id": row.get("Calculator ID"),
                "calculator_name": calc_name,
                "category": row.get("Category"),
                "output_type": row.get("Output Type"),
                "question": row.get("Question"),
                "ground_truth_answer": row.get("Ground Truth Answer"),
                "lower_limit": row.get("Lower Limit"),
                "upper_limit": row.get("Upper Limit"),
                "explanation": row.get("Ground Truth Explanation"),
            }
        )

    (out_dir / "questions.json").write_text(json.dumps(questions, indent=2))
    (out_dir / "manifest.json").write_text(
        json.dumps(
            {
                "total_selected": len(questions),
                "unique_calculators": len(calc_counts),
                "seed": seed,
                "calculator_distribution": dict(sorted(calc_counts.items())),
            },
            indent=2,
        )
    )
    print(
        f"[medcalc] curated {len(questions)} cases across {len(calc_counts)} calculators -> {out_dir}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--longhealth", action="store_true")
    parser.add_argument("--medcalc", action="store_true")
    parser.add_argument("--medcalc-count", type=int, default=150)
    parser.add_argument("--out-root", type=Path, default=Path("data/benchmark"))
    args = parser.parse_args()

    do_lh = args.all or args.longhealth or (not args.longhealth and not args.medcalc)
    do_mc = args.all or args.medcalc or (not args.longhealth and not args.medcalc)

    with httpx.Client(headers={"User-Agent": "MedDataOS-Benchmark-Curator/1.0"}) as client:
        if do_lh:
            curate_longhealth(client, args.out_root / "longhealth")
        if do_mc:
            curate_medcalc(client, args.out_root / "medcalc", count=args.medcalc_count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
