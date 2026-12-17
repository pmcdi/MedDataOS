"""Offline tests for EHRNoteQA and ArchEHR-QA curation and gold-evidence scoring."""

from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

from scripts.evals.curate.mimic_external import curate_archehr_qa, curate_ehrnoteqa
from scripts.evals.run import case_folder, score, summarise
from scripts.evals.scoring import check, evidence_alignment, parse_answer, verdict

from meddataos.core.datactrl import Case


def _write_gz_csv(
    path: Path, fieldnames: list[str], rows: list[dict[str, str]]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def test_curate_ehrnoteqa_and_score_mcq(tmp_path: Path) -> None:
    """Curate synthetic EHRNoteQA + MIMIC discharge summaries and score MCQ replies."""
    raw_physionet = tmp_path / "raw_physionet"
    raw_ehrnoteqa = raw_physionet / "ehrnoteqa"
    raw_ehrnoteqa.mkdir(parents=True)

    _write_gz_csv(
        raw_physionet / "note" / "discharge.csv.gz",
        [
            "note_id",
            "subject_id",
            "hadm_id",
            "note_seq",
            "charttime",
            "storetime",
            "text",
        ],
        [
            {
                "note_id": "1001-DS-2",
                "subject_id": "1001",
                "hadm_id": "2002",
                "note_seq": "2",
                "charttime": "2150-05-10 09:00:00",
                "storetime": "2150-05-10 10:00:00",
                "text": (
                    "Discharge Medications: Spironolactone 50 mg daily, "
                    "Furosemide 40 mg daily."
                ),
            },
            {
                "note_id": "1001-DS-1",
                "subject_id": "1001",
                "hadm_id": "2001",
                "note_seq": "1",
                "charttime": "2150-01-04 08:00:00",
                "storetime": "2150-01-04 09:00:00",
                "text": (
                    "History of Present Illness: Decompensated cirrhosis with ascites."
                ),
            },
            {
                "note_id": "9999-DS-1",
                "subject_id": "9999",
                "hadm_id": "9001",
                "note_seq": "1",
                "charttime": "2151-01-01 00:00:00",
                "storetime": "2151-01-01 01:00:00",
                "text": "Unrelated patient.",
            },
        ],
    )
    _write_gz_csv(
        raw_physionet / "hosp" / "admissions.csv.gz",
        ["subject_id", "hadm_id", "admittime", "dischtime"],
        [
            {
                "subject_id": "1001",
                "hadm_id": "2001",
                "admittime": "2150-01-01 00:00:00",
                "dischtime": "2150-01-04 08:00:00",
            },
            {
                "subject_id": "1001",
                "hadm_id": "2002",
                "admittime": "2150-05-05 00:00:00",
                "dischtime": "2150-05-10 09:00:00",
            },
        ],
    )

    records = [
        {
            "category": "Level2",
            "num_notes": 2,
            "patient_id": 1001,
            "clinician": "a",
            "question": (
                "Which diuretic regimen was prescribed at the second discharge?"
            ),
            "choice_A": "Hydrochlorothiazide monotherapy",
            "choice_B": "Spironolactone and Furosemide",
            "choice_C": "Metolazone only",
            "choice_D": "Bumetanide monotherapy",
            "choice_E": "No diuretics were prescribed",
            "answer": "B",
        }
    ]
    (raw_ehrnoteqa / "EHRNoteQA.jsonl").write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )

    bench_root = tmp_path / "benchmark"
    _, q_path = curate_ehrnoteqa(
        raw_ehrnoteqa=raw_ehrnoteqa,
        raw_physionet=raw_physionet,
        out_dir=bench_root / "ehrnoteqa",
        questions_out=bench_root / "questions" / "ehrnoteqa.json",
    )

    questions = json.loads(q_path.read_text(encoding="utf-8"))
    assert len(questions) == 1
    q = questions[0]
    assert q["patient_id"] == "ENQA-1001"
    assert q["area"] == "ehrnoteqa"
    assert q["tier"] == "T4"
    assert q["correct_letter"] == "B"
    assert "B) Spironolactone and Furosemide" in q["question"]

    folder = case_folder("ENQA-1001", bench_root)
    assert folder is not None
    inv = Case(folder).discover()
    assert len(inv.notes) == 2
    labels = sorted(ref.label for ref in inv.notes)
    assert labels[0].startswith("2150-01-04_discharge_01")
    assert labels[1].startswith("2150-05-10_discharge_02")

    ok_letter = parse_answer("The answer is Option B [cite:c1].")
    ok_text = parse_answer("The patient received Spironolactone and Furosemide.")
    wrong = parse_answer("The answer is Option A (Hydrochlorothiazide monotherapy).")
    assert verdict(q, check(q, ok_letter))
    assert verdict(q, check(q, ok_text))
    assert not verdict(q, check(q, wrong))


