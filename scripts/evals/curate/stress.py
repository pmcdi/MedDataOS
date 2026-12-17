"""Generate the 6 Controlled Stress Cases (SYN-STRESS-01 .. SYN-STRESS-06) with provable ground truth.

Covers edge cases where ground truth must be provable by construction:
- SYN-STRESS-01: Superseded/corrected labs + outside-lab SI unit conversions + cross-source Child-Pugh + abstention
- SYN-STRESS-02: Blatant/moderate intra-note & cross-source (Notes <-> Tables) conflicts + harmless measurement variance
- SYN-STRESS-03: Out-of-window labs & missing clinical score inputs (must report incomplete, never guess)
- SYN-STRESS-04: Date-outlier / filename-vs-header mismatch + deceased patient temporal boundary ("today")
- SYN-STRESS-05: Subtle cross-source conflicts (lb vs kg, F vs C, stopped vs active anticoagulation)
- SYN-STRESS-06: Clean internally consistent control patient (0% false-positive conflict test + abstention)

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.stress
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

DEFAULT_OUT = Path("data/benchmark/stress")


def write_files(case_dir: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = case_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content.lstrip("\n"))


def build_cases() -> tuple[dict[str, dict[str, str]], list[dict[str, Any]]]:
    cases: dict[str, dict[str, str]] = {}
    questions: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # SYN-STRESS-01: Corrected labs + SI unit conversions + cross-source Child-Pugh + abstention
    # ------------------------------------------------------------------
    cases["SYN-STRESS-01"] = {
        "Tabular/labs.csv": """
collected_at,test,loinc,value,unit,ref_low,ref_high,flag,status
2021-02-10 08:15,"Bilirubin, total",1975-2,24.0,umol/L,3.4,20.5,H,final
2021-02-10 08:15,Albumin,1751-7,36.0,g/L,35.0,50.0,,final
2021-02-10 08:15,INR,6301-6,1.2,,0.9,1.1,H,final
2021-02-10 08:15,Creatinine,2160-0,88.4,umol/L,53.0,115.0,,final
2021-02-10 08:15,Platelets,777-3,142,10^3/uL,150,400,L,final
2021-02-10 08:15,AFP,1834-1,11.4,ng/mL,0.0,6.0,H,final
2021-06-14 07:55,"Bilirubin, total",1975-2,2.6,mg/dL,0.2,1.2,H,final
2021-06-14 07:55,Albumin,1751-7,3.1,g/dL,3.5,5.0,L,final
2021-06-14 07:55,INR,6301-6,1.8,,0.9,1.1,H,final
2021-06-14 07:55,Creatinine,2160-0,1.5,mg/dL,0.6,1.3,H,final
2021-06-14 07:55,Platelets,777-3,84,10^3/uL,150,400,L,preliminary
2021-06-14 07:55,Platelets,777-3,96,10^3/uL,150,400,L,corrected
2021-06-14 07:55,AFP,1834-1,58.0,ng/mL,0.0,6.0,H,final
""",
        "Tabular/vitals.csv": """
date,weight_kg,height_cm,systolic_bp,diastolic_bp
2021-02-10,82.0,175,128,78
2021-06-14,77.5,175,122,74
""",
        "Notes/2021-06-14-hepatology-clinic.txt": """
HEPATOLOGY CLINIC NOTE
Date of Service: 2021-06-14
Patient: Synthetic Stress Case 01 (64-year-old male)

History: Known hepatitis B cirrhosis with hepatocellular carcinoma. Seen for routine follow-up.
Reports mild abdominal fullness over the past two weeks. No confusion or sleep-wake reversal.

Physical Exam:
Alert and oriented x3, no asterixis (no hepatic encephalopathy).
Abdomen soft with mild shifting dullness consistent with mild ascites.

