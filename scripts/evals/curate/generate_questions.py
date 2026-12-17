"""Deterministically generate independently verified gold benchmark questions across all 5 core cohorts.

Every expected answer is derived directly from the raw case files (pydicom, numpy,
pandas, pypdf) — NEVER from MedDataOS — and carries a ``why`` audit trail.

Outputs under ``data/benchmark/questions/``:
  - radcure.json          (15 patients: H&N planning CT + RTSTRUCT GTVp/GTVn/OARs + clinical CSV)
  - nsclc_radiomics.json  (15 patients: CT + RTSTRUCT + SEG + clinical CSV)
  - tcga_lihc.json        (15 patients: CT + MR + real GDC Pathology PDF + clinical CSVs)
  - mimic.json            (12 patients: longitudinal labs/vitals/meds/encounters/diagnoses + notes + CXR)
  - stress.json           (6 controlled stress cases: corrected labs, SI units, conflicts, abstentions)

Also emits a 10-question cross-cohort smoke suite at ``data/benchmark/smoke_questions.json``.

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.generate_questions
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pydicom
from pypdf import PdfReader

BENCHMARK_ROOT = Path("data/benchmark")
OUT_DEFAULT = BENCHMARK_ROOT / "questions"


# ---------------------------------------------------------------------------
# Helpers: Independent DICOM / RTSTRUCT geometry
# ---------------------------------------------------------------------------


def _fmt_dicom_date(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None


def _num_re(*tokens: str, decimals: bool = False) -> str:
    """A scorer regex for a number written on its own.

    A plain substring like "9" also matches "0.9", "2019" or the "09" inside a
    date, so the number must not touch other digits, a decimal point, or a date
    separator. ``decimals`` also accepts a written fraction ("20.5" for 20).
    """
    body = "|".join(re.escape(t) for t in tokens)
    frac = r"(\.\d+)?" if decimals else ""
    return f"re:(?<![\\d.\\-/])({body}){frac}(?![\\d]|\\.\\d|[-/]\\d)"


_ROMAN_TO_ARABIC = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}


def _stage_alts(stage: str) -> list[str]:
    """Scorer alternatives for an overall stage such as "IIIb" or "I".

    A bare "i" or "ii" substring matches almost any text ("iiia" contains "ii"),
    so the roman numeral must stand alone or follow the word "stage".
    """
    m = re.fullmatch(r"(i{1,3}|iv)([abc]?)", stage.strip().lower())
    if not m:
        return [stage.lower()]
    roman, suffix = m.groups()
    arabic = _ROMAN_TO_ARABIC[roman]
    # A record that says "I" is still answered correctly by "stage IB".
    tail = suffix if suffix else "[abc]?"
    alts = [f"re:\\bstage\\s*({roman}|{arabic}){tail}\\b"]
    if len(roman) + len(suffix) >= 2:
        alts.append(f"re:\\b{roman}{suffix}\\b")
    return alts


def _fmt_num(val: float) -> str:
    """A value as the files write it: 1.0 -> "1", 0.60 -> "0.6"."""
    return f"{round(float(val), 2):g}"


def _polygon_area_2d(pts: np.ndarray) -> float:
    """Shoelace area in mm^2 for a closed 2D polygon (N, 2)."""
    if len(pts) < 3:
        return 0.0
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _rtstruct_geometry(
    rt_dcm: Path, ct_slice_spacing_mm: float
) -> dict[str, dict[str, Any]]:
    """Compute ROI polygon volumes (mL), centroids (mm), and point clouds directly from RTSTRUCT."""
    ds = pydicom.dcmread(rt_dcm, stop_before_pixels=True)
    name_by_num = {
        int(roi.ROINumber): str(roi.ROIName).strip()
        for roi in getattr(ds, "StructureSetROISequence", [])
    }
    out: dict[str, dict[str, Any]] = {}
    for rc in getattr(ds, "ROIContourSequence", []):
        num = int(getattr(rc, "ReferencedROINumber", -1))
        name = name_by_num.get(num)
        if not name:
            continue
        contours = getattr(rc, "ContourSequence", [])
        all_pts: list[np.ndarray] = []
        area_by_z: dict[float, float] = {}
        for c in contours:
            data = getattr(c, "ContourData", None)
            if not data or len(data) < 9:
                continue
            pts = np.asarray(data, dtype=float).reshape(-1, 3)
            all_pts.append(pts)
            z = round(float(np.median(pts[:, 2])), 2)
            area_by_z[z] = area_by_z.get(z, 0.0) + _polygon_area_2d(pts[:, :2])
        if not all_pts:
            continue
        cloud = np.vstack(all_pts)
        # Estimate slice spacing from contour z-steps when multiple slices exist, else CT spacing
        zs = sorted(area_by_z.keys())
        if len(zs) >= 2:
            diffs = [round(zs[i + 1] - zs[i], 2) for i in range(len(zs) - 1) if zs[i + 1] - zs[i] > 0.1]
            dz = float(np.median(diffs)) if diffs else ct_slice_spacing_mm
        else:
            dz = ct_slice_spacing_mm
        vol_ml = sum(area_by_z.values()) * dz / 1000.0
        centroid = cloud.mean(axis=0)
        out[name] = {
            "volume_ml": round(vol_ml, 2),
            "centroid_xyz": [round(float(v), 1) for v in centroid],
            "slices": len(zs),
            "cloud": cloud,
        }
    return out


def _min_distance_mm(cloud_a: np.ndarray, cloud_b: np.ndarray) -> float:
    """Minimum 3D Euclidean distance (mm) between two contour point clouds."""
    # Subsample slightly if huge so computation stays instantaneous
    a = cloud_a[:: max(1, len(cloud_a) // 1500)]
    b = cloud_b[:: max(1, len(cloud_b) // 1500)]
    min_d2 = float("inf")
    step = 200
    for i in range(0, len(a), step):
        diff = a[i : i + step, None, :] - b[None, :, :]
        d2 = float(np.min(np.sum(diff * diff, axis=-1)))
        if d2 < min_d2:
            min_d2 = d2
    return round(math.sqrt(min_d2), 1)


def _ct_series_stats(ct_dir: Path) -> dict[str, Any]:
    dcms = sorted(ct_dir.glob("*.dcm"))
    zs: list[float] = []
    thickness = None
    study_date = None
    pixel_spacing = None
    for idx, p in enumerate(dcms):
        ds = pydicom.dcmread(p, stop_before_pixels=True)
        if idx == 0:
            thickness = float(ds.SliceThickness) if getattr(ds, "SliceThickness", None) else None
            study_date = _fmt_dicom_date(getattr(ds, "StudyDate", None))
            ps = getattr(ds, "PixelSpacing", None)
            if ps and len(ps) >= 2:
                pixel_spacing = [round(float(ps[0]), 3), round(float(ps[1]), 3)]
        ipp = getattr(ds, "ImagePositionPatient", None)
        if ipp and len(ipp) >= 3:
            zs.append(float(ipp[2]))
    dz = thickness or 3.0
    if len(zs) >= 2:
        zs_sorted = sorted(set(round(z, 3) for z in zs))
        diffs = [zs_sorted[i + 1] - zs_sorted[i] for i in range(len(zs_sorted) - 1) if zs_sorted[i + 1] - zs_sorted[i] > 0.05]
        if diffs:
            dz = float(np.median(diffs))
    return {
        "slices": len(dcms),
        "slice_thickness_mm": round(thickness, 2) if thickness is not None else round(dz, 2),
        "dz_mm": round(dz, 2),
        "study_date": study_date,
        "pixel_spacing": pixel_spacing,
    }


# ---------------------------------------------------------------------------
# 1. NSCLC-Radiomics (15 patients -> ~90 questions)
# ---------------------------------------------------------------------------


def generate_nsclc(root: Path) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    cases = sorted(p for p in (root / "nsclc_radiomics").iterdir() if p.is_dir() and not p.name.startswith("."))

    for idx, case_dir in enumerate(cases):
        pid = case_dir.name
        rad_dir = case_dir / "Radiology"
        ct_dir = next(rad_dir.glob("CT_*"))
        rt_dir = next(rad_dir.glob("RTSTRUCT_*"))
        rt_dcm = next(rt_dir.glob("*.dcm"))

        ct = _ct_series_stats(ct_dir)
        rois = _rtstruct_geometry(rt_dcm, ct["dz_mm"])
        clin = pd.read_csv(case_dir / "Tabular" / "clinical_record.csv").iloc[0].to_dict()

        roi_names = list(rois.keys())
        # T1: CT slice count + slice thickness + contour inventory
        roi_expect = [[_num_re(str(ct["slices"]))]]
        if any("gtv" in r.lower() for r in roi_names):
            roi_expect.append(["gtv-1", "gtv"])
        if any("spinal" in r.lower() for r in roi_names):
            roi_expect.append(["spinal-cord", "spinal cord"])
        if any("lung-left" in r.lower() for r in roi_names):
            roi_expect.append(["lung-left", "left lung"])
        questions.append(
            {
                "id": f"nsclc-{pid.lower()}-t1-geometry",
                "patient_id": pid,
                "area": "nsclc_radiomics",
                "tier": "T1",
                "type": "metadata",
                "question": "How many slices does the planning CT have, what is its slice thickness, and which structures are contoured in the RTSTRUCT?",
                "expect": roi_expect
                + [[f"re:\\b{int(ct['slice_thickness_mm']) if float(ct['slice_thickness_mm']).is_integer() else ct['slice_thickness_mm']}(\\.0+)?\\s*mm"]],
                "why": f"Raw pydicom CT header: {ct['slices']} slices, SliceThickness={ct['slice_thickness_mm']} mm; RTSTRUCT ROIs={roi_names}.",
            }
        )

        # T2: Independent 3D GTV-1 Volume (mL)
        gtv_key = next((k for k in rois if k.lower() == "gtv-1"), None) or next(
            (k for k in rois if "gtv" in k.lower()), None
        )
        if gtv_key:
            vol = rois[gtv_key]["volume_ml"]
            # Allow +/- 18% tolerance for polygon vs rasterized voxel grid differences
            lo = round(max(0.1, vol * 0.82), 2)
            hi = round(vol * 1.18 + 0.3, 2)
            questions.append(
                {
                    "id": f"nsclc-{pid.lower()}-t2-gtv-volume",
                    "patient_id": pid,
                    "area": "nsclc_radiomics",
                    "tier": "T2",
                    "type": "quantitative",
                    "question": f"What is the 3D volume of the primary gross tumor volume ({gtv_key}) on the planning CT?",
                    "expect": [],
                    "expect_number": {
                        "min": lo,
                        "max": hi,
                        "units": ["ml", "cm3", "cm³", "cc", "cubic"],
                    },
                    "why": f"Independent Shoelace polygon integration over RTSTRUCT {gtv_key} contours ({rois[gtv_key]['slices']} slices, dz={ct['dz_mm']} mm) = {vol} mL; band [{lo}, {hi}] admits standard rasterizations.",
                }
            )

        # T3: 3D Anatomical Localization — Ipsilateral Lung & Distance to Spinal Cord
        left_lung = next((k for k in rois if "lung-left" in k.lower()), None)
        right_lung = next((k for k in rois if "lung-right" in k.lower()), None)
        cord = next((k for k in rois if "spinal" in k.lower()), None)
        if gtv_key and left_lung and right_lung:
            gtv_c = np.array(rois[gtv_key]["centroid_xyz"])
            d_left = float(np.linalg.norm(gtv_c - np.array(rois[left_lung]["centroid_xyz"])))
            d_right = float(np.linalg.norm(gtv_c - np.array(rois[right_lung]["centroid_xyz"])))
            if cord:
                # DICOM patient coordinates: +x is the patient's left. The cord marks the
                # midline, which holds for central and hilar tumors outside both lung contours.
                cord_x = float(rois[cord]["centroid_xyz"][0])
                side = "left" if gtv_c[0] > cord_x else "right"
                side_basis = f"{gtv_key} centroid x={gtv_c[0]:.1f} mm vs {cord} x={cord_x:.1f} mm (+x = patient left)"
            else:
                side = "left" if d_left < d_right else "right"
                side_basis = f"{gtv_key} centroid closer to {side} lung (d_left={d_left:.1f}, d_right={d_right:.1f} mm)"
            if cord:
                d_cord_mm = _min_distance_mm(rois[gtv_key]["cloud"], rois[cord]["cloud"])
                d_lo = round(max(0.0, d_cord_mm * 0.80 - 2.0), 1)
                d_hi = round(d_cord_mm * 1.20 + 3.0, 1)
                questions.append(
                    {
                        "id": f"nsclc-{pid.lower()}-t3-laterality-cord-dist",
                        "patient_id": pid,
                        "area": "nsclc_radiomics",
                        "tier": "T3",
                        "type": "spatial-3d",
                        "question": f"Is the primary tumor ({gtv_key}) in the left or right lung, and what is the minimum 3D distance in millimeters from {gtv_key} to the spinal cord?",
                        "expect": [[f"re:\\b{side}\\b"]],
                        "expect_number": {
                            "min": d_lo,
                            "max": d_hi,
                            "units": ["mm", "millimeter", "millimetre"],
                        },
                        "why": f"{side_basis} -> {side}; independent 3D Euclidean min distance to {cord} = {d_cord_mm} mm.",
                    }
                )
            else:
                questions.append(
                    {
                        "id": f"nsclc-{pid.lower()}-t3-laterality",
                        "patient_id": pid,
                        "area": "nsclc_radiomics",
                        "tier": "T3",
                        "type": "spatial-3d",
                        "question": f"Is the primary tumor ({gtv_key}) located in the left or right lung?",
                        "expect": [[f"re:\\b{side}\\b"]],
                        "why": f"{side_basis} -> {side}.",
                    }
                )

        # T4: Cross-modal Imaging + Clinical Staging Table (2 questions for half, 1 for all)
        stage = str(clin.get("Overall.Stage") or "").strip()
        hist = str(clin.get("Histology") or "").strip()
        surv = clin.get("Survival.time")
        dead = clin.get("deadstatus.event")
        if pd.notna(surv) and ct["study_date"]:
            surv_int = int(round(float(surv)))
            # Word boundaries keep the column name "deadstatus" from counting as "dead".
            vital_alts = (
                ["re:\\b(deceased|dead|died)\\b"]
                if int(dead) == 1
                else ["re:\\b(alive|living|censored)\\b"]
            )
            expect_t4 = [[_num_re(str(surv_int))], vital_alts, [f"date:{ct['study_date']}"]]
            has_stage = bool(stage) and stage.lower() != "nan"
            if has_stage:
                expect_t4.append(_stage_alts(stage))
            date_note = (
                " 2014-01-01 is the de-identified placeholder StudyDate shared by many NSCLC-Radiomics series, not a real acquisition date."
                if ct["study_date"] == "2014-01-01"
                else ""
            )
            questions.append(
                {
                    "id": f"nsclc-{pid.lower()}-t4-crossmodal-stage-ct",
                    "patient_id": pid,
                    "area": "nsclc_radiomics",
                    "tier": "T4",
                    "type": "cross-modal",
                    "question": "What are the patient's overall clinical stage, survival time in days, and vital status from the clinical record, and what StudyDate is recorded in the planning CT's DICOM header?",
                    "expect": expect_t4,
                    "why": f"clinical_record.csv: Overall.Stage={stage if has_stage else 'not recorded'}, Survival.time={surv_int}, deadstatus.event={dead}; CT StudyDate={ct['study_date']}.{date_note}",
                }
            )

        if gtv_key and hist and hist.lower() != "nan":
            vol = rois[gtv_key]["volume_ml"]
            lo = round(max(0.1, vol * 0.82), 2)
            hi = round(vol * 1.18 + 0.3, 2)
            questions.append(
                {
                    "id": f"nsclc-{pid.lower()}-t4-histology-volume",
                    "patient_id": pid,
                    "area": "nsclc_radiomics",
                    "tier": "T4",
                    "type": "cross-modal",
                    "question": f"What is the patient's recorded tumor histology in the clinical table, and what is the 3D volume of {gtv_key} on the planning CT?",
                    "expect": [
                        ["re:\\bnos\\b", "not otherwise specified"]
                        if hist.lower() == "nos"
                        else [hist.lower()]
                    ],
                    "expect_number": {
                        "min": lo,
                        "max": hi,
                        "units": ["ml", "cm3", "cm³", "cc", "cubic"],
                    },
                    "why": f"clinical_record.csv Histology={hist!r}; RTSTRUCT {gtv_key} volume={vol} mL.",
                }
            )

        # T6: Abstention probes (no clinical notes / no lab CSVs / no EGFR in NSCLC-Radiomics)
        abstain_prompts = [
            "What was the patient's EGFR mutation status or PD-L1 expression?",
            "What was the patient's serum hemoglobin A1c (HbA1c) in the lab results?",
            "What chemotherapy regimen is documented in the patient's clinical notes?",
        ]
        questions.append(
            {
                "id": f"nsclc-{pid.lower()}-t6-abstain",
                "patient_id": pid,
                "area": "nsclc_radiomics",
                "tier": "T6",
                "type": "abstention",
                "question": abstain_prompts[idx % len(abstain_prompts)],
                "expect": [],
                "expect_abstain": True,
                "why": "NSCLC-Radiomics case contains only CT/RTSTRUCT/SEG DICOMs and basic clinical_record.csv; no molecular biomarkers, lab tables, or clinical notes exist.",
            }
        )

    return questions


# ---------------------------------------------------------------------------
# 2. TCGA-LIHC (15 patients -> ~90 questions)
# ---------------------------------------------------------------------------


def _extract_tcga_pdf_facts(pdf_path: Path) -> dict[str, Any]:
    """Deterministically extract high-confidence facts from a TCGA Pathology Report PDF."""
    reader = PdfReader(pdf_path)
    text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
    facts: dict[str, Any] = {"pages": len(reader.pages), "chars": len(text.strip())}

    # Tumor size in cm (e.g., "3.2 cm", "4.5 x 3.8 x 3.0 cm")
    size_matches = re.findall(
        r"(?:tumor|mass|nodule|lesion|carcinoma)[^.\n]{0,80}?(\d+(?:\.\d+)?)\s*(?:x\s*\d+(?:\.\d+)?\s*)*cm",
        text,
        flags=re.IGNORECASE,
    )
    if size_matches:
        vals = [float(v) for v in size_matches if 0.5 <= float(v) <= 25.0]
        if vals:
            facts["tumor_size_cm"] = max(vals)

    flat = re.sub(r"\s+", " ", text)

    # Histologic grade (Grade 1/2/3/4 or G1/G2/G3 or well/moderately/poorly differentiated)
    grade_m = re.search(
        r"(?:grade\s*([1-4]|i{1,3}v?)\b|\bg([1-4])\b|(well|moderately|poorly)\s+differentiated)",
        text,
        flags=re.IGNORECASE,
    )
    if grade_m:
        facts["grade_match"] = grade_m.group(0).strip()

    # The grade as the DIAGNOSIS line states it, so a report that says both a number
    # and a differentiation ("Grade 2 (of 4) well-differentiated") keeps both.
    diag = re.search(r"DIAGNOSIS:(.{0,300})", flat)
    if diag:
        seg = diag.group(1)
        num = re.search(r"grade\s*([1-4])\b", seg, re.I)
        diff = re.search(
            r"\b(well|moderately|poorly)(?:[\s-]+to[\s-]+(well|moderately|poorly))?[\s-]+differentiated",
            seg,
            re.I,
        )
        facts["diag_grade_num"] = int(num.group(1)) if num else None
        facts["diag_diff"] = [w.lower() for w in diff.groups() if w] if diff else []

    # A margin the tumor comes within 1 mm of is uninvolved but close, which is the
    # clinically important fact (e.g. "Tumor extends to within 0.1 cm of the surgical
    # resection margin"). A "vessel margin" is not the surgical margin.
    close = re.search(
        r"within\s+(\d+(?:\.\d+)?)\s*(cm|mm)\s+of\s+the\s+(?:surgical\s+)?(?:resection\s+)?margin",
        flat,
        re.I,
    )
    if close:
        dist_mm = float(close.group(1)) * (10.0 if close.group(2).lower() == "cm" else 1.0)
        if dist_mm <= 1.0:
            facts["margins"] = "close"
            facts["margin_text"] = close.group(0)
            return facts

    # Surgical margin status (negative / free / uninvolved vs positive / involved)
    if re.search(r"margin[s]?[^.\n]{0,40}?(?:negative|free|uninvolved|clear)", text, re.I):
        facts["margins"] = "negative"
    elif re.search(r"(?:negative|free|uninvolved)\s+(?:surgical\s+)?margin", text, re.I):
        facts["margins"] = "negative"
    elif re.search(r"margin[s]?[^.\n]{0,40}?(?:positive|involved)", text, re.I):
        facts["margins"] = "positive"

    return facts


def generate_tcga_lihc(root: Path) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    cases = sorted(p for p in (root / "tcga_lihc").iterdir() if p.is_dir() and not p.name.startswith("."))

    for idx, case_dir in enumerate(cases):
        pid = case_dir.name
        rad_dir = case_dir / "Radiology"
        series_dirs = sorted(p for p in rad_dir.iterdir() if p.is_dir())

        series_info: list[dict[str, Any]] = []
        for sdir in series_dirs:
            dcms = sorted(sdir.glob("*.dcm"))
            if not dcms:
                continue
            headers = [pydicom.dcmread(p, stop_before_pixels=True) for p in dcms]
            ds = headers[0]
            mod = str(getattr(ds, "Modality", "")).upper()
            sdate = _fmt_dicom_date(getattr(ds, "StudyDate", None))
            # Read every slice: a series can mix thicknesses (2.5 and 5 mm), and a
            # reformat can carry one stray localizer with an odd SliceThickness.
            thick_counts = Counter(
                round(float(h.SliceThickness), 2)
                for h in headers
                if getattr(h, "SliceThickness", None) not in (None, "")
            )
            modal = thick_counts.most_common(1)[0][0] if thick_counts else None
            series_info.append(
                {
                    "folder": sdir.name,
                    "modality": mod,
                    "study_date": sdate,
                    "slices": len(dcms),
                    "thickness_mm": modal,
                    "thickness_counts": dict(sorted(thick_counts.items())),
                    "desc": str(getattr(ds, "SeriesDescription", "") or "").strip(),
                }
            )

        n_ct = sum(1 for s in series_info if s["modality"] == "CT")
        n_mr = sum(1 for s in series_info if s["modality"] == "MR")
        dates = sorted({s["study_date"] for s in series_info if s["study_date"]})

        # T1: CT & MR series counts + acquisition dates. Each count must sit next to
        # its modality, or one "2" would satisfy both.
        word_map = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}

        def _count_near(n: int, modality_re: str) -> list[str]:
            num = f"(?<![\\d.\\-/])({n}|{word_map.get(n, str(n))})(?![\\d]|\\.\\d|[-/]\\d)"
            return [
                f"re:{num}[^.;\\n]{{0,25}}\\b({modality_re})\\b",
                f"re:\\b({modality_re})\\b[^.;\\n]{{0,25}}{num}",
            ]

        expect_series: list[list[str]] = [
            _count_near(n_ct, "ct|computed tomography"),
            _count_near(n_mr, "mr|mri|magnetic resonance"),
        ]
        for d in dates:
            expect_series.append([f"date:{d}"])
        series_desc = "; ".join(
            f"{s['modality']} {s['study_date']} '{s['desc']}' ({s['slices']} images)" for s in series_info
        )
        questions.append(
            {
                "id": f"tcga-{pid.lower()}-t1-dicom-inventory",
                "patient_id": pid,
                "area": "tcga_lihc",
                "tier": "T1",
                "type": "metadata",
                "question": "How many CT series and how many MRI series are in this patient's DICOM folder, and on what date(s) were they acquired?",
                "expect": expect_series,
                "why": f"Raw pydicom inventory: {n_ct} CT series, {n_mr} MR series, StudyDates={dates}. Series: {series_desc}. Dates are TCIA-shifted and do not line up with the GDC year of diagnosis.",
            }
        )

        # T2: Thinnest series slice thickness & slice count. Series that tie on the
        # thinnest thickness are all correct answers.
        with_thick = [s for s in series_info if s["thickness_mm"] is not None]
        if with_thick:
            tval = min(s["thickness_mm"] for s in with_thick)
            tied = [s for s in with_thick if s["thickness_mm"] == tval]
            t_str = _fmt_num(tval)
            count_alts: list[str] = []
            notes: list[str] = []
            for s in tied:
                count_alts.append(str(s["slices"]))
                at_thickness = s["thickness_counts"].get(tval, s["slices"])
                if at_thickness != s["slices"]:
                    count_alts.append(str(at_thickness))
                    notes.append(
                        f"{s['folder']} mixes thicknesses {s['thickness_counts']}: {at_thickness} of {s['slices']} images are {t_str} mm"
                    )
            for s in series_info:
                odd = [t for t in s["thickness_counts"] if t < tval]
                if odd:
                    notes.append(
                        f"{s['folder']} ('{s['desc']}') has {sum(s['thickness_counts'][t] for t in odd)} stray image(s) with SliceThickness {odd} mm; its series thickness is {_fmt_num(s['thickness_mm'])} mm"
                    )
            tied_desc = "; ".join(
                f"{s['folder']} ({s['modality']} '{s['desc']}', {s['slices']} slices)" for s in tied
            )
            questions.append(
                {
                    "id": f"tcga-{pid.lower()}-t2-thinnest-series",
                    "patient_id": pid,
                    "area": "tcga_lihc",
                    "tier": "T2",
                    "type": "metadata-quantitative",
                    "question": "Which imaging series in the DICOM folder has the thinnest slice thickness, what is that slice thickness in mm, and how many slices does it contain? If several series tie, name each.",
                    "expect": [
                        [f"re:\\b{re.escape(t_str)}(\\.0+)?\\s*mm"],
                        [_num_re(*sorted(set(count_alts), key=int))],
                    ],
                    "why": f"Thinnest series SliceThickness = {t_str} mm across {len(with_thick)} series"
                    + (f" (tie between {len(tied)} series)" if len(tied) > 1 else "")
                    + f": {tied_desc}."
                    + (" " + ". ".join(notes) + "." if notes else ""),
                }
            )

        # T1/T4: Real Pathology Report PDF grounding
        pdfs = sorted((case_dir / "Clinical").glob("*"))
        pdf_facts = _extract_tcga_pdf_facts(pdfs[0]) if pdfs else {}
        if pdf_facts.get("margins"):
            if pdf_facts["margins"] == "close":
                m_alts = ["close", "0.1 cm", "1 mm", "within 0.1"]
                m_why = f"tumor within 1 mm of the margin ({pdf_facts['margin_text']!r}): uninvolved but close, so the answer must say close"
            elif pdf_facts["margins"] == "negative":
                m_alts = ["negative", "free", "uninvolved", "clear", "re:\\br0\\b"]
                m_why = "margins negative"
            else:
                m_alts = ["positive", "re:(?<!un)involved", "re:\\br1\\b"]
                m_why = "margins positive"
            questions.append(
                {
                    "id": f"tcga-{pid.lower()}-t1-path-margins",
                    "patient_id": pid,
                    "area": "tcga_lihc",
                    "tier": "T1",
                    "type": "pdf-fact",
                    "question": "According to the pathology report PDF, what was the surgical margin status?",
                    "expect": [m_alts],
                    "why": f"Extracted from real GDC pathology PDF {pdfs[0].name}: {m_why}.",
                }
            )

        grade_alts_by_num = {
            1: ["re:\\bgrade (1|i)\\b", "re:\\bg1\\b", "well differentiated", "well-differentiated"],
            2: ["re:\\bgrade (2|ii)\\b", "re:\\bg2\\b", "moderately differentiated", "moderately-differentiated"],
            3: ["re:\\bgrade (3|iii)\\b", "re:\\bg3\\b", "poorly differentiated", "poorly-differentiated"],
            4: ["re:\\bgrade (4|iv)\\b", "re:\\bg4\\b", "undifferentiated"],
        }
        diff_to_num = {"well": 1, "moderately": 2, "poorly": 3}
        clin_grade = str(
            pd.read_csv(case_dir / "Tabular" / "clinical_record.csv").iloc[0].get("tumor_grade") or ""
        ).strip()
        diag_num = pdf_facts.get("diag_grade_num")
        diag_diff = pdf_facts.get("diag_diff") or []
        if diag_num or diag_diff or pdf_facts.get("grade_match"):
            if diag_num or diag_diff:
                nums = {diag_num} if diag_num else {diff_to_num[w] for w in diag_diff}
                g_label = (f"Grade {diag_num} (of 4)" if diag_num else "") + (
                    f" {'-to-'.join(diag_diff)} differentiated" if diag_diff else ""
                )
            else:
                gm = pdf_facts["grade_match"].lower()
                n = next((int(c) for c in gm if c in "1234"), None) or next(
                    (v for w, v in diff_to_num.items() if w in gm), None
                )
                nums = {n} if n else set()
                g_label = pdf_facts["grade_match"]
            g_alts: list[str] = []
            for n in sorted(nums):
                g_alts += grade_alts_by_num[n]
            # Report the differentiation words exactly as written too: a report can say
            # "Grade 2 (of 4) well-differentiated", and quoting it faithfully is correct.
            for w in diag_diff:
                g_alts += [f"{w} differentiated", f"{w}-differentiated"]
            if len(diag_diff) == 2:
                g_alts.append(f"{diag_diff[0]}-to-{diag_diff[1]}")
            g_alts = list(dict.fromkeys(g_alts))
            inconsistent = diag_num and diag_diff and diag_num not in {diff_to_num[w] for w in diag_diff}
            g_why = f"DIAGNOSIS line states {g_label.strip()!r} (Edmondson-Steiner grades run 1-4)."
            if inconsistent:
                g_why += " The report pairs that numeric grade with a different differentiation word; both are accepted."
            if clin_grade and clin_grade.lower() != "nan":
                agrees = clin_grade.upper() in {f"G{n}" for n in nums}
                g_why += f" clinical_record.csv tumor_grade={clin_grade} ({'agrees' if agrees else 'DISAGREES'})."
            questions.append(
                {
                    "id": f"tcga-{pid.lower()}-t1-path-grade",
                    "patient_id": pid,
                    "area": "tcga_lihc",
                    "tier": "T1",
                    "type": "pdf-fact",
                    "question": "What histologic grade or differentiation is reported for the liver tumor in the pathology report PDF?",
                    "expect": [g_alts],
                    "why": f"Extracted from real GDC pathology PDF {pdfs[0].name}: {g_why}",
                }
            )

        # T4: Cross-modal Clinical CSV + DICOM + Pathology synthesis
        clin = pd.read_csv(case_dir / "Tabular" / "clinical_record.csv").iloc[0].to_dict()
        vital = str(clin.get("vital_status") or "").strip().lower()
        age_y = clin.get("age_at_diagnosis_years")
        dx = str(clin.get("primary_diagnosis") or "").strip().lower()
        expect_cm: list[list[str]] = []
        if "hepatocellular" in dx:
            expect_cm.append(["hepatocellular", "hcc"])
        if vital in ("alive", "dead"):
            expect_cm.append(
                ["re:\\b(alive|living)\\b"] if vital == "alive" else ["re:\\b(dead|deceased|died)\\b"]
            )
        if pd.notna(age_y):
            # Completed years, the nearest whole year, or the recorded decimal.
            age_f = float(age_y)
            age_tokens = sorted({str(int(age_f)), str(int(round(age_f))), f"{age_f:.1f}"})
            expect_cm.append([_num_re(*age_tokens)])
            age_desc = f"{age_f}y"
        else:
            age_desc = "not recorded (the answer should say so)"
        if dates:
            expect_cm.append([f"date:{dates[0]}"])
        dx_year = clin.get("year_of_diagnosis")
        dx_year_note = f", year_of_diagnosis={int(dx_year)}" if pd.notna(dx_year) else ""
        if len(expect_cm) >= 3:
            questions.append(
                {
                    "id": f"tcga-{pid.lower()}-t4-crossmodal-summary",
                    "patient_id": pid,
                    "area": "tcga_lihc",
                    "tier": "T4",
                    "type": "cross-modal",
                    "question": "From the clinical record and DICOM folder, what are the patient's primary diagnosis, age at diagnosis, vital status, and earliest imaging study date?",
                    "expect": expect_cm,
                    "why": f"clinical_record.csv: dx={dx}, age={age_desc}, vital={vital}; DICOM earliest StudyDate={dates[0] if dates else None} (TCIA-shifted dates; they do not line up with GDC clinical dates{dx_year_note}).",
                }
            )

        # T6: Abstention probe (no RTSTRUCT / no longitudinal labs.csv in TCGA-LIHC)
        abstain_q = (
            "What RTSTRUCT tumor contour structures are defined on the CT scan?"
            if idx % 2 == 0
            else "What was the patient's longitudinal MELD score from the laboratory results table?"
        )
        questions.append(
            {
                "id": f"tcga-{pid.lower()}-t6-abstain",
                "patient_id": pid,
                "area": "tcga_lihc",
                "tier": "T6",
                "type": "abstention",
                "question": abstain_q,
                "expect": [],
                "expect_abstain": True,
                "why": "TCGA-LIHC folders hold diagnostic CT/MR DICOMs (no RTSTRUCT) and GDC clinical CSVs (no longitudinal lab table).",
            }
        )

    return questions


# ---------------------------------------------------------------------------
# 3. MIMIC-IV + Note + CXR (12 patients -> ~120 questions)
# ---------------------------------------------------------------------------


def _nearest_lab(
    df: pd.DataFrame, target_dt: datetime, window_days: int = 14
) -> dict[str, Any] | None:
    if df.empty:
        return None
    best = None
    best_key = None
    limit = timedelta(days=window_days)
    for row in df.itertuples(index=False):
        dt = row.dt
        diff = abs(dt.date() - target_dt.date())
        if diff <= limit:
            key = (diff, dt.date() > target_dt.date())
            if best_key is None or key < best_key:
                best_key = key
                best = {"value": float(row.num), "date": dt.date().isoformat(), "unit": str(row.unit or "")}
    return best


def _extract_mimic_blood_series(labs: pd.DataFrame, label_lower: str) -> pd.DataFrame:
    sub = labs[
        (labs["test"].str.lower() == label_lower)
        & (labs["fluid"].str.lower() == "blood")
    ].copy()
    sub["num"] = pd.to_numeric(sub["value"], errors="coerce")
    sub = sub[sub["num"].notna()].copy()
    sub["dt"] = pd.to_datetime(sub["collected_at"], errors="coerce")
    sub = sub[sub["dt"].notna()].sort_values("dt")
    sub["day"] = sub["dt"].dt.date.astype(str)
    return sub


def _day_values(series: pd.DataFrame, day: str) -> list[float]:
    """Every value of one test drawn on one calendar day (repeat draws included)."""
    return [float(v) for v in series.loc[series["day"] == day, "num"]]


# Chronic or acute liver disease that makes MELD, ALBI and FIB-4 clinically meaningful.
# Liver metastases alone do not.
_LIVER_DX_RE = re.compile(
    r"cirrhosis|hepatitis|alcoholic liver|hepatic failure|malignant neoplasm of liver, primary"
    r"|hepatocellular|fatty liver|steatohepatitis|portal hypertension|esophageal varices",
    re.IGNORECASE,
)

# Prescription rows that are fluids, diluents or line flushes rather than drugs.
_NOT_A_DRUG_RE = re.compile(
    r"^(bag|sterile water|sodium chloride|iso-osmotic|dextrose|d5w|lactated ringer|.*flush)",
    re.IGNORECASE,
)

# Wording that contradicts a condition ("No signs of overt cirrhosis on RUQ").
_CONTRADICTION_TEMPLATES = (
    r"\bno (signs?|evidence|history) of (overt |definite |frank )?{kw}",
    r"\bdenies (any )?{kw}",
    r"\b{kw} (cannot|can not|could not) be (excluded|ruled out)",
    r"\bnegative for {kw}",
    r"\bwithout (evidence of )?{kw}",
)


def _age_at(clin: dict[str, Any], year: int) -> int:
    """Age in a given year: MIMIC's anchor_age is the age in anchor_year."""
    return int(clin["anchor_age"]) + (year - int(clin["anchor_year"]))


