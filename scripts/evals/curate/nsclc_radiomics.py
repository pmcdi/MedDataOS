"""Curate 15 open-access NSCLC-Radiomics (TCIA) patients with CT + RTSTRUCT + SEG + official clinical CSV.

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.nsclc_radiomics --count 15
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pydicom

NBIA_BASE = "https://services.cancerimagingarchive.net/nbia-api/services/v1"
NSCLC_PAGE = "https://www.cancerimagingarchive.net/collection/nsclc-radiomics/"
DEFAULT_OUT = Path("data/benchmark/nsclc_radiomics")
RAW_CACHE = Path("data/benchmark/_raw/nsclc_radiomics")


def fetch_json(client: httpx.Client, url: str, params: dict[str, Any]) -> Any:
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


def fetch_clinical_table(client: httpx.Client) -> pd.DataFrame | None:
    """Discover and download the official NSCLC-Radiomics clinical CSV from TCIA."""
    RAW_CACHE.mkdir(parents=True, exist_ok=True)
    for cached in sorted(RAW_CACHE.glob("*clinical*.csv")):
        print(f"[nsclc] using cached clinical CSV: {cached}")
        return pd.read_csv(cached)

    try:
        html = client.get(NSCLC_PAGE, timeout=60.0, follow_redirects=True).text
        urls = re.findall(r'href=["\']([^"\']+?\.csv)["\']', html, flags=re.IGNORECASE)
        for u in urls:
            full = u if u.startswith("http") else f"https://www.cancerimagingarchive.net{u}"
            if "clinical" in full.lower() or "lung1" in full.lower():
                print(f"[nsclc] downloading clinical CSV: {full}")
                r = client.get(full, timeout=120.0, follow_redirects=True)
                if r.status_code == 200 and len(r.content) > 500:
                    out = RAW_CACHE / "nsclc_radiomics_clinical.csv"
                    out.write_bytes(r.content)
                    return pd.read_csv(out)
    except Exception as exc:  # noqa: BLE001
        print(f"[nsclc] warning: could not fetch clinical CSV: {exc}")
    return None


def inspect_rtstruct_rois(rt_dir: Path) -> list[str]:
    rois: list[str] = []
    for dcm_path in sorted(rt_dir.glob("*.dcm")):
        try:
            ds = pydicom.dcmread(dcm_path, stop_before_pixels=True)
            if getattr(ds, "Modality", "") == "RTSTRUCT":
                for roi in getattr(ds, "StructureSetROISequence", []):
                    name = str(getattr(roi, "ROIName", "")).strip()
                    if name:
                        rois.append(name)
        except Exception:  # noqa: BLE001
            continue
    return rois


def select_candidates(
    series_list: list[dict[str, Any]],
    clinical_df: pd.DataFrame | None,
    count: int,
) -> list[dict[str, Any]]:
    by_patient: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for s in series_list:
        pid = s.get("PatientID", "")
        mod = (s.get("Modality") or "").upper()
        if not pid or mod not in ("CT", "RTSTRUCT", "SEG"):
            continue
        by_patient.setdefault(pid, {"CT": [], "RTSTRUCT": [], "SEG": []})[mod].append(s)

    clin_lookup: dict[str, dict[str, Any]] = {}
    if clinical_df is not None and not clinical_df.empty:
        id_col = next(
            (c for c in clinical_df.columns if "patient" in str(c).lower() or "id" in str(c).lower()),
            clinical_df.columns[0],
        )
        for _, row in clinical_df.iterrows():
            clin_lookup[str(row[id_col]).strip()] = row.to_dict()

    candidates: list[dict[str, Any]] = []
    for pid in sorted(by_patient):
        cts = [s for s in by_patient[pid]["CT"] if 70 <= int(s.get("ImageCount") or 0) <= 220]
        rts = by_patient[pid]["RTSTRUCT"]
        segs = by_patient[pid]["SEG"]
        if not cts or not rts:
            continue
        matched = None
        for rt in rts:
            study_uid = rt.get("StudyInstanceUID")
            same_cts = [c for c in cts if c.get("StudyInstanceUID") == study_uid]
            if same_cts:
                ct = max(same_cts, key=lambda c: int(c.get("ImageCount") or 0))
                same_segs = [sg for sg in segs if sg.get("StudyInstanceUID") == study_uid]
                matched = (ct, rt, same_segs[0] if same_segs else None)
                break
        if matched is None:
            continue
        clin = clin_lookup.get(pid)
        hist = ""
        stage = ""
        if clin:
            for k, v in clin.items():
                kl = str(k).lower()
                if "histol" in kl and pd.notna(v):
                    hist = str(v).strip()
                elif "overall" in kl and "stage" in kl and pd.notna(v):
                    stage = str(v).strip()
        candidates.append(
            {
                "patient_id": pid,
                "ct": matched[0],
                "rtstruct": matched[1],
                "seg": matched[2],
                "has_seg": matched[2] is not None,
                "has_clinical": clin is not None,
                "histology": hist,
                "stage": stage,
                "clinical_row": clin,
            }
        )

    # Prefer patients with ALL THREE (CT + RTSTRUCT + SEG) and complete clinical histology/stage
    candidates.sort(
        key=lambda c: (
            not c["has_seg"],
            not c["has_clinical"],
            not bool(c["histology"]),
            not bool(c["stage"]),
            c["patient_id"],
        )
    )

    # Diversify across histology & overall stage
    by_group: dict[str, list[dict[str, Any]]] = {}
    for c in candidates:
        grp = f"{c['histology'] or 'NA'}|{c['stage'] or 'NA'}"
        by_group.setdefault(grp, []).append(c)

    selected: list[dict[str, Any]] = []
    keys = sorted(by_group.keys())
    idx = 0
    while len(selected) < count and any(by_group.values()):
        k = keys[idx % len(keys)]
        if by_group[k]:
            selected.append(by_group[k].pop(0))
        idx += 1
    return selected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=15)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    RAW_CACHE.mkdir(parents=True, exist_ok=True)

    with httpx.Client(headers={"User-Agent": "MedDataOS-Benchmark-Curator/1.0"}) as client:
        series_cache = RAW_CACHE / "nsclc_series.json"
        if series_cache.exists():
            series_list = json.loads(series_cache.read_text())
        else:
            print("[nsclc] querying TCIA NBIA series catalog...")
            series_list = fetch_json(
                client,
                f"{NBIA_BASE}/getSeries",
                {"Collection": "NSCLC-Radiomics", "format": "json"},
            )
            series_cache.write_text(json.dumps(series_list))
        print(f"[nsclc] {len(series_list)} series indexed")

        clinical_df = fetch_clinical_table(client)
        selected = select_candidates(series_list, clinical_df, args.count)
        print(f"[nsclc] selected {len(selected)} patients (with CT + RTSTRUCT + SEG + clinical CSV)")

        manifest: list[dict[str, Any]] = []
        for item in selected:
            pid = item["patient_id"]
            case_dir = args.out / pid
            ct = item["ct"]
            rt = item["rtstruct"]
            seg = item["seg"]
            sdate = str(ct.get("StudyDate") or "NA")

            print(
                f"  -> {pid} (hist={item['histology'] or 'NA'}, stage={item['stage'] or 'NA'}, "
                f"CT={ct.get('ImageCount')} slices, seg={item['has_seg']})"
            )
            ct_dir = case_dir / "Radiology" / f"CT_{sdate}_{ct['SeriesInstanceUID'][-6:]}"
            rt_dir = case_dir / "Radiology" / f"RTSTRUCT_{sdate}_{rt['SeriesInstanceUID'][-6:]}"
            n_ct = download_series_zip(client, ct["SeriesInstanceUID"], ct_dir)
            n_rt = download_series_zip(client, rt["SeriesInstanceUID"], rt_dir)
            n_seg = 0
            if seg is not None:
                seg_dir = case_dir / "Radiology" / f"SEG_{sdate}_{seg['SeriesInstanceUID'][-6:]}"
                n_seg = download_series_zip(client, seg["SeriesInstanceUID"], seg_dir)

            rois = inspect_rtstruct_rois(rt_dir)

            clin_written = False
            if item["clinical_row"]:
                tab_dir = case_dir / "Tabular"
                tab_dir.mkdir(parents=True, exist_ok=True)
                clin_path = tab_dir / "clinical_record.csv"
                with clin_path.open("w", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(item["clinical_row"].keys()))
                    w.writeheader()
                    w.writerow(
                        {
                            k: ("" if pd.isna(v) else v)
                            for k, v in item["clinical_row"].items()
                        }
                    )
                clin_written = True

            manifest.append(
                {
                    "patient_id": pid,
                    "histology": item["histology"],
                    "stage": item["stage"],
                    "study_date": sdate,
                    "ct_slices": n_ct,
                    "rtstruct_files": n_rt,
                    "seg_files": n_seg,
                    "rois": rois,
                    "clinical_record_written": clin_written,
                }
            )

        (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
        print(f"[nsclc] done -> {args.out / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
