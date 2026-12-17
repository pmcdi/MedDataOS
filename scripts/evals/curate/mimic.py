"""Select and assemble 12 high-signal multimodal MIMIC-IV (+ Note + CXR) patient folders.

Stage 1 (after user downloads core PhysioNet CSV.gz files to data/raw_physionet/):
    .pixi/envs/default/bin/python -m scripts.evals.curate.mimic select --count 12

Stage 2 (after user runs wget -i data/raw_physionet/cxr_12patients_urls.txt):
    .pixi/envs/default/bin/python -m scripts.evals.curate.mimic assemble
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

import pandas as pd

RAW_DEFAULT = Path("data/raw_physionet")
OUT_DEFAULT = Path("data/benchmark/mimic")

# Core lab names needed for MELD, ALBI, Child-Pugh, FIB-4, and longitudinal trends
CORE_LAB_TARGETS: dict[str, tuple[str, ...]] = {
    "bilirubin_total": ("bilirubin, total",),
    "albumin": ("albumin",),
    "inr": ("inr(pt)",),
    "creatinine": ("creatinine",),
    "platelets": ("platelet count",),
    "ast": ("asparate aminotransferase (ast)", "aspartate aminotransferase (ast)"),
    "alt": ("alanine aminotransferase (alt)",),
}

# Liver disease / cirrhosis / HCC / oncology ICD prefixes (prioritized for clinical score relevance)
PRIORITY_ICD_PREFIXES = ("K70", "K71", "K72", "K73", "K74", "K75", "K76", "C22", "571", "572", "155")


def resolve_core_lab_itemids(d_labitems_path: Path) -> dict[int, str]:
    """Map MIMIC-IV d_labitems itemids for core blood labs -> canonical name."""
    df = pd.read_csv(d_labitems_path)
    mapping: dict[int, str] = {}
    for _, row in df.iterrows():
        label = str(row.get("label") or "").strip().lower()
        fluid = str(row.get("fluid") or "").strip().lower()
        if fluid != "blood":
            continue
        itemid = int(row["itemid"])
        for key, aliases in CORE_LAB_TARGETS.items():
            if label in aliases:
                mapping[itemid] = key
    return mapping


def cmd_select(raw_dir: Path, count: int, cxr_version: str) -> int:
    hosp = raw_dir / "hosp"
    note = raw_dir / "note"
    cxr = raw_dir / "cxr"

    required = [
        hosp / "patients.csv.gz",
        hosp / "admissions.csv.gz",
        hosp / "d_labitems.csv.gz",
        hosp / "labevents.csv.gz",
        note / "discharge.csv.gz",
        note / "radiology.csv.gz",
        cxr / "cxr-record-list.csv.gz",
    ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing required Stage-1 PhysioNet files: {missing}")

    print("[mimic] 1/5 indexing MIMIC-CXR record list...")
    cxr_df = pd.read_csv(cxr / "cxr-record-list.csv.gz")
    cxr_by_subj: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in cxr_df.itertuples(index=False):
        cxr_by_subj[int(row.subject_id)].append(
            {"study_id": int(row.study_id), "dicom_id": str(row.dicom_id), "path": str(row.path)}
        )
    cxr_subjects = set(cxr_by_subj.keys())
    print(f"  CXR subjects: {len(cxr_subjects):,}")

    print("[mimic] 2/5 scanning MIMIC-IV-Note (discharge & radiology)...")
    ds_counts: dict[int, int] = defaultdict(int)
    for chunk in pd.read_csv(note / "discharge.csv.gz", usecols=["subject_id"], chunksize=100_000):
        for sid in chunk["subject_id"]:
            s = int(sid)
            if s in cxr_subjects:
                ds_counts[s] += 1

    rad_counts: dict[int, int] = defaultdict(int)
    for chunk in pd.read_csv(note / "radiology.csv.gz", usecols=["subject_id"], chunksize=200_000):
        for sid in chunk["subject_id"]:
            s = int(sid)
            if s in ds_counts:
                rad_counts[s] += 1

    eligible = {s for s in ds_counts if ds_counts[s] >= 2 and rad_counts.get(s, 0) >= 2}
    print(f"  subjects with CXR + >=2 discharge + >=2 radiology notes: {len(eligible):,}")

    # Check OMR vitals (height/weight/BMI) if downloaded
    omr_path = hosp / "omr.csv.gz"
    omr_metrics: dict[int, set[str]] = defaultdict(set)
    if omr_path.exists():
        print("[mimic] 3/5 scanning OMR height/weight/vitals...")
        for chunk in pd.read_csv(omr_path, usecols=["subject_id", "result_name"], chunksize=500_000):
            sub = chunk[chunk["subject_id"].isin(eligible)]
            for row in sub.itertuples(index=False):
                name = str(row.result_name).lower()
                if "weight" in name:
                    omr_metrics[int(row.subject_id)].add("weight")
                elif "height" in name:
                    omr_metrics[int(row.subject_id)].add("height")
                elif "bmi" in name:
                    omr_metrics[int(row.subject_id)].add("bmi")
                elif "blood pressure" in name:
                    omr_metrics[int(row.subject_id)].add("bp")
        with_omr = {s for s in eligible if {"weight", "height"}.issubset(omr_metrics[s])}
        if len(with_omr) >= count * 3:
            eligible = with_omr
        print(f"  candidates after OMR height+weight filter: {len(eligible):,}")

    # Check diagnoses for liver/cirrhosis/oncology priority
    priority_subjects: set[int] = set()
    diag_path = hosp / "diagnoses_icd.csv.gz"
    if diag_path.exists():
        for chunk in pd.read_csv(
            diag_path, usecols=["subject_id", "icd_code"], dtype={"icd_code": str}, chunksize=500_000
        ):
            sub = chunk[chunk["subject_id"].isin(eligible)]
            for row in sub.itertuples(index=False):
                code = str(row.icd_code or "").upper()
                if code.startswith(PRIORITY_ICD_PREFIXES):
                    priority_subjects.add(int(row.subject_id))
        print(f"  hepatobiliary/cirrhosis/oncology priority candidates: {len(priority_subjects):,}")

    print("[mimic] 4/5 streaming labevents.csv.gz for longitudinal core lab coverage...")
    item_map = resolve_core_lab_itemids(hosp / "d_labitems.csv.gz")
    core_itemids = set(item_map.keys())
    lab_dates: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    total_lab_rows: dict[int, int] = defaultdict(int)

    for chunk in pd.read_csv(
        hosp / "labevents.csv.gz",
        usecols=["subject_id", "itemid", "charttime", "valuenum"],
        chunksize=1_000_000,
    ):
        sub = chunk[chunk["subject_id"].isin(eligible)]
        if sub.empty:
            continue
        for sid, cnt in sub["subject_id"].value_counts().items():
            total_lab_rows[int(sid)] += int(cnt)
        core = sub[sub["itemid"].isin(core_itemids) & sub["valuenum"].notna()]
        for row in core.itertuples(index=False):
            key = item_map[int(row.itemid)]
            day = str(row.charttime)[:10]
            lab_dates[int(row.subject_id)][key].add(day)

    print("[mimic] 5/5 ranking and selecting top patients...")
    patients_df = pd.read_csv(hosp / "patients.csv.gz").set_index("subject_id")
    scored: list[dict[str, Any]] = []
    for sid in eligible:
        cov = lab_dates.get(sid, {})
        distinct_core = len(cov)
        if distinct_core < 6:  # need nearly all MELD/ALBI/FIB-4 labs
            continue
        min_draws = min(len(cov.get(k, set())) for k in ("bilirubin_total", "albumin", "inr", "creatinine", "platelets"))
        if min_draws < 2:
            continue
        n_labs = total_lab_rows.get(sid, 0)
        # Keep case tables rich yet reasonably sized (avoid 30,000-row mega-ICU outliers)
        if not (150 <= n_labs <= 4000):
            continue
        n_cxr = len(cxr_by_subj[sid])
        if not (2 <= n_cxr <= 12):
            continue
        is_priority = sid in priority_subjects
        score = (
            (20 if is_priority else 0)
            + distinct_core * 5
            + min(min_draws, 6) * 3
            + min(ds_counts[sid], 5) * 2
            + min(rad_counts[sid], 8)
            + (4 if {"weight", "height", "bp"}.issubset(omr_metrics[sid]) else 0)
        )
        pinfo = patients_df.loc[sid] if sid in patients_df.index else {}
        scored.append(
            {
                "subject_id": sid,
                "score": score,
                "priority_liver_onc": is_priority,
                "gender": str(pinfo.get("gender", "")),
                "anchor_age": int(pinfo.get("anchor_age", 0)) if pd.notna(pinfo.get("anchor_age", None)) else None,
                "core_labs_covered": sorted(cov.keys()),
                "min_core_draws": min_draws,
                "total_lab_rows": n_labs,
                "discharge_notes": ds_counts[sid],
                "radiology_notes": rad_counts[sid],
                "cxr_dicoms": n_cxr,
                "cxr_records": cxr_by_subj[sid][:4],  # cap at 4 representative CXR DICOMs per patient
            }
        )

    scored.sort(key=lambda x: (-x["score"], x["subject_id"]))

    # Balance ~8 liver/oncology + ~4 general multi-morbidity if available, balanced by sex
    selected: list[dict[str, Any]] = []
    liver_pool = [s for s in scored if s["priority_liver_onc"]]
    other_pool = [s for s in scored if not s["priority_liver_onc"]]
    n_liver = min(len(liver_pool), max(count - 4, count // 2))
    selected.extend(liver_pool[:n_liver])
    selected.extend(other_pool[: count - len(selected)])
    if len(selected) < count:
        seen = {s["subject_id"] for s in selected}
        for s in scored:
            if s["subject_id"] not in seen:
                selected.append(s)
                seen.add(s["subject_id"])
            if len(selected) >= count:
                break

    sel_path = raw_dir / f"selected_{len(selected)}_patients.json"
    sel_path.write_text(json.dumps(selected, indent=2))

    # Generate minimal Stage-2 wget URL list for ONLY these patients' selected CXR DICOMs
    urls: list[str] = []
    for item in selected:
        for rec in item["cxr_records"]:
            rel = rec["path"].lstrip("/")
            urls.append(f"https://physionet.org/files/mimic-cxr/{cxr_version}/{rel}")

    urls_path = raw_dir / "cxr_12patients_urls.txt"
    urls_path.write_text("\n".join(urls) + "\n")
    print(f"\n[mimic] Selected {len(selected)} patients -> {sel_path}")
    print(f"[mimic] Stage-2 targeted CXR list ({len(urls)} DICOMs) -> {urls_path}")
    for s in selected:
        print(
            f"  MIMIC-{s['subject_id']}: priority={s['priority_liver_onc']}, "
            f"labs={s['total_lab_rows']}, ds={s['discharge_notes']}, rad={s['radiology_notes']}, "
            f"cxr={len(s['cxr_records'])}"
        )
    return 0


def cmd_assemble(raw_dir: Path, out_dir: Path) -> int:
    sel_files = sorted(raw_dir.glob("selected_*_patients.json"))
    if not sel_files:
        raise FileNotFoundError(f"Run `select` first; no selected_*_patients.json in {raw_dir}")
    selected = json.loads(sel_files[-1].read_text())
    target_ids = {int(item["subject_id"]) for item in selected}
    cxr_map = {int(item["subject_id"]): item["cxr_records"] for item in selected}

    hosp = raw_dir / "hosp"
    note = raw_dir / "note"
    cxr_root = raw_dir / "cxr" / "files"

    out_dir.mkdir(parents=True, exist_ok=True)
    for sid in target_ids:
        (out_dir / f"MIMIC-{sid}" / "Tabular").mkdir(parents=True, exist_ok=True)
        (out_dir / f"MIMIC-{sid}" / "Notes").mkdir(parents=True, exist_ok=True)

    # 1. Patients -> clinical_record.csv
    print("[mimic] assembling clinical_record.csv & encounters.csv...")
    patients_df = pd.read_csv(hosp / "patients.csv.gz")
    patients_sub = patients_df[patients_df["subject_id"].isin(target_ids)]
    for sid, grp in patients_sub.groupby("subject_id"):
        grp.to_csv(out_dir / f"MIMIC-{int(sid)}" / "Tabular" / "clinical_record.csv", index=False)

    # 2. Admissions -> encounters.csv
    adm_df = pd.read_csv(hosp / "admissions.csv.gz")
    adm_sub = adm_df[adm_df["subject_id"].isin(target_ids)].sort_values("admittime")
    for sid, grp in adm_sub.groupby("subject_id"):
        cols = [c for c in ("hadm_id", "admittime", "dischtime", "admission_type", "admission_location", "discharge_location", "hospital_expire_flag") if c in grp.columns]
        grp[cols].to_csv(out_dir / f"MIMIC-{int(sid)}" / "Tabular" / "encounters.csv", index=False)

    # 3. Diagnoses -> diagnoses.csv
    if (hosp / "diagnoses_icd.csv.gz").exists() and (hosp / "d_icd_diagnoses.csv.gz").exists():
        print("[mimic] assembling diagnoses.csv...")
        d_diag = pd.read_csv(hosp / "d_icd_diagnoses.csv.gz")
        diag_chunks = []
        for chunk in pd.read_csv(hosp / "diagnoses_icd.csv.gz", chunksize=500_000):
            sub = chunk[chunk["subject_id"].isin(target_ids)]
            if not sub.empty:
                diag_chunks.append(sub)
        if diag_chunks:
            diag_all = pd.concat(diag_chunks, ignore_index=True).merge(
                d_diag, on=["icd_code", "icd_version"], how="left"
            )
            for sid, grp in diag_all.groupby("subject_id"):
                grp[["hadm_id", "seq_num", "icd_code", "icd_version", "long_title"]].to_csv(
                    out_dir / f"MIMIC-{int(sid)}" / "Tabular" / "diagnoses.csv", index=False
                )

    # 4. Prescriptions -> medications.csv
    if (hosp / "prescriptions.csv.gz").exists():
        print("[mimic] assembling medications.csv...")
        rx_chunks = []
        for chunk in pd.read_csv(
            hosp / "prescriptions.csv.gz",
            usecols=["subject_id", "hadm_id", "starttime", "stoptime", "drug", "dose_val_rx", "dose_unit_rx", "route"],
            chunksize=500_000,
            low_memory=False,
        ):
            sub = chunk[chunk["subject_id"].isin(target_ids)]
            if not sub.empty:
                rx_chunks.append(sub)
        if rx_chunks:
            rx_all = pd.concat(rx_chunks, ignore_index=True).sort_values("starttime")
            for sid, grp in rx_all.groupby("subject_id"):
                grp.drop(columns=["subject_id"]).to_csv(
                    out_dir / f"MIMIC-{int(sid)}" / "Tabular" / "medications.csv", index=False
                )

    # 5. OMR -> vitals.csv (clean long + pivoted wide)
    if (hosp / "omr.csv.gz").exists():
        print("[mimic] assembling vitals.csv from OMR...")
        omr_chunks = []
        for chunk in pd.read_csv(hosp / "omr.csv.gz", chunksize=500_000):
            sub = chunk[chunk["subject_id"].isin(target_ids)]
            if not sub.empty:
                omr_chunks.append(sub)
        if omr_chunks:
            omr_all = pd.concat(omr_chunks, ignore_index=True).sort_values("chartdate")
            for sid, grp in omr_all.groupby("subject_id"):
                rows_by_date: dict[str, dict[str, Any]] = defaultdict(dict)
                for r in grp.itertuples(index=False):
                    d = str(r.chartdate)[:10]
                    name = str(r.result_name).lower()
                    val = str(r.result_value).strip()
                    rows_by_date[d]["date"] = d
                    if "weight" in name:
                        try:
                            # MIMIC OMR Weight (Lbs) -> convert cleanly to kg alongside raw lbs
                            lbs = float(val)
                            rows_by_date[d]["weight_lbs"] = round(lbs, 1)
                            rows_by_date[d]["weight_kg"] = round(lbs * 0.45359237, 1)
                        except ValueError:
                            pass
                    elif "height" in name:
                        try:
                            inches = float(val)
                            rows_by_date[d]["height_in"] = round(inches, 1)
                            rows_by_date[d]["height_cm"] = round(inches * 2.54, 1)
                        except ValueError:
                            pass
                    elif "bmi" in name:
                        rows_by_date[d]["bmi_recorded"] = val
                    elif "blood pressure" in name and "/" in val:
                        parts = val.split("/", 1)
                        rows_by_date[d]["systolic_bp"] = parts[0].strip()
                        rows_by_date[d]["diastolic_bp"] = parts[1].strip()
                out_rows = [rows_by_date[d] for d in sorted(rows_by_date)]
                if out_rows:
                    pd.DataFrame(out_rows).to_csv(
                        out_dir / f"MIMIC-{int(sid)}" / "Tabular" / "vitals.csv", index=False
                    )

    # 6. Labevents -> labs.csv (long format matching datactrl StructuredAdapter conventions)
    print("[mimic] assembling labs.csv...")
    d_lab = pd.read_csv(hosp / "d_labitems.csv.gz")[["itemid", "label", "fluid", "category"]]
    lab_chunks = []
    for chunk in pd.read_csv(
        hosp / "labevents.csv.gz",
        usecols=["subject_id", "hadm_id", "itemid", "charttime", "value", "valuenum", "valueuom", "ref_range_lower", "ref_range_upper", "flag"],
        chunksize=1_000_000,
        low_memory=False,
    ):
        sub = chunk[chunk["subject_id"].isin(target_ids)]
        if not sub.empty:
            lab_chunks.append(sub)
    if lab_chunks:
        labs_all = pd.concat(lab_chunks, ignore_index=True).merge(d_lab, on="itemid", how="left")
        labs_all = labs_all.sort_values("charttime")
        for sid, grp in labs_all.groupby("subject_id"):
            clean = pd.DataFrame(
                {
                    "collected_at": grp["charttime"],
                    "test": grp["label"],
                    "fluid": grp["fluid"],
                    "value": grp["valuenum"].where(grp["valuenum"].notna(), grp["value"]),
                    "unit": grp["valueuom"].fillna(""),
                    "ref_low": grp["ref_range_lower"],
                    "ref_high": grp["ref_range_upper"],
                    "flag": grp["flag"].fillna(""),
                    "status": "final",
                }
            )
            clean.to_csv(out_dir / f"MIMIC-{int(sid)}" / "Tabular" / "labs.csv", index=False)

    # 7. Notes (discharge + radiology)
    print("[mimic] assembling clinical notes...")
    for kind, fname in (("discharge", "discharge.csv.gz"), ("radiology", "radiology.csv.gz")):
        for chunk in pd.read_csv(note / fname, chunksize=50_000):
            sub = chunk[chunk["subject_id"].isin(target_ids)]
            for r in sub.itertuples(index=False):
                sid = int(r.subject_id)
                cdate = str(r.charttime)[:10] if pd.notna(r.charttime) else "undated"
                nid = re.sub(r"[^A-Za-z0-9_-]", "_", str(r.note_id))
                header = (
                    f"{kind.upper()} NOTE\n"
                    f"Patient ID: MIMIC-{sid}\n"
                    f"Note ID: {r.note_id}\n"
                    f"Date: {r.charttime}\n\n"
                )
                dest = out_dir / f"MIMIC-{sid}" / "Notes" / f"{cdate}_{kind}_{nid}.txt"
                dest.write_text(header + str(r.text or ""))

    # 8. Copy/link any downloaded Stage-2 CXR DICOMs
    print("[mimic] linking downloaded CXR DICOMs (if present)...")
    cxr_copied = 0
    for sid, recs in cxr_map.items():
        for rec in recs:
            rel = rec["path"].lstrip("/")
            # Support wget -x / -nH or flat download layouts
            candidates = [
                raw_dir / "cxr" / rel,
                raw_dir / "cxr" / Path(rel).name,
                cxr_root / rel.removeprefix("files/"),
            ]
            src = next((p for p in candidates if p.is_file()), None)
            if src is not None:
                dest = out_dir / f"MIMIC-{sid}" / "Radiology" / f"CXR_s{rec['study_id']}" / src.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    shutil.copy2(src, dest)
                cxr_copied += 1

    print(f"[mimic] assembled {len(target_ids)} MIMIC-IV folders in {out_dir} ({cxr_copied} CXR DICOMs linked)")
    return 0


def cmd_link_cxr(raw_dir: Path, out_dir: Path) -> int:
    """Fast-path: link/copy Stage-2 CXR DICOMs into already-assembled MIMIC folders."""
    sel_files = sorted(raw_dir.glob("selected_*_patients.json"))
    if not sel_files:
        raise FileNotFoundError(f"Run `select` first; no selected_*_patients.json in {raw_dir}")
    selected = json.loads(sel_files[-1].read_text())
    cxr_root = raw_dir / "cxr" / "files"

    copied = 0
    expected = 0
    for item in selected:
        sid = int(item["subject_id"])
        for rec in item["cxr_records"]:
            expected += 1
            rel = rec["path"].lstrip("/")
            candidates = [
                raw_dir / "cxr" / rel,
                raw_dir / "cxr" / Path(rel).name,
                cxr_root / rel.removeprefix("files/"),
            ]
            src = next((p for p in candidates if p.is_file()), None)
            if src is not None:
                dest = out_dir / f"MIMIC-{sid}" / "Radiology" / f"CXR_s{rec['study_id']}" / src.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists() or dest.stat().st_size != src.stat().st_size:
                    shutil.copy2(src, dest)
                copied += 1

    print(f"[mimic] linked {copied}/{expected} CXR DICOMs into {out_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sel = sub.add_parser("select")
    p_sel.add_argument("--raw", type=Path, default=RAW_DEFAULT)
    p_sel.add_argument("--count", type=int, default=12)
    p_sel.add_argument("--cxr-version", default="2.1.0")

    p_asm = sub.add_parser("assemble")
    p_asm.add_argument("--raw", type=Path, default=RAW_DEFAULT)
    p_asm.add_argument("--out", type=Path, default=OUT_DEFAULT)

    p_cxr = sub.add_parser("link-cxr")
    p_cxr.add_argument("--raw", type=Path, default=RAW_DEFAULT)
    p_cxr.add_argument("--out", type=Path, default=OUT_DEFAULT)

    args = parser.parse_args()
    if args.cmd == "select":
        return cmd_select(args.raw, args.count, args.cxr_version)
    if args.cmd == "link-cxr":
        return cmd_link_cxr(args.raw, args.out)
    return cmd_assemble(args.raw, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