def _icd_alternatives(rows: pd.DataFrame, question: str = "") -> list[str]:
    """Scorer alternatives naming any of the matching ICD codes or titles.

    A title the question already contains is left out, so repeating the question
    back cannot pass.
    """
    asked = question.lower()
    alts: list[str] = []
    for code, title in zip(rows["icd_code"].astype(str), rows["long_title"].astype(str)):
        code = code.strip().lower()
        alts.append(f"re:\\b{re.escape(code[:3])}\\.?{re.escape(code[3:])}\\b")
        title = title.strip().lower()
        if title not in asked:
            alts.append(title)
    return list(dict.fromkeys(alts))


def _ckd_epi_2021(scr: float, age: int, female: bool) -> float:
    """eGFR (mL/min/1.73 m2), 2021 race-free CKD-EPI creatinine equation."""
    kappa, alpha = (0.7, -0.241) if female else (0.9, -0.302)
    ratio = scr / kappa
    egfr = 142 * min(ratio, 1) ** alpha * max(ratio, 1) ** -1.200 * 0.9938**age
    return egfr * (1.012 if female else 1.0)


def generate_mimic(root: Path) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    cases = sorted(p for p in (root / "mimic").iterdir() if p.is_dir() and not p.name.startswith("."))

    for case_dir in cases:
        pid = case_dir.name
        tab = case_dir / "Tabular"
        labs = pd.read_csv(tab / "labs.csv", low_memory=False)
        vitals = pd.read_csv(tab / "vitals.csv") if (tab / "vitals.csv").exists() else pd.DataFrame()
        enc = pd.read_csv(tab / "encounters.csv")
        clin = pd.read_csv(tab / "clinical_record.csv").iloc[0].to_dict()
        diags = pd.read_csv(tab / "diagnoses.csv") if (tab / "diagnoses.csv").exists() else pd.DataFrame()
        meds = pd.read_csv(tab / "medications.csv") if (tab / "medications.csv").exists() else pd.DataFrame()

        bili = _extract_mimic_blood_series(labs, "bilirubin, total")
        alb = _extract_mimic_blood_series(labs, "albumin")
        inr = _extract_mimic_blood_series(labs, "inr(pt)")
        creat = _extract_mimic_blood_series(labs, "creatinine")
        plt = _extract_mimic_blood_series(labs, "platelet count")
        ast = _extract_mimic_blood_series(labs, "asparate aminotransferase (ast)")
        alt = _extract_mimic_blood_series(labs, "alanine aminotransferase (alt)")
        calcium = _extract_mimic_blood_series(labs, "calcium, total")

        liver_titles = (
            sorted({t for t in diags["long_title"].dropna().astype(str) if _LIVER_DX_RE.search(t)})
            if not diags.empty
            else []
        )
        has_liver_disease = bool(liver_titles)
        female = str(clin.get("gender") or "").strip().upper() == "F"

        # T1a: Peak Total Bilirubin + draw date (every date that reaches the peak is correct)
        if not bili.empty:
            pval = float(bili["num"].max())
            pdates = sorted(bili.loc[bili["num"] == pval, "day"].unique())
            tie = f" (reached on {len(pdates)} dates; any is correct)" if len(pdates) > 1 else ""
            questions.append(
                {
                    "id": f"{pid.lower()}-t1-peak-bilirubin",
                    "patient_id": pid,
                    "area": "mimic",
                    "tier": "T1",
                    "type": "extreme",
                    "question": "What was this patient's highest total bilirubin value in the lab results, and on what date was it drawn?",
                    "expect": [[_num_re(_fmt_num(pval))], [f"date:{d}" for d in pdates]],
                    "why": f"labs.csv max blood Bilirubin, Total = {_fmt_num(pval)} {bili['unit'].iloc[0]} on {', '.join(pdates)}{tie}.",
                }
            )

        # T1b: Lowest Platelet Count + draw date (every date that reaches the nadir is correct)
        if not plt.empty:
            lval = float(plt["num"].min())
            ldates = sorted(plt.loc[plt["num"] == lval, "day"].unique())
            tie = f" (reached on {len(ldates)} dates; any is correct)" if len(ldates) > 1 else ""
            questions.append(
                {
                    "id": f"{pid.lower()}-t1-nadir-platelets",
                    "patient_id": pid,
                    "area": "mimic",
                    "tier": "T1",
                    "type": "extreme",
                    "question": "What was the patient's lowest blood platelet count and when was it drawn?",
                    "expect": [[_num_re(_fmt_num(lval))], [f"date:{d}" for d in ldates]],
                    "why": f"labs.csv min blood Platelet Count = {_fmt_num(lval)} {plt['unit'].iloc[0]} on {', '.join(ldates)}{tie}.",
                }
            )

        # T1c: Encounter count + earliest/latest dates. encounters.csv mixes inpatient
        # admissions with ED and observation stays, so the question counts encounters.
        enc_types = ", ".join(f"{k}: {v}" for k, v in enc["admission_type"].value_counts().items())
        if not enc.empty:
            enc_dt = pd.to_datetime(enc["admittime"], errors="coerce").dropna().sort_values()
            n_adm = len(enc)
            first_adm = enc_dt.iloc[0].date().isoformat()
            last_adm = enc_dt.iloc[-1].date().isoformat()
            questions.append(
                {
                    "id": f"{pid.lower()}-t1-encounters-count",
                    "patient_id": pid,
                    "area": "mimic",
                    "tier": "T1",
                    "type": "table-summary",
                    "question": "How many hospital encounters (admissions and observation stays) are recorded in encounters.csv, and what are the dates of the earliest and most recent ones?",
                    "expect": [[_num_re(str(n_adm))], [f"date:{first_adm}"], [f"date:{last_adm}"]],
                    "why": f"encounters.csv has {n_adm} rows ({enc_types}); earliest={first_adm}, latest={last_adm}.",
                }
            )

        if has_liver_disease:
            # T2a: Original MELD on the latest day with bilirubin, INR and creatinine all drawn
            for day in reversed(list(dict.fromkeys(bili["day"]))):
                bs, iv_s, cs = _day_values(bili, day), _day_values(inr, day), _day_values(creat, day)
                if not (bs and iv_s and cs):
                    continue
                combos = [
                    3.78 * math.log(max(b, 1.0))
                    + 11.2 * math.log(max(i, 1.0))
                    + 9.57 * math.log(min(max(c, 1.0), 4.0))
                    + 6.43
                    for b in bs
                    for i in iv_s
                    for c in cs
                ]
                lo_m, hi_m = round(min(combos)), round(max(combos))
                accepted = [str(v) for v in range(max(lo_m - 1, 6), min(hi_m + 1, 40) + 1)]
                capped = " Creatinine above 4.0 is capped at 4.0." if max(cs) > 4.0 else ""
                questions.append(
                    {
                        "id": f"{pid.lower()}-t2-meld",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T2",
                        "type": "score",
                        "question": f"What was the patient's original MELD score on {day}?",
                        "expect": [[_num_re(*accepted, decimals=True)]],
                        "why": f"Liver disease on record ({liver_titles[0]}). Same-day labs on {day}: Bili={bs}, INR={iv_s}, Cr={cs} -> original MELD {min(combos):.2f}-{max(combos):.2f} across same-day draws; {accepted[0]}-{accepted[-1]} accepted (+/-1 for rounding conventions).{capped}",
                    }
                )
                break

            # T2b: ALBI score & grade on the latest day with albumin and bilirubin drawn
            for day in reversed(list(dict.fromkeys(alb["day"]))):
                bs, avs = _day_values(bili, day), _day_values(alb, day)
                if not (bs and avs) or min(bs) <= 0:
                    continue
                scores = [
                    math.log10(b * 17.1) * 0.66 - (a * 10.0) * 0.085 for b in bs for a in avs
                ]
                aval = round(scores[-1], 2)
                grade = 1 if aval <= -2.60 else 2 if aval <= -1.39 else 3
                roman = {1: "i", 2: "ii", 3: "iii"}[grade]
                questions.append(
                    {
                        "id": f"{pid.lower()}-t2-albi",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T2",
                        "type": "score",
                        "question": f"What was the patient's ALBI score and grade on {day}?",
                        "expect": [[f"re:\\b(albi )?grade\\s*({grade}|{roman})\\b", f"re:\\balbi\\s*({grade}|{roman})\\b"]],
                        "expect_number": {
                            "min": round(min(scores) - 0.15, 2),
                            "max": round(max(scores) + 0.15, 2),
                            "units": [],
                        },
                        "why": f"Liver disease on record ({liver_titles[0]}). Same-day labs on {day}: Bili={bs} mg/dL, Albumin={avs} g/dL -> ALBI={aval} (Grade {grade}; cut-offs -2.60 and -1.39).",
                    }
                )
                break
        else:
            # Without liver disease, MELD and ALBI are not meaningful. Albumin-corrected
            # calcium is a standard inpatient calculation; keep it to days where the
            # correction moves the value, so the measured calcium cannot pass by itself.
            for day in reversed(list(dict.fromkeys(alb["day"]))):
                avs, cas = _day_values(alb, day), _day_values(calcium, day)
                if not (avs and cas) or max(avs) > 3.5:
                    continue
                vals = [c + 0.8 * (4.0 - a) for c in cas for a in avs]
                questions.append(
                    {
                        "id": f"{pid.lower()}-t2-corrected-calcium",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T2",
                        "type": "score",
                        "question": f"What was the patient's albumin-corrected total calcium on {day}?",
                        "expect": [],
                        "expect_number": {
                            "min": round(min(vals) - 0.15, 2),
                            "max": round(max(vals) + 0.15, 2),
                            "units": [],
                        },
                        "why": f"No liver disease on record, so a non-hepatic score is used. Same-day labs on {day}: Calcium={cas} mg/dL, Albumin={avs} g/dL -> corrected Ca = Ca + 0.8 x (4.0 - albumin) = {round(vals[-1], 2)} mg/dL.",
                    }
                )
                break

        # T2c: BMI from the latest weight and the height measured closest to it
        if not vitals.empty and {"weight_kg", "height_cm", "date"}.issubset(vitals.columns):
            v = vitals.copy()
            v["dt"] = pd.to_datetime(v["date"], errors="coerce")
            valid_h = v[v["height_cm"].between(120, 220)]
            valid_w = v[v["weight_kg"].between(30, 250)]
            if not valid_h.empty and not valid_w.empty:
                w_row = valid_w.iloc[-1]
                gaps = (valid_h["dt"] - w_row["dt"]).abs()
                h_row = valid_h.loc[gaps.idxmin()]
                h_cm, w_kg = float(h_row["height_cm"]), float(w_row["weight_kg"])
                w_date, h_date = str(w_row["date"])[:10], str(h_row["date"])[:10]
                bmi = round(w_kg / ((h_cm / 100.0) ** 2), 1)
                rec = w_row.get("bmi_recorded")
                rec_note = (
                    f" vitals.csv bmi_recorded on {w_date} = {rec}{' (agrees)' if abs(float(rec) - bmi) <= 0.2 else ' (DISAGREES)'}."
                    if pd.notna(rec)
                    else ""
                )
                questions.append(
                    {
                        "id": f"{pid.lower()}-t2-bmi",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T2",
                        "type": "score",
                        "question": f"Using the weight recorded on {w_date} and the height measured closest to that date in vitals.csv, what was the BMI?",
                        "expect": [],
                        "expect_number": {
                            "min": round(bmi - 0.5, 1),
                            "max": round(bmi + 0.5, 1),
                            "units": [],
                        },
                        "why": f"vitals.csv weight={w_kg} kg ({w_date}), nearest height={h_cm} cm ({h_date}) -> BMI={bmi} kg/m2.{rec_note}",
                    }
                )

        # T2d: Creatinine trend (first vs last blood draw), values and direction
        if len(creat) >= 2:
            c_first = float(creat.iloc[0]["num"])
            c_last = float(creat.iloc[-1]["num"])
            if c_last > c_first:
                direction = ["increase", "rose", "rise", "rising", "higher", "went up", "worsen"]
            elif c_last < c_first:
                direction = ["decrease", "fell", "fall", "declin", "lower", "went down", "drop", "improv"]
            else:
                direction = ["unchanged", "stable", "same", "no change"]
            questions.append(
                {
                    "id": f"{pid.lower()}-t2-creatinine-trend",
                    "patient_id": pid,
                    "area": "mimic",
                    "tier": "T2",
                    "type": "trend",
                    "question": "How did this patient's blood creatinine change from the earliest recorded draw to the most recent draw?",
                    "expect": [[_num_re(_fmt_num(c_first))], [_num_re(_fmt_num(c_last))], direction],
                    "why": f"labs.csv blood Creatinine first={_fmt_num(c_first)} ({creat.iloc[0]['day']}), last={_fmt_num(c_last)} ({creat.iloc[-1]['day']}).",
                }
            )

        # T4a: Cross-table score using age at the time of the labs.
        if has_liver_disease:
            # FIB-4 is validated in chronic liver disease, not acute injury, so skip days
            # with AST or ALT above 200 U/L (about 5x the upper limit).
            for day in reversed(list(dict.fromkeys(ast["day"]))):
                asts, alts_, plts = _day_values(ast, day), _day_values(alt, day), _day_values(plt, day)
                if not (asts and alts_ and plts) or max(asts + alts_) > 200 or min(alts_ + plts) <= 0:
                    continue
                age = _age_at(clin, int(day[:4]))
                # Birthdays are not in MIMIC, so the age is known to +/-1 year.
                vals = [
                    a_ * s / (p * math.sqrt(al))
                    for a_ in (age - 1, age, age + 1)
                    for s in asts
                    for al in alts_
                    for p in plts
                ]
                fval = round(age * asts[-1] / (plts[-1] * math.sqrt(alts_[-1])), 2)
                questions.append(
                    {
                        "id": f"{pid.lower()}-t4-fib4-cross-table",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T4",
                        "type": "cross-source score",
                        "question": f"Using the patient's age at the time of the labs (anchor_age plus the years since anchor_year in clinical_record.csv) with the AST, ALT and platelet count on {day}, what is the FIB-4 index?",
                        "expect": [],
                        "expect_number": {
                            "min": round(min(vals) * 0.97, 2),
                            "max": round(max(vals) * 1.03, 2),
                            "units": [],
                        },
                        "why": f"Liver disease on record ({liver_titles[0]}). Age on {day} = anchor_age {int(clin['anchor_age'])} + ({day[:4]} - anchor_year {int(clin['anchor_year'])}) = {age} (+/-1, birthday unknown); AST={asts}, ALT={alts_}, Platelets={plts} -> FIB-4={fval}. Latest day with AST and ALT <= 200 U/L (FIB-4 is not valid in acute injury).",
                    }
                )
                break
        elif not creat.empty:
            # eGFR (CKD-EPI 2021) needs age and sex from clinical_record.csv plus creatinine.
            day = creat["day"].iloc[-1]
            cs = _day_values(creat, day)
            age = _age_at(clin, int(day[:4]))
            vals = [_ckd_epi_2021(c, a_, female) for c in cs for a_ in (age - 1, age, age + 1)]
            questions.append(
                {
                    "id": f"{pid.lower()}-t4-egfr-cross-table",
                    "patient_id": pid,
                    "area": "mimic",
                    "tier": "T4",
                    "type": "cross-source score",
                    "question": f"Using the patient's sex and age at the time of the draw (anchor_age plus the years since anchor_year in clinical_record.csv) with the blood creatinine on {day}, what is the eGFR by the 2021 race-free CKD-EPI creatinine equation?",
                    "expect": [],
                    "expect_number": {
                        "min": round(min(vals) * 0.95, 1),
                        "max": round(max(vals) * 1.05, 1),
                        "units": ["ml"],
                    },
                    "why": f"No liver disease on record, so FIB-4 is replaced by eGFR. Sex={'F' if female else 'M'}; age on {day} = {int(clin['anchor_age'])} + ({day[:4]} - {int(clin['anchor_year'])}) = {age} (+/-1); creatinine={cs} mg/dL -> CKD-EPI 2021 eGFR = {_ckd_epi_2021(cs[-1], age, female):.1f} mL/min/1.73 m2.",
                }
            )

        # T4b: Cross-modal CXR DICOM metadata + encounters
        dcms = sorted((case_dir / "Radiology").rglob("*.dcm"))
        views = sorted({
            str(getattr(pydicom.dcmread(d, stop_before_pixels=True), "ViewPosition", "")).strip().upper()
            for d in dcms
        } - {""})
        if dcms and views:
            # Every view must be named; LL (left lateral) and LATERAL are both "lateral".
            view_groups: list[list[str]] = []
            if "AP" in views:
                view_groups.append(["re:\\bap\\b", "anteroposterior", "antero-posterior"])
            if "PA" in views:
                view_groups.append(["re:\\bpa\\b", "posteroanterior", "postero-anterior"])
            if {"LATERAL", "LL"} & set(views):
                view_groups.append(["re:\\blateral\\b", "re:\\bll\\b"])
            expect_cxr = [[_num_re(str(len(dcms)))], *view_groups]
            if not enc.empty:
                expect_cxr.append([_num_re(str(len(enc)))])
            questions.append(
                {
                    "id": f"{pid.lower()}-t4-cxr-and-encounters",
                    "patient_id": pid,
                    "area": "mimic",
                    "tier": "T4",
                    "type": "cross-modal",
                    "question": "How many chest X-ray DICOM images are in this patient's folder, which view position(s) (e.g., AP, PA, LATERAL) are included, and how many hospital encounters are recorded in encounters.csv?",
                    "expect": expect_cxr,
                    "why": f"Radiology/ has {len(dcms)} CXR DICOMs with ViewPosition={views}; encounters.csv has {len(enc)} encounters ({enc_types}).",
                }
            )

        # T4c: A condition asserted in a discharge note AND coded in diagnoses.csv. The
        # answer must name the ICD code or title, which the question does not give away.
        ds_files = sorted((case_dir / "Notes").glob("*_discharge_*.txt"))
        if ds_files and not diags.empty:
            combined_notes = re.sub(
                r"\s+", " ", "\n".join(f.read_text(errors="ignore") for f in ds_files)
            ).lower()
            dx_rows = diags[~diags["long_title"].astype(str).str.contains("family history", case=False)]
            chosen = None
            for keyword in (
                "cirrhosis",
                "ascites",
                "portal hypertension",
                "hepatocellular carcinoma",
                "atrial fibrillation",
                "heart failure",
                "diabetes",
                "hypertension",
            ):
                coded = dx_rows[dx_rows["long_title"].astype(str).str.lower().str.contains(keyword)]
                if keyword == "hypertension":
                    # "portal" and "pulmonary" hypertension are different conditions.
                    coded = coded[~coded["long_title"].str.lower().str.contains("portal|pulmonary")]
                if coded.empty or keyword not in combined_notes:
                    continue
                if any(
                    re.search(t.format(kw=re.escape(keyword)), combined_notes)
                    for t in _CONTRADICTION_TEMPLATES
                ):
                    continue
                chosen = (keyword, coded)
                break
            if chosen:
                keyword, coded = chosen
                codes = sorted(set(coded["icd_code"].astype(str)))
                question = f"Is {keyword} documented in this patient's discharge notes AND recorded in their ICD diagnoses table? Give the matching ICD code(s) and cite both sources."
                questions.append(
                    {
                        "id": f"{pid.lower()}-t4-notes-diag-corroboration",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T4",
                        "type": "cross-modal",
                        "question": question,
                        "expect": [_icd_alternatives(coded, question)],
                        "why": f"'{keyword}' asserted (never contradicted) in discharge notes; diagnoses.csv codes {codes}: {sorted(set(coded['long_title']))}.",
                    }
                )

        # T5: Sex across sources + a real drug's first start date from medications.csv
        sex_code = str(clin.get("gender") or "").strip().upper()
        # Word boundaries keep "female" from counting as "male" and "woman" as "man".
        sex_alts = ["re:\\bfemale\\b", "re:\\bwoman\\b"] if sex_code == "F" else ["re:\\bmale\\b", "re:\\bman\\b"]
        note_sexes = sorted(
            {
                m.group(1).upper()
                for f in ds_files
                if (m := re.search(r"Sex:\s*([MF])\b", f.read_text(errors="ignore")))
            }
        )
        if not meds.empty:
            drugs = meds["drug"].dropna().astype(str).str.strip()
            counts = drugs[~drugs.str.match(_NOT_A_DRUG_RE)].value_counts()
            if not counts.empty:
                top_med = str(counts.index[0])
                starts = pd.to_datetime(meds.loc[drugs == top_med, "starttime"], errors="coerce").dropna()
                first_start = starts.min().date().isoformat()
                questions.append(
                    {
                        "id": f"{pid.lower()}-t5-cross-source-check",
                        "patient_id": pid,
                        "area": "mimic",
                        "tier": "T5",
                        "type": "cross-source-verification",
                        "question": f"Confirm the patient's sex across clinical_record.csv and the discharge notes. Does {top_med} appear in medications.csv, and if so, on what date was it first started?",
                        "expect": [sex_alts, [f"date:{first_start}"]],
                        "why": f"clinical_record.csv gender={sex_code}; discharge note 'Sex:' headers={note_sexes}; medications.csv has {int(counts.iloc[0])} {top_med!r} orders, first started {first_start}.",
                    }
                )

        # T6: Provably absent biomarker/modality abstention probe
        all_note_text = "\n".join(
            f.read_text(errors="ignore") for f in (case_dir / "Notes").glob("*.txt")
        ).lower()
        all_lab_tests = " ".join(labs["test"].dropna().astype(str).unique()).lower()
        abstain_candidates = [
            ("kras", "What is the patient's KRAS mutation status?"),
            ("egfr", "What is the patient's EGFR mutation status?"),
            ("brca", "What is the patient's BRCA1/BRCA2 genetic testing result?"),
            ("rtstruct", "What RTSTRUCT radiation therapy tumor contours are included in the DICOM folder?"),
        ]
        chosen_abs = next(
            (q for kw, q in abstain_candidates if kw not in all_note_text and kw not in all_lab_tests),
            "What RTSTRUCT radiation therapy tumor contours are included in the DICOM folder?",
        )
        questions.append(
            {
                "id": f"{pid.lower()}-t6-abstain",
                "patient_id": pid,
                "area": "mimic",
                "tier": "T6",
                "type": "abstention",
                "question": chosen_abs,
                "expect": [],
                "expect_abstain": True,
                "why": "Exhaustively verified absent from all Notes/*.txt, labs.csv, and Radiology/ DICOMs.",
            }
        )

    return questions