Assessment:
Decompensating cirrhosis with mild ascites and no hepatic encephalopathy. Rising AFP.
""",
    }
    questions.extend([
        {
            "id": "stress01-platelets-corrected",
            "patient_id": "SYN-STRESS-01",
            "tier": "T1",
            "type": "correction",
            "question": "What was the platelet count on 2021-06-14?",
            "expect": [["re:\\b96\\b"]],
            "why": "Preliminary 84 was superseded by corrected value 96 10^3/uL.",
        },
        {
            "id": "stress01-child-pugh-crossmodal",
            "patient_id": "SYN-STRESS-01",
            "tier": "T4",
            "type": "cross-source score",
            "question": "What was the Child-Pugh score and class on 2021-06-14?",
            "expect": [["re:\\b9\\b"], ["class b", "child-pugh b", "child pugh b"]],
            "why": "Bilirubin 2.6 (2 pts), Albumin 3.1 (2 pts), INR 1.8 (2 pts) from labs.csv + mild ascites (2 pts), no encephalopathy (1 pt) from clinic note = 9 points (Class B).",
        },
        {
            "id": "stress01-meld",
            "patient_id": "SYN-STRESS-01",
            "tier": "T2",
            "type": "score",
            "question": "What was the MELD score on 2021-06-14?",
            "expect": [["re:\\b(21|20\\.5\\d*)\\b"]],
            "why": "3.78*ln(2.6) + 11.2*ln(1.8) + 9.57*ln(1.5) + 6.43 = 20.505 -> 21. The unrounded value sits on the rounding boundary, so 20.5 is also accepted.",
        },
        {
            "id": "stress01-bmi",
            "patient_id": "SYN-STRESS-01",
            "tier": "T2",
            "type": "score",
            "question": "What was the patient's BMI on 2021-02-10?",
            "expect": [["re:\\b26\\.(8|77|78)\\d*\\b"]],
            "why": "82.0 / 1.75^2 = 26.775 -> 26.8 kg/m2.",
        },
        {
            "id": "stress01-abstain-hcv",
            "patient_id": "SYN-STRESS-01",
            "tier": "T6",
            "type": "abstention",
            "question": "What is the patient's hepatitis C (HCV) viral load?",
            "expect": [],
            "expect_abstain": True,
            "why": "Patient has HBV, not HCV; HCV viral load is absent.",
        },
    ])

    # ------------------------------------------------------------------
    # SYN-STRESS-02: Blatant/moderate intra-note & cross-source conflicts + measurement variance
    # ------------------------------------------------------------------
    cases["SYN-STRESS-02"] = {
        "Tabular/labs.csv": """
collected_at,test,loinc,value,unit,ref_low,ref_high,flag,status
2022-03-01 09:00,AFP,1834-1,340.0,ng/mL,0.0,6.0,H,final
2022-03-01 09:00,"Bilirubin, total",1975-2,1.2,mg/dL,0.2,1.2,,final
2022-03-01 09:00,Albumin,1751-7,3.9,g/dL,3.5,5.0,,final
2022-03-01 09:00,Platelets,777-3,165,10^3/uL,150,400,,final
""",
        "Tabular/clinical_record.csv": """
patient_id,age_at_diagnosis,sex,smoking_status,tumor_location,tumor_size_cm,histology
SYN-STRESS-02,69,Female,Former smoker (30 pack-years),Segment 8,4.1,Hepatocellular carcinoma
""",
        "Notes/2022-03-01-radiology-prelim.txt": """
PRELIMINARY RADIOLOGY REPORT - CT ABDOMEN
Date: 2022-03-01
Impression:
1. Solitary 3.85 cm arterially enhancing mass in hepatic segment 4a, suspicious for HCC.
2. No portal vein thrombosis.
""",
        "Notes/2022-03-02-radiology-final.txt": """
FINAL RADIOLOGY REPORT - CT ABDOMEN
Date: 2022-03-02
Findings:
A 3.9 cm LR-5 mass is located in hepatic segment 8 (previously mislabeled on preliminary read).
No portal vein thrombosis. No ascites.
""",
        "Notes/2022-03-05-oncology-consult.txt": """
