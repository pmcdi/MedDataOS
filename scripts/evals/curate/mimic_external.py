r"""Curate clinician-verified PhysioNet MIMIC QA benchmarks: EHRNoteQA and ArchEHR-QA.

Both datasets are credentialed PhysioNet benchmarks. Open each DOI page in your
browser, sign its Data Use Agreement, and download the files (ZIP or the exact
``wget`` command listed at the bottom of the PhysioNet Files section) into:

  1. EHRNoteQA  (https://doi.org/10.13026/acga-ht95)
       -> data/raw_physionet/ehrnoteqa/   (contains EHRNoteQA.jsonl)
     (Reuses your already-downloaded data/raw_physionet/note/discharge.csv.gz)

  2. ArchEHR-QA (https://doi.org/10.13026/zzax-sy62)
       -> data/raw_physionet/archehr_qa/  (contains dev/ and/or test/ XML + *_key.json)

Then curate MedDataOS case folders + run-ready benchmark question JSONs:

  .pixi/envs/default/bin/python -m scripts.evals.curate.mimic_external \
      --ehrnoteqa --count 150
  .pixi/envs/default/bin/python -m scripts.evals.curate.mimic_external --archehr
  .pixi/envs/default/bin/python -m scripts.evals.curate.mimic_external --all
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import random
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

RAW_DEFAULT = Path("data/raw_physionet")
OUT_DEFAULT = Path("data/benchmark")
QUESTIONS_OUT_DEFAULT = Path("data/benchmark/questions")

EHRNOTEQA_PHYSIONET_URL = "https://doi.org/10.13026/acga-ht95"
ARCHEHR_PHYSIONET_URL = "https://doi.org/10.13026/zzax-sy62"

_LETTERS = ("A", "B", "C", "D", "E")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_first(root: Path, patterns: tuple[str, ...]) -> Path | None:
    """Return the first matching file under ``root`` (or ``root`` itself if a file)."""
    if root.is_file():
        return root
    if not root.exists():
        return None
    for pat in patterns:
        matches = sorted(root.rglob(pat))
        if matches:
            return matches[0]
    return None


def _open_maybe_gzip(path: Path):
    if path.suffix.lower() == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="")
    return path.open("r", encoding="utf-8", errors="replace", newline="")


def _safe_date(raw: object) -> str:
    text = str(raw or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else "undated"


def _mcq_expect(letter: str, option_text: str) -> list[list[str]]:
    """Build robust scoring alternatives for a 5-way MCQ question."""
    low = letter.strip().lower()
    alts: list[str] = [
        f"re:\\boption\\s+{low}\\b",
        f"re:\\bchoice\\s+{low}\\b",
        f"re:\\b{low}\\)",
        (
            f"re:(?:^|\\banswer\\s*(?:is|:)?\\s*)"
            f"\\*{{0,2}}{low}\\*{{0,2}}(?:\\b|\\.|\\))"
        ),
    ]
    cleaned = option_text.strip()
    if cleaned and len(cleaned) >= 4:
        alts.insert(0, cleaned.lower())
    return [alts]


def _format_mcq_prompt(
    question: str, options: dict[str, str], source_desc: str
) -> str:
    lines = [question.strip(), "Choose the single best option from:"]
    for letter in _LETTERS:
        if letter in options:
            lines.append(f"  {letter}) {options[letter]}")
    lines.append(f"State the option letter and answer, grounded in the {source_desc}.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 1. EHRNoteQA (MIMIC-IV multi-admission discharge summaries, clinician-verified)
# ---------------------------------------------------------------------------


def load_ehrnoteqa_records(raw_path: Path) -> list[dict[str, Any]]:
    """Load EHRNoteQA records from JSONL (or JSON list) under ``raw_path``."""
    jsonl = _find_first(
        raw_path, ("EHRNoteQA.jsonl", "*ehrnoteqa*.jsonl", "*.jsonl", "*.json")
    )
    if jsonl is None:
        raise FileNotFoundError(
            f"Could not find EHRNoteQA.jsonl under {raw_path}.\n"
            f"Sign the DUA and download from PhysioNet ({EHRNOTEQA_PHYSIONET_URL}) "
            f"into {raw_path}/ (ZIP or the exact wget command on the Files section)."
        )

    text = jsonl.read_text(encoding="utf-8").strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [r for r in rows if isinstance(r, dict)]


def _stratified_sample_ehrnoteqa(
    records: list[dict[str, Any]], count: int, seed: int
) -> list[dict[str, Any]]:
    """Stratified sample balancing category, num_notes, and clinician."""
    if count <= 0 or count >= len(records):
        return list(records)

    rng = random.Random(seed)
    buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        key = (
            str(rec.get("category") or "unknown"),
            str(rec.get("num_notes") or "1"),
            str(rec.get("clinician") or "unknown"),
        )
        buckets[key].append(rec)

    for b in buckets.values():
        rng.shuffle(b)

    # Prefer multi-note level2 records first so longitudinal synthesis is well covered
    ordered_keys = sorted(
        buckets.keys(),
        key=lambda k: (
            k[0].lower() != "level2",
            -(int(k[1]) if k[1].isdigit() else 0),
            k,
        ),
    )
    selected: list[dict[str, Any]] = []
    idx = 0
    while len(selected) < count and any(buckets.values()):
        k = ordered_keys[idx % len(ordered_keys)]
        if buckets[k]:
            selected.append(buckets[k].pop(0))
        idx += 1
    return selected


def _load_admission_dates(
    admissions_path: Path | None,
) -> dict[str, tuple[str, str]]:
    """Map hadm_id -> (admittime_date, dischtime_date) when admissions exists."""
    if admissions_path is None or not admissions_path.exists():
        return {}
    mapping: dict[str, tuple[str, str]] = {}
    with _open_maybe_gzip(admissions_path) as handle:
        for row in csv.DictReader(handle):
            hadm = str(row.get("hadm_id") or "").strip()
            if hadm:
                mapping[hadm] = (
                    _safe_date(row.get("admittime")),
                    _safe_date(row.get("dischtime")),
                )
    return mapping


def _stream_discharge_notes(
    discharge_path: Path, target_subjects: set[str]
) -> dict[str, list[dict[str, str]]]:
    """Stream MIMIC-IV-Note discharge.csv(.gz) once and keep only target subject_ids."""
    by_subject: dict[str, list[dict[str, str]]] = defaultdict(list)
    with _open_maybe_gzip(discharge_path) as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            sid = str(row.get("subject_id") or "").strip()
            if sid in target_subjects:
                by_subject[sid].append(
                    {
                        "note_id": str(row.get("note_id") or "").strip(),
                        "hadm_id": str(row.get("hadm_id") or "").strip(),
                        "note_seq": str(row.get("note_seq") or "").strip(),
                        "charttime": str(row.get("charttime") or "").strip(),
                        "storetime": str(row.get("storetime") or "").strip(),
                        "text": str(row.get("text") or ""),
                    }
                )
    return by_subject


def curate_ehrnoteqa(
    raw_ehrnoteqa: Path,
    raw_physionet: Path,
    out_dir: Path,
    questions_out: Path,
    *,
    count: int = 0,
    seed: int = 42,
) -> tuple[Path, Path]:
    """Assemble per-patient MedDataOS case folders and questions for EHRNoteQA."""
    records = load_ehrnoteqa_records(raw_ehrnoteqa)
    selected = _stratified_sample_ehrnoteqa(records, count=count, seed=seed)

    discharge_path = _find_first(
        raw_physionet, ("discharge.csv.gz", "discharge.csv")
    )
    if discharge_path is None:
        raise FileNotFoundError(
            f"Could not find MIMIC-IV-Note discharge.csv(.gz) under {raw_physionet}."
        )
    admissions_path = _find_first(
        raw_physionet, ("admissions.csv.gz", "admissions.csv")
    )
    admit_dates = _load_admission_dates(admissions_path)

    target_subjects = {str(r.get("patient_id") or "").strip() for r in selected}
    target_subjects.discard("")
    print(
        f"[ehrnoteqa] streaming {discharge_path} for {len(target_subjects)} patients..."
    )
    notes_by_subject = _stream_discharge_notes(discharge_path, target_subjects)

    out_dir.mkdir(parents=True, exist_ok=True)
    questions_out.parent.mkdir(parents=True, exist_ok=True)

    questions: list[dict[str, Any]] = []
    manifest: list[dict[str, Any]] = []
    missing_subjects: list[str] = []

    for idx, rec in enumerate(selected, start=1):
        sid = str(rec.get("patient_id") or "").strip()
        if not sid:
            continue
        notes = notes_by_subject.get(sid) or []
        if not notes:
            missing_subjects.append(sid)
            continue

        # Sort chronologically by charttime/storetime/note_seq
        def _note_sort_key(n: dict[str, str]) -> tuple[str, int, str]:
            seq = int(n["note_seq"]) if n["note_seq"].isdigit() else 0
            return (
                n["charttime"] or n["storetime"] or "9999-99-99",
                seq,
                n["note_id"],
            )

        notes_sorted = sorted(notes, key=_note_sort_key)
        expected_num = rec.get("num_notes")
        if isinstance(expected_num, int) and expected_num > 0:
            # EHRNoteQA uses the first num_notes chronological discharge notes (1..3)
            notes_sorted = notes_sorted[:expected_num]

        pid = f"ENQA-{sid}"
        case_dir = out_dir / pid
        notes_dir = case_dir / "Notes"
        notes_dir.mkdir(parents=True, exist_ok=True)

        written_files: list[str] = []
        for n_idx, note in enumerate(notes_sorted, start=1):
            hadm = note["hadm_id"] or f"adm{n_idx}"
            admit_d, disch_d = admit_dates.get(hadm, ("undated", "undated"))
            date_tag = _safe_date(note["charttime"] or note["storetime"])
            if date_tag == "undated":
                date_tag = disch_d if disch_d != "undated" else admit_d
            fname = f"{date_tag}_discharge_{n_idx:02d}_hadm{hadm}.txt"
            header = (
                f"DISCHARGE SUMMARY\n"
                f"Subject ID: {sid}\n"
                f"Admission ID: {hadm}\n"
                f"Date: {date_tag}\n"
                + (
                    f"Admission Period: {admit_d} to {disch_d}\n"
                    if admit_d != "undated" or disch_d != "undated"
                    else ""
                )
                + f"Note ID: {note['note_id']}\n"
                + "-" * 60
                + "\n"
            )
            (notes_dir / fname).write_text(header + note["text"], encoding="utf-8")
            written_files.append(fname)

        options: dict[str, str] = {}
        for letter in _LETTERS:
            val = rec.get(f"choice_{letter}")
            if val is not None and str(val).strip():
                options[letter] = str(val).strip()

        raw_answer = str(rec.get("answer") or "").strip().upper()
        # Handle "A", "choice_A", or full option text
        if raw_answer.startswith("CHOICE_"):
            raw_answer = raw_answer.removeprefix("CHOICE_")
        if raw_answer not in options and raw_answer:
            for letter, opt_txt in options.items():
                if opt_txt.strip().upper() == raw_answer:
                    raw_answer = letter
                    break

        correct_text = options.get(raw_answer, "")
        category = str(rec.get("category") or "unknown")
        tier = "T4" if len(written_files) > 1 or category.lower() == "level2" else "T1"
        q_text = str(rec.get("question") or "").strip()

        questions.append(
            {
                "id": f"ehrnoteqa-{sid}-q{idx:03d}",
                "patient_id": pid,
                "area": "ehrnoteqa",
                "benchmark": "EHRNoteQA",
                "tier": tier,
                "type": "ehrnoteqa-external",
                "category": category,
                "num_notes": len(written_files),
                "clinician": rec.get("clinician"),
                "question": _format_mcq_prompt(
                    q_text, options, "patient's discharge summaries"
                ),
                "raw_question": q_text,
                "options": options,
                "correct_letter": raw_answer,
                "correct": correct_text,
                "expect": _mcq_expect(raw_answer, correct_text) if raw_answer else [],
                "why": (
                    f"EHRNoteQA ({category}, {len(written_files)} notes, "
                    f"clinician={rec.get('clinician')}): "
                    f"correct={raw_answer}) '{correct_text}'."
                ),
            }
        )
        manifest.append(
            {
                "patient_id": pid,
                "subject_id": sid,
                "category": category,
                "num_notes": len(written_files),
                "clinician": rec.get("clinician"),
                "note_files": written_files,
            }
        )

    questions_out.write_text(json.dumps(questions, indent=2), encoding="utf-8")
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "benchmark": "EHRNoteQA",
                "total_records_loaded": len(records),
                "selected": len(selected),
                "curated_questions": len(questions),
                "missing_subjects": missing_subjects,
                "seed": seed,
                "cases": manifest,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"[ehrnoteqa] curated {len(questions)} clinician-verified questions -> "
        f"{out_dir} & {questions_out}"
    )
    if missing_subjects:
        print(
            f"[ehrnoteqa] warning: {len(missing_subjects)} subject_ids not found in "
            f"{discharge_path.name}"
        )
    return out_dir, questions_out


# ---------------------------------------------------------------------------
# 2. ArchEHR-QA (clinician-annotated sentence-level evidence + reference answers)
# ---------------------------------------------------------------------------


def _discover_archehr_splits(
    raw_dir: Path, splits: tuple[str, ...] = ("dev", "test", "test-2026")
) -> list[tuple[str, Path, Path | None]]:
    """Find (split_name, xml_path, key_json_path) pairs under ``raw_dir``."""
    found: list[tuple[str, Path, Path | None]] = []
    if not raw_dir.exists():
        return found

    xml_files = sorted(raw_dir.rglob("archehr-qa*.xml"))
    if not xml_files:
        xml_files = sorted(raw_dir.rglob("*.xml"))

    known_splits = ("test-2026", "dev", "test", "train")
    for xml_path in xml_files:
        # Infer split from parent folder name (dev / test / test-2026 / train)
        parent_low = xml_path.parent.name.lower()
        stem_low = xml_path.stem.lower()
        split = next(
            (s for s in known_splits if s == parent_low or s in stem_low),
            "all",
        )
        if splits and split != "all" and split not in splits:
            continue

        # Look for matching *_key.json in the same directory
        key_candidates = [
            xml_path.with_name("archehr-qa_key.json"),
            xml_path.with_name(f"{xml_path.stem}_key.json"),
            *sorted(xml_path.parent.glob("*key*.json")),
        ]
        key_path = next((p for p in key_candidates if p.is_file()), None)
        found.append((split, xml_path, key_path))

    return found


def _parse_archehr_keys(key_path: Path | None) -> dict[str, dict[str, Any]]:
    """Map case_id -> key payload (clinician_answer + sentence relevance list)."""
    if key_path is None or not key_path.is_file():
        return {}
    raw = json.loads(key_path.read_text(encoding="utf-8"))
    items = raw if isinstance(raw, list) else raw.get("cases") or raw.get("data") or []
    by_case: dict[str, dict[str, Any]] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("case_id") or entry.get("id") or "").strip()
        if cid:
            by_case[cid] = entry
    return by_case


def _normalize_relevance(raw: object) -> str:
    text = str(raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    if text in {"essential", "1", "2"} and text != "1":
        return "essential"
    if "essential" in text:
        return "essential"
    if "supplement" in text:
        return "supplementary"
    if "not" in text or text in {"irrelevant", "none", "0", ""}:
        return "not-relevant"
    return text


def curate_archehr_qa(
    raw_archehr: Path,
    out_dir: Path,
    questions_out: Path,
    *,
    splits: tuple[str, ...] = ("dev", "test", "test-2026"),
    include_narrative: bool = False,
) -> tuple[Path, Path]:
    """Assemble MedDataOS case folders and annotated questions for ArchEHR-QA."""
    discovered = _discover_archehr_splits(raw_archehr, splits=splits)
    if not discovered:
        raise FileNotFoundError(
            f"Could not find archehr-qa.xml under {raw_archehr}.\n"
            f"Sign the DUA and download from PhysioNet ({ARCHEHR_PHYSIONET_URL}) "
            f"into {raw_archehr}/ (ZIP or the exact wget command on the Files section)."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    questions_out.parent.mkdir(parents=True, exist_ok=True)

    questions: list[dict[str, Any]] = []
    manifest: list[dict[str, Any]] = []

    for split_name, xml_path, key_path in discovered:
        keys_by_case = _parse_archehr_keys(key_path)
        root = ET.parse(xml_path).getroot()
        cases = root.findall(".//case")

        for case_el in cases:
            cid = str(case_el.attrib.get("id") or "").strip()
            if not cid:
                continue

            def _child_text(parent: ET.Element, tag: str) -> str:
                child = parent.find(tag)
                return "".join(child.itertext()).strip() if child is not None else ""

            clinician_q = _child_text(case_el, "clinician_question")
            patient_q = _child_text(case_el, "patient_question")
            patient_narr = _child_text(case_el, "patient_narrative")
            specialty = _child_text(case_el, "clinical_specialty")

            base_q = clinician_q or patient_q or patient_narr
            if not base_q:
                continue

            # Assemble clinical_note.txt with exact char offsets (zero label leakage)
            note_el = case_el.find("note_excerpt_sentences")
            if note_el is None:
                note_el = case_el.find("clinical_note")
            sent_els = note_el.findall("sentence") if note_el is not None else []
            if not sent_els:
                continue

            key_entry = keys_by_case.get(cid) or {}
            rel_by_sid: dict[str, str] = {}
            for ans in key_entry.get("answers") or key_entry.get("sentences") or []:
                if isinstance(ans, dict):
                    sid = str(ans.get("sentence_id") or ans.get("id") or "").strip()
                    if sid:
                        rel_by_sid[sid] = _normalize_relevance(ans.get("relevance"))

            parts: list[str] = []
            sentence_records: list[dict[str, Any]] = []
            cursor = 0
            for s_idx, s_el in enumerate(sent_els, start=1):
                sid = str(s_el.attrib.get("id") or s_idx).strip()
                stext = " ".join("".join(s_el.itertext()).split())
                if not stext:
                    continue
                if parts:
                    parts.append("\n")
                    cursor += 1
                start = cursor
                parts.append(stext)
                cursor += len(stext)
                end = cursor
                sentence_records.append(
                    {
                        "id": sid,
                        "text": stext,
                        "start": start,
                        "end": end,
                        "relevance": rel_by_sid.get(sid, "unknown"),
                    }
                )

            if not sentence_records:
                continue

            note_text = "".join(parts) + "\n"
            pid = (
                f"ARCH-{split_name}-{cid}"
                if split_name not in {"all", "dev"}
                else f"ARCH-{cid}"
            )
            case_dir = out_dir / pid
            notes_dir = case_dir / "Notes"
            notes_dir.mkdir(parents=True, exist_ok=True)
            (notes_dir / "clinical_note.txt").write_text(note_text, encoding="utf-8")

            essential = [s for s in sentence_records if s["relevance"] == "essential"]
            supplementary = [
                s for s in sentence_records if s["relevance"] == "supplementary"
            ]

            prompt = base_q
            if include_narrative and patient_narr and patient_narr != base_q:
                prompt = (
                    f"Patient context: {patient_narr}\n\n"
                    f"Clinical question: {base_q}"
                )

            clinician_ans = str(
                key_entry.get("clinician_answer")
                or key_entry.get("answer")
                or ""
            ).strip()
            clinician_ans_plain = str(
                key_entry.get("clinician_answer_without_citations") or ""
            ).strip()

            q_item: dict[str, Any] = {
                "id": f"archehr-{split_name}-{cid}",
                "patient_id": pid,
                "area": "archehr_qa",
                "benchmark": "ArchEHR-QA",
                "split": split_name,
                "clinical_specialty": specialty or None,
                "tier": "T1",
                "type": "archehr-evidence",
                "question": prompt,
                "clinician_question": clinician_q,
                "patient_narrative": patient_narr,
                "reference_answer": clinician_ans,
                "reference_answer_plain": clinician_ans_plain or None,
                "expect": [],
                "why": (
                    f"ArchEHR-QA ({split_name}, case {cid}): "
                    f"{len(essential)} essential, {len(supplementary)} supplementary "
                    f"clinician-annotated evidence sentences."
                ),
            }
            if essential or supplementary:
                q_item["expect_evidence"] = {
                    "essential": essential,
                    "supplementary": supplementary,
                    "sentences": sentence_records,
                }

            questions.append(q_item)
            manifest.append(
                {
                    "patient_id": pid,
                    "case_id": cid,
                    "split": split_name,
                    "sentence_count": len(sentence_records),
                    "essential_count": len(essential),
                    "supplementary_count": len(supplementary),
                    "has_key": bool(key_entry),
                }
            )

    questions_out.write_text(json.dumps(questions, indent=2), encoding="utf-8")
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "benchmark": "ArchEHR-QA",
                "splits": sorted({m["split"] for m in manifest}),
                "total_cases": len(manifest),
                "annotated_cases": sum(1 for m in manifest if m["has_key"]),
                "cases": manifest,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"[archehr-qa] curated {len(questions)} clinician-annotated cases -> "
        f"{out_dir} & {questions_out}"
    )
    return out_dir, questions_out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    """CLI entrypoint for EHRNoteQA and ArchEHR-QA curation."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--all", action="store_true", help="Curate both benchmarks")
    parser.add_argument("--ehrnoteqa", action="store_true", help="Curate EHRNoteQA")
    parser.add_argument("--archehr", action="store_true", help="Curate ArchEHR-QA")
    parser.add_argument(
        "--raw-physionet",
        type=Path,
        default=RAW_DEFAULT,
        help="Root containing note/discharge.csv.gz and hosp/admissions.csv.gz",
    )
    parser.add_argument(
        "--raw-ehrnoteqa",
        type=Path,
        default=RAW_DEFAULT / "ehrnoteqa",
        help="Folder or file containing EHRNoteQA.jsonl",
    )
    parser.add_argument(
        "--raw-archehr",
        type=Path,
        default=RAW_DEFAULT / "archehr_qa",
        help="Folder containing ArchEHR-QA XML and *_key.json files",
    )
    parser.add_argument(
        "--out-root",
        type=Path,
        default=OUT_DEFAULT,
        help="Benchmark root folder for curated patient folders",
    )
    parser.add_argument(
        "--questions-dir",
        type=Path,
        default=QUESTIONS_OUT_DEFAULT,
        help="Folder for generated question JSON files",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=0,
        help="Optional stratified sample size for EHRNoteQA (0 = all records)",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--splits",
        default="dev,test,test-2026",
        help="Comma-separated ArchEHR-QA splits (default: dev,test,test-2026)",
    )
    parser.add_argument(
        "--include-narrative",
        action="store_true",
        help="Prepend patient_narrative to ArchEHR-QA prompts",
    )
    args = parser.parse_args()

    do_enqa = args.all or args.ehrnoteqa or (not args.ehrnoteqa and not args.archehr)
    do_arch = args.all or args.archehr or (not args.ehrnoteqa and not args.archehr)

    if do_enqa:
        curate_ehrnoteqa(
            raw_ehrnoteqa=args.raw_ehrnoteqa,
            raw_physionet=args.raw_physionet,
            out_dir=args.out_root / "ehrnoteqa",
            questions_out=args.questions_dir / "ehrnoteqa.json",
            count=args.count,
            seed=args.seed,
        )

    if do_arch:
        splits = tuple(s.strip().lower() for s in args.splits.split(",") if s.strip())
        curate_archehr_qa(
            raw_archehr=args.raw_archehr,
            out_dir=args.out_root / "archehr_qa",
            questions_out=args.questions_dir / "archehr_qa.json",
            splits=splits,
            include_narrative=args.include_narrative,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