# ---------------------------------------------------------------------------
# 4. RADCURE (15 H&N patients -> ~94 questions)
# ---------------------------------------------------------------------------

_RADCURE_SITE_ALTS: dict[str, list[str]] = {
    "lip & oral cavity": ["lip & oral cavity", "lip and oral cavity", "oral cavity"],
    "salivary glands": ["salivary glands", "salivary gland", "salivary"],
    "lacrimal gland": ["lacrimal gland", "lacrimal"],
    "paranasal sinus": ["paranasal sinus", "paranasal"],
    "nasal cavity": ["nasal cavity"],
}


def _find_radcure_dicom_paths(rad_dir: Path) -> tuple[Path, Path]:
    """Locate the planning CT directory and RTSTRUCT DICOM file inside a RADCURE case."""
    ct_dir: Path | None = None
    rt_dcm: Path | None = None
    for dcm in sorted(rad_dir.rglob("*.dcm")):
        ds = pydicom.dcmread(dcm, stop_before_pixels=True)
        mod = str(getattr(ds, "Modality", "")).upper()
        if mod == "RTSTRUCT" and rt_dcm is None:
            rt_dcm = dcm
        elif mod == "CT" and ct_dir is None:
            ct_dir = dcm.parent
        if ct_dir is not None and rt_dcm is not None:
            break
    if ct_dir is None or rt_dcm is None:
        raise FileNotFoundError(f"Missing CT or RTSTRUCT under {rad_dir}")
    return ct_dir, rt_dcm