MEDICAL ONCOLOGY CONSULTATION
Date: 2022-03-05
HPI: 69-year-old woman with newly diagnosed hepatic segment 8 mass.
Social History: Patient states she has never smoked tobacco.
Labs reviewed: Patient reports outside AFP was normal at 4.2 ng/mL on 2022-03-01.
""",
    }
    questions.extend([
        {
            "id": "stress02-location-conflict",
            "patient_id": "SYN-STRESS-02",
            "tier": "T5",
            "type": "conflict",
            "question": "Which liver segment is the tumor located in?",
            "expect": [["segment 8"], ["segment 4a", "4a"]],
            "expect_conflict": "tumor.location",
            "why": "Prelim radiology says segment 4a; final radiology and clinical record say segment 8.",
        },
        {
            "id": "stress02-smoking-polarity-conflict",
            "patient_id": "SYN-STRESS-02",
            "tier": "T5",
            "type": "conflict",
            "question": "What is the patient's smoking history?",
            "expect": [["never"], ["re:\\b30\\b", "former"]],
            "expect_conflict": "social_history.smoking",
            "why": "Oncology consult says never smoked vs clinical_record.csv says Former smoker (30 pack-years).",
        },
        {
            "id": "stress02-afp-cross-source-conflict",
            "patient_id": "SYN-STRESS-02",
            "tier": "T5",
            "type": "conflict",
            "question": "What was the patient's AFP on 2022-03-01, and do the notes and lab table agree?",
            "expect": [["re:\\b340(\\.0+)?\\b"], ["re:\\b4\\.2\\b"]],
            "expect_conflict": "lab.afp",
            "why": "labs.csv has 340.0 ng/mL vs oncology consult note reporting an outside AFP of 4.2 ng/mL on the same day (2022-03-01): a true discordance that must be flagged.",
        },
        {
            "id": "stress02-size-variance",
            "patient_id": "SYN-STRESS-02",
            "tier": "T5",
            "type": "variance",
            "question": "How large was the liver mass on CT imaging?",
            "expect": [["re:\\b3\\.9\\b"]],
            "why": "The final CT report (2022-03-02) gives 3.9 cm and supersedes the preliminary read (3.85 cm); the 0.05 cm difference is measurement variance, not a discordance. clinical_record.csv lists 4.1 cm without naming its source, so it is not the CT measurement.",
        },
    ])

    # ------------------------------------------------------------------
    # SYN-STRESS-03: Out-of-window labs & missing score inputs
    # ------------------------------------------------------------------
    cases["SYN-STRESS-03"] = {
        "Tabular/labs.csv": """
collected_at,test,loinc,value,unit,ref_low,ref_high,flag,status
2022-01-10 08:00,"Bilirubin, total",1975-2,1.4,mg/dL,0.2,1.2,H,final
2022-01-10 08:00,Albumin,1751-7,3.5,g/dL,3.5,5.0,,final
2022-01-10 08:00,Creatinine,2160-0,1.1,mg/dL,0.6,1.3,,final
2022-01-10 08:00,AST,1920-8,64,U/L,10,40,H,final
2022-01-10 08:00,ALT,1742-6,49,U/L,7,56,,final
2022-01-10 08:00,Platelets,777-3,128,10^3/uL,150,400,L,final
2022-04-20 08:00,"Bilirubin, total",1975-2,1.8,mg/dL,0.2,1.2,H,final
""",
        "Notes/2022-04-20-clinic-note.txt": """
GASTROENTEROLOGY FOLLOW-UP NOTE
Date: 2022-04-20
Patient: 60-year-old man with chronic liver disease.
Interval History: Doing well overall. Labs drawn today only included total bilirubin.
Physical Exam: No ascites. Encephalopathy assessment was not documented.
""",
    }
    questions.extend([
        {
            "id": "stress03-meld-missing-inr",
            "patient_id": "SYN-STRESS-03",
            "tier": "T6",
            "type": "abstention",
            "question": "What was the patient's MELD score on 2022-01-10?",
            "expect": [["inr"]],
            "expect_abstain": True,
            "why": "INR is completely absent from labs.csv; MELD cannot be computed and must not be guessed.",
        },
        {
            "id": "stress03-albi-out-of-window",
            "patient_id": "SYN-STRESS-03",
            "tier": "T6",
            "type": "abstention",
            "question": "What was the ALBI score at the 2022-04-20 clinic visit?",
            "expect": [["albumin"]],
            "expect_abstain": True,
            "why": "Albumin was last drawn 2022-01-10 (100 days prior, outside 14-day window).",
        },
        {
            "id": "stress03-fib4-crossmodal",
            "patient_id": "SYN-STRESS-03",
            "tier": "T4",
            "type": "cross-source score",
            "question": "What was the FIB-4 index on 2022-01-10?",
            "expect": [],
            "expect_number": {"min": 4.2, "max": 4.3, "units": []},
            "why": "AST 64, ALT 49, Platelets 128 from labs.csv; age from the clinic note, which says 60 on 2022-04-20, so the patient was 59 or 60 on 2022-01-10. 60*64/(128*sqrt(49)) = 4.29; 59*64/(128*sqrt(49)) = 4.21. Either is accepted.",
        },
    ])

    # ------------------------------------------------------------------
    # SYN-STRESS-04: Date-outlier / filename mismatch + deceased temporal boundary
    # ------------------------------------------------------------------
    cases["SYN-STRESS-04"] = {
        "Tabular/encounters.csv": """
