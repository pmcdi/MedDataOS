"""Curate 15 TCGA-LIHC patients with TCIA 3D CT/MR DICOM + GDC Pathology PDF + GDC Clinical CSVs.

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.tcga_lihc --count 15
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

NBIA_BASE = "https://services.cancerimagingarchive.net/nbia-api/services/v1"
GDC_BASE = "https://api.gdc.cancer.gov"
DEFAULT_OUT = Path("data/benchmark/tcga_lihc")
RAW_CACHE = Path("data/benchmark/_raw/tcga_lihc")


def fetch_json(client: httpx.Client, url: str, params: dict[str, Any] | None = None) -> Any:
    for attempt in range(4):
        try:
            resp = client.get(url, params=params, timeout=120.0)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            if attempt == 3:
                raise
            print(f"  retry {attempt + 1} for {url}: {exc}")
            time.sleep(2.0 * (attempt + 1))
    return None


def fetch_gdc_pathology_reports(client: httpx.Client) -> dict[str, list[dict[str, Any]]]:
    """Query NCI GDC for all TCGA-LIHC Pathology Report PDFs keyed by submitter_id."""
    cache = RAW_CACHE / "gdc_path_reports.json"
    if cache.exists():
        return json.loads(cache.read_text())

    filters = {
        "op": "and",
        "content": [
            {"op": "in", "content": {"field": "cases.project.project_id", "value": ["TCGA-LIHC"]}},
            {"op": "in", "content": {"field": "data_type", "value": ["Pathology Report"]}},
        ],
    }
    data = fetch_json(
        client,
        f"{GDC_BASE}/files",
        {
            "filters": json.dumps(filters),
            "fields": "file_id,file_name,file_size,data_format,cases.submitter_id,cases.case_id",
            "size": 1000,
        },
    )
    by_patient: dict[str, list[dict[str, Any]]] = {}
    for hit in data.get("data", {}).get("hits", []):
        for case in hit.get("cases", []):
            pid = case.get("submitter_id")
            if pid:
                by_patient.setdefault(pid, []).append(
                    {
                        "file_id": hit["file_id"],
                        "file_name": hit["file_name"],
                        "file_size": hit.get("file_size"),
                        "case_id": case.get("case_id"),
                    }
                )
    cache.write_text(json.dumps(by_patient, indent=2))
    return by_patient


def fetch_gdc_clinical_cases(client: httpx.Client) -> dict[str, dict[str, Any]]:
    """Query NCI GDC for TCGA-LIHC clinical/demographic/diagnosis/treatment/follow-up data."""
    cache = RAW_CACHE / "gdc_clinical.json"
    if cache.exists():
        return json.loads(cache.read_text())

    filters = {
        "op": "in",
        "content": {"field": "project.project_id", "value": ["TCGA-LIHC"]},
    }
    data = fetch_json(
        client,
        f"{GDC_BASE}/cases",
        {
            "filters": json.dumps(filters),
            "expand": "demographic,diagnoses,diagnoses.treatments,exposures,follow_ups",
            "size": 1000,
        },
    )
    by_patient: dict[str, dict[str, Any]] = {}
    for hit in data.get("data", {}).get("hits", []):
        pid = hit.get("submitter_id")
        if pid:
            by_patient[pid] = hit
    cache.write_text(json.dumps(by_patient, indent=2))
    return by_patient


def pick_diagnostic_series(series: list[dict[str, Any]], max_series: int = 4) -> list[dict[str, Any]]:
    """Pick up to `max_series` clean diagnostic CT/MR series (avoiding tiny scouts/localizers)."""
    good = [
        s for s in series
        if (s.get("Modality") or "").upper() in ("CT", "MR")
        and 20 <= int(s.get("ImageCount") or 0) <= 500
        and "scout" not in (s.get("SeriesDescription") or "").lower()
        and "localizer" not in (s.get("SeriesDescription") or "").lower()
        and "loc" != (s.get("SeriesDescription") or "").strip().lower()
    ]
    # Prefer CT first, then MR, sorted by descending slice count (diagnostic volume)
    cts = sorted(
        [s for s in good if (s.get("Modality") or "").upper() == "CT"],
        key=lambda s: int(s.get("ImageCount") or 0),
        reverse=True,
    )
    mrs = sorted(
        [s for s in good if (s.get("Modality") or "").upper() == "MR"],
        key=lambda s: int(s.get("ImageCount") or 0),
        reverse=True,
    )
    picked: list[dict[str, Any]] = []
    # Mix CT and MR when both exist
    if cts and mrs:
        picked.extend(cts[:2])
        picked.extend(mrs[: max_series - len(picked)])
    else:
        picked.extend((cts or mrs)[:max_series])
    return picked


def download_series_zip(client: httpx.Client, series_uid: str, dest_dir: Path) -> int:
    if dest_dir.exists() and any(dest_dir.glob("*.dcm")):
        return len(list(dest_dir.glob("*.dcm")))

    dest_dir.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        try:
            with client.stream(
                "GET",
                f"{NBIA_BASE}/getImage",
                params={"SeriesInstanceUID": series_uid},
                timeout=300.0,
            ) as resp:
                resp.raise_for_status()
                buf = io.BytesIO()
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    buf.write(chunk)
            buf.seek(0)
            with zipfile.ZipFile(buf) as zf:
                dcms = [m for m in zf.namelist() if m.lower().endswith(".dcm")]
                for m in dcms:
                    (dest_dir / Path(m).name).write_bytes(zf.read(m))
                return len(dcms)
        except Exception as exc:  # noqa: BLE001
            if attempt == 3:
                raise
            print(f"  retry {attempt + 1} series {series_uid}: {exc}")
            time.sleep(3.0 * (attempt + 1))
    return 0


def download_gdc_file(client: httpx.Client, file_id: str, dest: Path) -> int:
    if dest.exists() and dest.stat().st_size > 0:
        return dest.stat().st_size
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        try:
            resp = client.get(f"{GDC_BASE}/data/{file_id}", timeout=180.0, follow_redirects=True)
            resp.raise_for_status()
            dest.write_bytes(resp.content)
            return len(resp.content)
        except Exception as exc:  # noqa: BLE001
            if attempt == 3:
                raise
            print(f"  retry {attempt + 1} GDC file {file_id}: {exc}")
            time.sleep(2.0 * (attempt + 1))
    return 0


def write_clinical_tables(case_data: dict[str, Any], tab_dir: Path) -> list[str]:
    """Flatten GDC clinical JSON into clean MedDataOS-friendly CSVs."""
    tab_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    demo = case_data.get("demographic") or {}
    diags = case_data.get("diagnoses") or []
    diag = diags[0] if diags else {}
    exps = case_data.get("exposures") or []
    exp = exps[0] if exps else {}

    record = {
        "patient_id": case_data.get("submitter_id"),
        "disease_type": case_data.get("disease_type"),
        "primary_site": case_data.get("primary_site"),
        "gender": demo.get("gender"),
        "race": demo.get("race"),
        "ethnicity": demo.get("ethnicity"),
        "vital_status": demo.get("vital_status"),
        "year_of_birth": demo.get("year_of_birth"),
        "days_to_death": demo.get("days_to_death"),
        "age_at_diagnosis_days": diag.get("age_at_diagnosis"),
        "age_at_diagnosis_years": (
            round(diag["age_at_diagnosis"] / 365.25, 1)
            if isinstance(diag.get("age_at_diagnosis"), (int, float))
            else ""
        ),
        "primary_diagnosis": diag.get("primary_diagnosis"),
        "ajcc_pathologic_stage": diag.get("ajcc_pathologic_stage"),
        "ajcc_pathologic_t": diag.get("ajcc_pathologic_t"),
        "ajcc_pathologic_n": diag.get("ajcc_pathologic_n"),
        "ajcc_pathologic_m": diag.get("ajcc_pathologic_m"),
        "tumor_grade": diag.get("tumor_grade"),
        "morphology": diag.get("morphology"),
        "tissue_or_organ_of_origin": diag.get("tissue_or_organ_of_origin"),
        "prior_malignancy": diag.get("prior_malignancy"),
        "year_of_diagnosis": diag.get("year_of_diagnosis"),
        "days_to_last_follow_up": diag.get("days_to_last_follow_up"),
        "alcohol_history": exp.get("alcohol_history"),
        "bmi": exp.get("bmi"),
        "weight_kg": exp.get("weight"),
        "height_cm": exp.get("height"),
    }
    rec_path = tab_dir / "clinical_record.csv"
    with rec_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(record.keys()))
        w.writeheader()
        w.writerow({k: ("" if v is None else v) for k, v in record.items()})
    written.append(rec_path.name)

    treatments = []
    for d in diags:
        for t in d.get("treatments") or []:
            treatments.append(
                {
                    "treatment_type": t.get("treatment_type"),
                    "treatment_or_therapy": t.get("treatment_or_therapy"),
                    "therapeutic_agents": t.get("therapeutic_agents"),
                    "treatment_intent_type": t.get("treatment_intent_type"),
                    "initial_disease_status": t.get("initial_disease_status"),
                    "days_to_treatment_start": t.get("days_to_treatment_start"),
                    "days_to_treatment_end": t.get("days_to_treatment_end"),
                }
            )
    if treatments:
        t_path = tab_dir / "treatments.csv"
        with t_path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(treatments[0].keys()))
            w.writeheader()
            for row in treatments:
                w.writerow({k: ("" if v is None else v) for k, v in row.items()})
        written.append(t_path.name)

    follow_ups = []
    for fu in case_data.get("follow_ups") or []:
        follow_ups.append(
            {
                "days_to_follow_up": fu.get("days_to_follow_up"),
                "disease_response": fu.get("disease_response"),
                "progression_or_recurrence": fu.get("progression_or_recurrence"),
                "days_to_recurrence": fu.get("days_to_recurrence"),
                "ecog_performance_status": fu.get("ecog_performance_status"),
                "karnofsky_performance_status": fu.get("karnofsky_performance_status"),
                "bmi": fu.get("bmi"),
                "weight": fu.get("weight"),
                "height": fu.get("height"),
            }
        )
    if follow_ups:
        fu_path = tab_dir / "follow_ups.csv"
        with fu_path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(follow_ups[0].keys()))
            w.writeheader()
            for row in follow_ups:
                w.writerow({k: ("" if v is None else v) for k, v in row.items()})
        written.append(fu_path.name)

    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=15)
    parser.add_argument("--max-series", type=int, default=4)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    RAW_CACHE.mkdir(parents=True, exist_ok=True)

    with httpx.Client(headers={"User-Agent": "MedDataOS-Benchmark-Curator/1.0"}) as client:
        series_cache = RAW_CACHE / "tcga_lihc_series.json"
        if series_cache.exists():
            series_list = json.loads(series_cache.read_text())
        else:
            print("[tcga-lihc] querying TCIA NBIA series catalog...")
            series_list = fetch_json(
                client,
                f"{NBIA_BASE}/getSeries",
                {"Collection": "TCGA-LIHC", "format": "json"},
            )
            series_cache.write_text(json.dumps(series_list))
        print(f"[tcga-lihc] {len(series_list)} TCIA series indexed")

        path_reports = fetch_gdc_pathology_reports(client)
        clinical_cases = fetch_gdc_clinical_cases(client)
        print(
            f"[tcga-lihc] GDC: {len(path_reports)} patients with path PDFs, "
            f"{len(clinical_cases)} clinical cases"
        )

        by_patient: dict[str, list[dict[str, Any]]] = {}
        for s in series_list:
            pid = s.get("PatientID", "")
            if pid:
                by_patient.setdefault(pid, []).append(s)

        # Intersect TCIA diagnostic imaging + GDC path PDF + GDC clinical record
        candidates: list[dict[str, Any]] = []
        for pid in sorted(by_patient):
            if pid not in path_reports or pid not in clinical_cases:
                continue
            picked = pick_diagnostic_series(by_patient[pid], max_series=args.max_series)
            if not picked:
                continue
            mods = sorted({(s.get("Modality") or "").upper() for s in picked})
            # Prefer patients with both CT & MR, or rich CT + stage/grade populated
            diag = (clinical_cases[pid].get("diagnoses") or [{}])[0]
            score = (
                (10 if len(mods) >= 2 else 0)
                + (3 if diag.get("ajcc_pathologic_stage") else 0)
                + (2 if diag.get("tumor_grade") else 0)
                + (2 if clinical_cases[pid].get("follow_ups") else 0)
                + min(len(picked), 4)
            )
            candidates.append(
                {
                    "patient_id": pid,
                    "score": score,
                    "modalities": mods,
                    "series": picked,
                    "path_pdfs": path_reports[pid],
                    "clinical": clinical_cases[pid],
                }
            )

        # Always prioritize TCGA-DD-A4NF if present, then top-scoring diverse cases
        candidates.sort(
            key=lambda c: (c["patient_id"] != "TCGA-DD-A4NF", -c["score"], c["patient_id"])
        )
        selected = candidates[: args.count]
        print(f"[tcga-lihc] selected {len(selected)} complete multimodal patients")

        manifest: list[dict[str, Any]] = []
        for item in selected:
            pid = item["patient_id"]
            case_dir = args.out / pid
            print(
                f"  -> {pid} (mods={item['modalities']}, "
                f"series={len(item['series'])}, pdfs={len(item['path_pdfs'])})"
            )

            # 1. Pathology PDF(s)
            pdf_files = []
            for pdf in item["path_pdfs"]:
                fname = pdf["file_name"]
                if not fname.lower().endswith(".pdf"):
                    fname += ".pdf"
                dest = case_dir / "Clinical" / fname
                size = download_gdc_file(client, pdf["file_id"], dest)
                pdf_files.append({"file_name": fname, "bytes": size})

            # 2. Clinical CSVs
            tables = write_clinical_tables(item["clinical"], case_dir / "Tabular")

            # 3. Bounded CT/MR DICOM series
            series_meta = []
            for s in item["series"]:
                mod = (s.get("Modality") or "IMG").upper()
                sdate = str(s.get("StudyDate") or "NA")
                uid = s["SeriesInstanceUID"]
                sdir = case_dir / "Radiology" / f"{mod}_{sdate}_{uid[-6:]}"
                n_dcm = download_series_zip(client, uid, sdir)
                series_meta.append(
                    {
                        "modality": mod,
                        "study_date": sdate,
                        "series_uid": uid,
                        "description": s.get("SeriesDescription"),
                        "slices": n_dcm,
                    }
                )

            manifest.append(
                {
                    "patient_id": pid,
                    "modalities": item["modalities"],
                    "pathology_pdfs": pdf_files,
                    "tables": tables,
                    "dicom_series": series_meta,
                }
            )

        (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
        print(f"[tcga-lihc] done -> {args.out / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