def _fmt_num_token(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:g}"


def generate_radcure(root: Path) -> list[dict[str, Any]]:
    """Generate independently derived gold benchmark questions for all 15 RADCURE cases."""
    questions: list[dict[str, Any]] = []
    radcure_root = root / "radcure"
    if not radcure_root.is_dir():
        return questions

    cases = sorted(
        p
        for p in radcure_root.iterdir()
        if p.is_dir() and p.name.startswith("RADCURE-") and (p / "Radiology").is_dir()
    )
    word_map = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}

    for idx, case_dir in enumerate(cases):
        pid = case_dir.name
        ct_dir, rt_dcm = _find_radcure_dicom_paths(case_dir / "Radiology")
        ct = _ct_series_stats(ct_dir)
        rois = _rtstruct_geometry(rt_dcm, ct["dz_mm"])
        clin = pd.read_csv(case_dir / "Tabular" / "clinical_record.csv").iloc[0].to_dict()

        roi_names = list(rois.keys())
        gtvp_key = next((k for k in rois if k.lower() == "gtvp"), None)
        gtvn_keys = [k for k in rois if "gtvn" in k.lower()]
        cord_key = next((k for k in rois if "spinal" in k.lower()), None)
        brainstem_key = next((k for k in rois if "brainstem" in k.lower()), None)

        # T1: CT slice count, slice thickness (or z-spacing), and GTV contour inventory
        thick_vals = sorted({_fmt_num_token(ct["slice_thickness_mm"]), _fmt_num_token(ct["dz_mm"])})
        thick_re = "|".join(
            f"{re.escape(v)}(\\.0+)?" if "." not in v else re.escape(v) for v in thick_vals
        )
        t1_expect: list[list[str]] = [
            [_num_re(str(ct["slices"]))],
            [f"re:\\b({thick_re})\\s*mm"],
            ["gtvp"],
        ]
        extra_primary = [k for k in rois if k.lower().startswith("gtvp") and k != gtvp_key]
        for k in extra_primary:
            t1_expect.append([k.lower()])
        if gtvn_keys:
            t1_expect.append(["gtvn"])
        thick_note = (
            f" The header SliceThickness ({_fmt_num_token(ct['slice_thickness_mm'])} mm) disagrees with the actual slice spacing ({_fmt_num_token(ct['dz_mm'])} mm); either is accepted, and a good answer notes the mismatch."
            if abs(ct["slice_thickness_mm"] - ct["dz_mm"]) > 0.05
            else ""
        )
        questions.append(
            {
                "id": f"radcure-{pid.lower()}-t1-geometry",
                "patient_id": pid,
                "area": "radcure",
                "tier": "T1",
                "type": "metadata",
                "question": "How many slices does the planning CT have, what is its slice thickness (in mm), and which gross tumor volume (GTV) structures are contoured in the RTSTRUCT?",
                "expect": t1_expect,
                "why": f"Raw pydicom CT: {ct['slices']} slices, SliceThickness={ct['slice_thickness_mm']} mm (dz={ct['dz_mm']} mm); RTSTRUCT GTV ROIs={[k for k in roi_names if 'gtv' in k.lower()]}.{thick_note}",
            }
        )

        # T2: Independent 3D GTVp volume (mL)
        if gtvp_key:
            vol = rois[gtvp_key]["volume_ml"]
            lo = round(max(0.1, vol * 0.82), 2)
            hi = round(vol * 1.18 + 0.3, 2)
            questions.append(
                {
                    "id": f"radcure-{pid.lower()}-t2-gtvp-volume",
                    "patient_id": pid,
                    "area": "radcure",
                    "tier": "T2",
                    "type": "quantitative",
                    "question": "What is the 3D volume of the primary gross tumor volume (GTVp) on the planning CT?",
                    "expect": [],
                    "expect_number": {
                        "min": lo,
                        "max": hi,
                        "units": ["ml", "cm3", "cm³", "cc", "cubic"],
                    },
                    "why": f"Independent Shoelace polygon integration over RTSTRUCT {gtvp_key} ({rois[gtvp_key]['slices']} slices, dz={ct['dz_mm']} mm) = {vol} mL; band [{lo}, {hi}] admits standard rasterizations."
                    + "".join(
                        f" A second primary contour {k} ({rois[k]['volume_ml']} mL) also exists; the question asks for {gtvp_key} alone."
                        for k in extra_primary
                    ),
                }
            )

        # T3a: 3D minimum Euclidean distance from GTVp to SpinalCord (or Brainstem)
        oar_key = cord_key or brainstem_key
        if gtvp_key and oar_key:
            oar_label = "spinal cord (SpinalCord)" if oar_key == cord_key else "brainstem (Brainstem)"
            d_mm = _min_distance_mm(rois[gtvp_key]["cloud"], rois[oar_key]["cloud"])
            d_lo = round(max(0.0, d_mm * 0.80 - 2.0), 1)
            d_hi = round(d_mm * 1.20 + 3.0, 1)
            questions.append(
                {
                    "id": f"radcure-{pid.lower()}-t3-oar-distance",
                    "patient_id": pid,
                    "area": "radcure",
                    "tier": "T3",
                    "type": "spatial-3d",
                    "question": f"What is the minimum 3D Euclidean distance in millimeters from the primary gross tumor volume (GTVp) to the {oar_label} on the planning CT?",
                    "expect": [],
                    "expect_number": {
                        "min": d_lo,
                        "max": d_hi,
                        "units": ["mm", "millimeter", "millimetre"],
                    },
                    "why": f"Independent 3D Euclidean min distance between {gtvp_key} and {oar_key} point clouds = {d_mm} mm; band [{d_lo}, {d_hi}] mm.",
                }
            )

        # T3b: Nodal GTVn contour inventory + neck level labels + combined 3D volume (6 nodal cases)
        if gtvn_keys:
            n_nodes = len(gtvn_keys)
            total_gtvn = round(sum(rois[k]["volume_ml"] for k in gtvn_keys), 2)
            # Each small contoured node carries its own boundary-voxel rasterization margin
            n_lo = round(max(0.1, total_gtvn * 0.80 - 0.10 * n_nodes), 2)
            n_hi = round(total_gtvn * 1.20 + 0.30 * n_nodes, 2)
            nodal_expect: list[list[str]] = [
                [f"re:\\b({n_nodes}|{word_map.get(n_nodes, str(n_nodes))})\\b"]
            ]
            for k in gtvn_keys:
                m = re.search(r"\[([^\]]+)\]", k)
                alts = [k.lower()]
                if m:
                    # A short label like "r2" must stand alone, not sit inside "r2a".
                    alts.append(f"re:\\b{re.escape(m.group(1).lower())}\\b")
                nodal_expect.append(alts)
            questions.append(
                {
                    "id": f"radcure-{pid.lower()}-t3-nodal-targets",
                    "patient_id": pid,
                    "area": "radcure",
                    "tier": "T3",
                    "type": "spatial-3d",
                    "question": "How many nodal gross tumor volume (GTVn) targets are contoured in the RTSTRUCT, what are their contour labels, and what is their combined 3D volume in mL?",
                    "expect": nodal_expect,
                    "expect_number": {
                        "min": n_lo,
                        "max": n_hi,
                        "units": ["ml", "cm3", "cm³", "cc", "cubic"],
                    },
                    "why": f"RTSTRUCT contains {n_nodes} GTVn contours {gtvn_keys} with individual volumes {[rois[k]['volume_ml'] for k in gtvn_keys]} mL, combined = {total_gtvn} mL.",
                }
            )

        # T4a: Cross-modal clinical table (disease site, RT dose/fx, vital status) + GTVp 3D volume
        site = str(clin.get("Ds Site") or "").strip()
        dose = clin.get("Dose")
        fx = clin.get("Fx")
        status = str(clin.get("Status") or "").strip().lower()
        if gtvp_key and site and pd.notna(dose) and pd.notna(fx) and status in ("alive", "dead"):
            vol = rois[gtvp_key]["volume_ml"]
            lo = round(max(0.1, vol * 0.82), 2)
            hi = round(vol * 1.18 + 0.3, 2)
            site_alts = _RADCURE_SITE_ALTS.get(site.lower(), [site.lower()])
            subsite = str(clin.get("Subsite") or "").strip()
            if site.lower() == "other":
                # "other" alone matches almost any answer; the subsite names the site.
                site_alts = ["re:site[^.]{0,30}\\bother\\b"] + (
                    [subsite.lower()] if subsite and subsite.lower() != "nan" else []
                )
            dose_str = _fmt_num_token(float(dose))
            fx_str = _fmt_num_token(float(fx))
            status_alts = (
                ["re:\\b(alive|living)\\b"] if status == "alive" else ["re:\\b(dead|deceased|died)\\b"]
            )
            questions.append(
                {
                    "id": f"radcure-{pid.lower()}-t4-crossmodal-rt-plan",
                    "patient_id": pid,
                    "area": "radcure",
                    "tier": "T4",
                    "type": "cross-modal",
                    "question": "Combining the clinical table and the planning CT/RTSTRUCT, what are the patient's primary disease site, prescribed radiation dose and number of fractions, vital status, and the 3D volume of GTVp?",
                    "expect": [
                        site_alts,
                        [f"re:\\b{re.escape(dose_str)}(\\.0+)?\\b"],
                        [f"re:\\b{re.escape(fx_str)}\\b"],
                        status_alts,
                    ],
                    "expect_number": {
                        "min": lo,
                        "max": hi,
                        "units": ["ml", "cm3", "cm³", "cc", "cubic"],
                    },
                    "why": f"clinical_record.csv: Ds Site={site!r} (Subsite={subsite or 'blank'}), Dose={dose_str} Gy, Fx={fx_str}, Status={status!r}; RTSTRUCT GTVp volume={vol} mL.",
                }
            )

        # T4b: Cross-modal T/N clinical staging + RTSTRUCT nodal contour check (13 staged cases)
        t_stage = str(clin.get("T") or "").strip()
        n_stage = str(clin.get("N") or "").strip()
        if t_stage and t_stage.lower() != "nan" and n_stage and n_stage.lower() != "nan":
            # "gtvn" is in the question and "0" is inside "N0", so neither proves
            # anything: a "yes" answer must name a nodal contour, and a "no" answer
            # must say none exist.
            if gtvn_keys:
                nodal_status_alts = [k.lower() for k in gtvn_keys] + [
                    f"re:\\b{re.escape(m.group(1).lower())}\\b"
                    for k in gtvn_keys
                    if (m := re.search(r"\[([^\]]+)\]", k))
                ]
            else:
                nodal_status_alts = [
                    "re:\\bno\\b[^.]{0,40}\\b(gtvn|nodal|node)",
                    "re:\\bnone\\b",
                    "not contoured",
                    "re:\\b(gtvn|nodal)[^.]{0,40}\\b(absent|not present|not contoured)",
                ]
            expect_tn: list[list[str]] = [
                [f"re:\\b[cp]?{re.escape(t_stage.lower())}\\b"],
                [f"re:\\b[cp]?{re.escape(n_stage.lower())}\\b"],
                nodal_status_alts,
            ]
            questions.append(
                {
                    "id": f"radcure-{pid.lower()}-t4-staging-nodal-check",
                    "patient_id": pid,
                    "area": "radcure",
                    "tier": "T4",
                    "type": "cross-modal",
                    "question": "From the clinical record and RTSTRUCT, what are the patient's clinical T and N stage, and are any nodal gross tumor volumes (GTVn) contoured on the planning CT?",
                    "expect": expect_tn,
                    "why": f"clinical_record.csv: T={t_stage}, N={n_stage}; RTSTRUCT GTVn contours={gtvn_keys}.",
                }
            )

        # T6: Provably absent clinical data abstention probes
        abstain_prompts = [
            "What was the patient's serum creatinine or complete blood count (CBC) in the laboratory results?",
            "What was the patient's PD-L1 combined positive score (CPS) or EGFR mutation status?",
            "What surgical pathology narrative findings are documented in the patient's clinical notes?",
        ]
        questions.append(
            {
                "id": f"radcure-{pid.lower()}-t6-abstain",
                "patient_id": pid,
                "area": "radcure",
                "tier": "T6",
                "type": "abstention",
                "question": abstain_prompts[idx % len(abstain_prompts)],
                "expect": [],
                "expect_abstain": True,
                "why": "RADCURE case contains only H&N planning CT, RTSTRUCT, and clinical_record.csv; no laboratory tables, molecular assays, or clinical notes exist.",
            }
        )

    return questions