def test_curate_archehr_qa_and_gold_evidence_scoring(tmp_path: Path) -> None:
    """Curate synthetic ArchEHR-QA XML/key and score gold-sentence citations."""
    raw_arch = tmp_path / "raw_archehr" / "dev"
    raw_arch.mkdir(parents=True)

    s1 = (
        "He was transferred on 2125-01-20 for emergent repair of a ruptured "
        "thoracoabdominal aortic aneurysm."
    )
    s2 = (
        "He was immediately taken to the operating room for salvage "
        "endovascular repair."
    )
    s3 = "Past medical history includes mild osteoarthritis of the right knee."
    xml_text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<annotations>\n"
        '  <case id="5">\n'
        "    <patient_narrative>I had emergency surgery. Why?</patient_narrative>\n"
        "    <clinician_question>"
        "Why did they perform the emergency salvage repair on him?"
        "</clinician_question>\n"
        "    <clinical_note>\n"
        f'      <sentence id="1">{s1}</sentence>\n'
        f'      <sentence id="2">{s2}</sentence>\n'
        f'      <sentence id="3">{s3}</sentence>\n'
        "    </clinical_note>\n"
        "  </case>\n"
        "</annotations>\n"
    )
    (raw_arch / "archehr-qa.xml").write_text(xml_text, encoding="utf-8")

    key_data = [
        {
            "case_id": "5",
            "clinician_answer": (
                "Emergency repair was performed for a ruptured "
                "thoracoabdominal aortic aneurysm [1, 2]."
            ),
            "answers": [
                {"sentence_id": "1", "relevance": "essential"},
                {"sentence_id": "2", "relevance": "supplementary"},
                {"sentence_id": "3", "relevance": "not-relevant"},
            ],
        }
    ]
    (raw_arch / "archehr-qa_key.json").write_text(
        json.dumps(key_data, indent=2), encoding="utf-8"
    )

    bench_root = tmp_path / "benchmark"
    _, q_path = curate_archehr_qa(
        raw_archehr=tmp_path / "raw_archehr",
        out_dir=bench_root / "archehr_qa",
        questions_out=bench_root / "questions" / "archehr_qa.json",
    )

    questions = json.loads(q_path.read_text(encoding="utf-8"))
    assert len(questions) == 1
    q = questions[0]
    assert q["patient_id"] == "ARCH-5"
    assert q["area"] == "archehr_qa"
    assert q["question"] == "Why did they perform the emergency salvage repair on him?"

    folder = case_folder("ARCH-5", bench_root)
    assert folder is not None
    note_file = folder / "Notes" / "clinical_note.txt"
    note_text = note_file.read_text(encoding="utf-8")
    assert "essential" not in note_text
    assert "supplementary" not in note_text

    sents = q["expect_evidence"]["sentences"]
    for s in sents:
        assert note_text[s["start"] : s["end"]] == s["text"]

    inv = Case(folder).discover()
    assert len(inv.notes) == 1

    # 1. Server-stamped offset alignment (essential sent 1 + supplementary sent 2)
    q1 = "emergent repair of a ruptured thoracoabdominal aortic aneurysm"
    q2 = "taken to the operating room for salvage endovascular repair"
    ans_offsets = parse_answer(
        json.dumps(
            {
                "response": (
                    "Emergent repair for a ruptured thoracoabdominal "
                    "aortic aneurysm [cite:c1]."
                ),
                "citations": [
                    {
                        "kind": "note",
                        "cite": "c1",
                        "evidence": [
                            {
                                "quote": q1,
                                "start": sents[0]["start"] + 34,
                                "end": sents[0]["end"] - 1,
                            },
                            {
                                "quote": q2,
                                "start": sents[1]["start"] + 19,
                                "end": sents[1]["end"] - 1,
                            },
                        ],
                    }
                ],
            }
        )
    )
    ev = evidence_alignment(q, ans_offsets)
    assert ev is not None
    assert ev["cited_sentence_ids"] == ["1", "2"]
    assert ev["essential_recall"] == 1.0
    assert ev["relevant_precision"] == 1.0
    assert ev["passed"] is True
    assert verdict(q, check(q, ans_offsets))

    # 2. Quote-text fallback (no offsets) citing only irrelevant sentence 3 -> FAILS
    ans_wrong = parse_answer(
        json.dumps(
            {
                "response": "He had knee osteoarthritis [cite:c1].",
                "citations": [
                    {
                        "kind": "note",
                        "cite": "c1",
                        "evidence": [
                            {"quote": "mild osteoarthritis of the right knee"}
                        ],
                    }
                ],
            }
        )
    )
    ev_wrong = evidence_alignment(q, ans_wrong)
    assert ev_wrong is not None
    assert ev_wrong["cited_sentence_ids"] == ["3"]
    assert ev_wrong["essential_recall"] == 0.0
    assert ev_wrong["relevant_precision"] == 0.0
    assert ev_wrong["passed"] is False
    assert not verdict(q, check(q, ans_wrong))

    # 3. Full runner score() + summarise() integration
    row = score(
        q,
        {
            "content": json.dumps(
                {
                    "response": "Ruptured thoracoabdominal aortic aneurysm [cite:c1].",
                    "citations": [
                        {
                            "kind": "note",
                            "cite": "c1",
                            "evidence": [
                                {"quote": "ruptured thoracoabdominal aortic aneurysm"}
                            ],
                            "basis": {"checked": "server", "type": "quote"},
                        }
                    ],
                }
            ),
            "steps": ["consult_notes", "fetch"],
            "seconds": 4.2,
            "usage": {},
        },
    )
    assert row["passed"] is True
    assert row["evidence"]["essential_recall"] == 1.0
    assert row["evidence"]["essential_f1"] == 1.0

    summary = summarise([row])
    assert summary["evidence"]["observed"] == 1
    assert summary["evidence"]["macro_essential_recall"] == 1.0
    assert summary["evidence"]["macro_relevant_precision"] == 1.0
    assert summary["evidence"]["any_essential_hit_rate"] == 1.0