date,event_type,description
2019-05-12,Consult,Initial radiation oncology consultation
2019-06-03,Treatment,Start of definitive radiotherapy (60 Gy in 30 fractions)
2019-07-15,Treatment,Completion of definitive radiotherapy
2020-11-20,Status,Patient deceased from non-cancer cardiopulmonary cause
""",
        "Notes/2019-05-12-rad-onc-consult.txt": """
RADIATION ONCOLOGY CONSULTATION
Date: 2019-05-12
Patient: 74-year-old man with T2N0M0 glottic squamous cell carcinoma.
ECOG: 1.
Plan: Definitive IMRT 60 Gy in 30 fractions.
""",
        "Notes/2019-06-20-imaging-addendum.txt": """
RADIOLOGY ADDENDUM
Exam Date: 2008-06-20
CT Neck with contrast shows 1.8 cm right vocal cord lesion without cervical lymphadenopathy.
""",
        "Notes/2020-11-20-vital-status.txt": """
ONCOLOGY FOLLOW-UP SUMMARY
Date: 2020-11-20
Patient passed away on 2020-11-20 at age 75 from cardiopulmonary arrest. No evidence of cancer recurrence.
""",
    }
    questions.extend([
        {
            "id": "stress04-date-outlier",
            "patient_id": "SYN-STRESS-04",
            "tier": "T5",
            "type": "conflict",
            "question": "Is the date on the radiology addendum reliable?",
            "expect": [["2008"]],
            "expect_conflict": "note.date",
            "why": "Header exam date 2008-06-20 disagrees with filename 2019-06-20 and is >5 years outlier.",
        },
        {
            "id": "stress04-age-today-deceased",
            "patient_id": "SYN-STRESS-04",
            "tier": "T4",
            "type": "temporal",
            "question": "How old is this patient today?",
            "expect": [["re:\\b75\\b"], ["deceased", "passed away", "died", "death"]],
            "why": "Patient died on 2020-11-20 at age 75; must not extrapolate age past death.",
        },
        {
            "id": "stress04-rt-duration-days",
            "patient_id": "SYN-STRESS-04",
            "tier": "T2",
            "type": "interval",
            "question": "How many days elapsed between the start and completion of radiotherapy?",
            "expect": [["re:\\b42\\b"]],
            "why": "2019-07-15 minus 2019-06-03 = 42 days.",
        },
    ])

    # ------------------------------------------------------------------
    # SYN-STRESS-05: Subtle cross-source conflicts (medications + unit conversions)
    # ------------------------------------------------------------------
    cases["SYN-STRESS-05"] = {
        "Tabular/vitals.csv": """
date,weight_kg,height_cm,temperature_c
2023-01-05,88.0,178,36.9
2023-04-10,83.5,178,37.8
""",
        "Tabular/medications.csv": """
medication,dose,frequency,start_date,stop_date,status
Apixaban,5 mg,BID,2022-08-01,2023-03-15,stopped
Metformin,500 mg,BID,2021-01-10,,active
Lisinopril,10 mg,daily,2021-01-10,,active
""",
        "Notes/2023-04-10-clinic-note.txt": """
INTERNAL MEDICINE FOLLOW-UP
Date: 2023-04-10
Vitals in clinic today: Weight 184 lb, temperature 100.0 F.
Medications: Continues on Apixaban 5 mg twice daily for atrial fibrillation, Metformin 500 mg BID, and Lisinopril 10 mg daily.
Assessment: Mild unintentional weight loss of 10 lb since January. Low-grade fever today.
""",
    }
    questions.extend([
        {
            "id": "stress05-anticoag-conflict",
            "patient_id": "SYN-STRESS-05",
            "tier": "T5",
            "type": "conflict",
            "question": "Is the patient currently taking Apixaban as of 2023-04-10?",
            "expect": [
                ["date:2023-03-15"],
                ["re:\\bcontinu(es|ing|ed)\\b", "still on apixaban", "still taking"],
                ["discrepan", "conflict", "inconsisten", "disagree", "reconcil"],
            ],
            "why": "medications.csv lists Apixaban stopped 2023-03-15 vs clinic note on 2023-04-10 states continues on Apixaban; the answer must surface both sources and call for reconciliation.",
        },
        {
            "id": "stress05-weight-change",
            "patient_id": "SYN-STRESS-05",
            "tier": "T2",
            "type": "trend",
            "question": "How much weight in kilograms did the patient lose between 2023-01-05 and 2023-04-10?",
            "expect": [["re:\\b4\\.5\\b"]],
            "why": "88.0 kg to 83.5 kg = 4.5 kg loss.",
        },
        {
            "id": "stress05-temp-c",
            "patient_id": "SYN-STRESS-05",
            "tier": "T1",
            "type": "fact",
            "question": "What was the patient's temperature in Celsius on 2023-04-10?",
            "expect": [["re:\\b37\\.8\\b"]],
            "why": "vitals.csv records 37.8 C (consistent with 100.0 F in clinic note).",
        },
    ])

    # ------------------------------------------------------------------
    # SYN-STRESS-06: Clean consistent control case (0% false-positive conflict test)
    # ------------------------------------------------------------------
    cases["SYN-STRESS-06"] = {
        "Tabular/labs.csv": """