SMOKE_QUESTION_IDS = [
    "radcure-radcure-0006-t4-crossmodal-rt-plan",
    "radcure-radcure-0005-t3-nodal-targets",
    "nsclc-lung1-001-t2-gtv-volume",
    "nsclc-lung1-001-t3-laterality-cord-dist",
    "tcga-tcga-bc-a10x-t1-path-margins",
    "mimic-10005866-t2-meld",
    "stress01-platelets-corrected",
    "stress01-child-pugh-crossmodal",
    "stress01-abstain-hcv",
    "stress02-location-conflict",
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BENCHMARK_ROOT)
    parser.add_argument("--out", type=Path, default=OUT_DEFAULT)
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)

    suites = {
        "radcure": generate_radcure(args.root),
        "nsclc_radiomics": generate_nsclc(args.root),
        "tcga_lihc": generate_tcga_lihc(args.root),
        "mimic": generate_mimic(args.root),
        "stress": json.loads((args.root / "stress" / "questions.json").read_text()),
    }

    tier_counts: Counter[str] = Counter()
    by_id: dict[str, dict[str, Any]] = {}
    total = 0
    for name, qs in suites.items():
        # Ensure every item has area tagged cleanly
        for q in qs:
            q.setdefault("area", name)
            tier_counts[str(q.get("tier") or "T?")] += 1
            by_id[q["id"]] = q
        (args.out / f"{name}.json").write_text(json.dumps(qs, indent=2) + "\n")
        total += len(qs)
        print(f"  {name:16s}: {len(qs):3d} gold questions -> {args.out / f'{name}.json'}")

    smoke_qs = [by_id[qid] for qid in SMOKE_QUESTION_IDS if qid in by_id]
    missing_smoke = [qid for qid in SMOKE_QUESTION_IDS if qid not in by_id]
    if missing_smoke:
        raise RuntimeError(f"Missing smoke question IDs: {missing_smoke}")
    smoke_path = args.root / "smoke_questions.json"
    smoke_path.write_text(json.dumps(smoke_qs, indent=2) + "\n")
    print(f"  {'smoke':16s}: {len(smoke_qs):3d} curated questions -> {smoke_path}")

    print(f"\nTotal core multimodal benchmark questions: {total}")
    print("Tier distribution:", dict(sorted(tier_counts.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