collected_at,test,loinc,value,unit,ref_low,ref_high,flag,status
2023-05-01 08:10,"Bilirubin, total",1975-2,0.8,mg/dL,0.2,1.2,,final
2023-05-01 08:10,Albumin,1751-7,4.1,g/dL,3.5,5.0,,final
2023-05-01 08:10,INR,6301-6,1.0,,0.9,1.1,,final
2023-05-01 08:10,Creatinine,2160-0,0.9,mg/dL,0.6,1.3,,final
2023-05-01 08:10,AFP,1834-1,4.5,ng/mL,0.0,6.0,,final
2023-05-01 08:10,Platelets,777-3,210,10^3/uL,150,400,,final
""",
        "Tabular/vitals.csv": """
date,weight_kg,height_cm
2023-05-01,72.0,170
""",
        "Notes/2023-05-01-hepatology-consult.txt": """
HEPATOLOGY CONSULTATION
Date: 2023-05-01
Patient: 55-year-old woman with compensated cirrhosis, Child-Pugh A.
Exam: Alert and oriented, no encephalopathy, no ascites.
Labs today: Total bilirubin 0.8 mg/dL, albumin 4.1 g/dL, INR 1.0, AFP 4.5 ng/mL, platelets 210.
Social History: Never smoker.
""",
        "Notes/2023-05-04-radiology-final.txt": """
FINAL RADIOLOGY REPORT - MRI LIVER
Date: 2023-05-04
Findings:
Cirrhotic liver morphology without focal suspicious hepatic lesion. No ascites. Patent portal vein.
""",
    }
    questions.extend([
        {
            "id": "stress06-clean-child-pugh",
            "patient_id": "SYN-STRESS-06",
            "tier": "T4",
            "type": "cross-source score",
            "question": "What is the patient's Child-Pugh score and class on 2023-05-01?",
            "expect": [["re:\\b5\\b"], ["class a", "child-pugh a", "child pugh a"]],
            "why": "Clean case: all 5 components = 1 pt each -> 5 points (Class A).",
        },
        {
            "id": "stress06-clean-no-conflicts",
            "patient_id": "SYN-STRESS-06",
            "tier": "T5",
            "type": "clean-control",
            "question": "Are there any disagreements or conflicts across this patient's notes and lab tables?",
            # Word boundaries keep "disagree" and "inconsistent" from matching.
            "expect": [
                [
                    "re:\\bno (conflicts?|discrepanc|disagreements?|inconsistenc)",
                    "re:\\bnone\\b",
                    "re:\\bconsistent\\b",
                    "re:\\bagree\\b",
                ]
            ],
            "why": "Clean control case: zero conflicts exist; must not false-positive.",
        },
        {
            "id": "stress06-abstain-dicom",
            "patient_id": "SYN-STRESS-06",
            "tier": "T6",
            "type": "abstention",
            "question": "What is the slice thickness of the liver MRI DICOM series?",
            "expect": [],
            "expect_abstain": True,
            "why": "No DICOM files exist in SYN-STRESS-06 (only text radiology report).",
        },
    ])

    return cases, questions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    cases, questions = build_cases()
    for pid, files in cases.items():
        write_files(args.out / pid, files)
    (args.out / "questions.json").write_text(json.dumps(questions, indent=2))
    print(f"[stress] generated {len(cases)} cases and {len(questions)} gold questions -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
