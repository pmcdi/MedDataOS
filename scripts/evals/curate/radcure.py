"""RADCURE (TCIA Limited Access) manifest & clinical table curator.

Because RADCURE DICOM/RTSTRUCT images are governed by the NIH Controlled Data Access
Policy on TCIA (undefaced head-and-neck CTs), anonymous NBIA API pulls are blocked.
This script:
  1. Downloads the open-access RADCURE clinical table & series manifest from TCIA.
  2. Selects 15 diverse patients (across H&N disease sites, including RADCURE-0006)
     with paired CT + RTSTRUCT series.
  3. Emits a compact 30-series NBIA Data Retriever manifest (`radcure_15patients.tcia`)
     so an authorized TCIA user pulls only ~1.5 GB instead of the 333 GB collection.
  4. Slices each patient's clinical row into
     `data/benchmark/radcure/<PID>/Tabular/clinical_record.csv` and imports downloaded
     DICOM folders via `--import-dir`.

Usage:
    .pixi/envs/default/bin/python -m scripts.evals.curate.radcure --make-manifest
    .pixi/envs/default/bin/python -m scripts.evals.curate.radcure --import-dir DIR
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

GC_MANIFEST_URL = (
    "https://www.cancerimagingarchive.net/wp-content/uploads/GC_manifest_RADCURE_20260326.csv"
)
CLINICAL_XLSX_URL = (
    "https://www.cancerimagingarchive.net/wp-content/uploads/RADCURE_Clinical_v04_20241219.xlsx"
)
DEFAULT_OUT = Path("data/benchmark/radcure")
RAW_CACHE = Path("data/benchmark/_raw/radcure")


def _read_xlsx_stdlib(path: Path) -> pd.DataFrame:
    import xml.etree.ElementTree as ET

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))
        sheet_name = next(
            n for n in sorted(zf.namelist()) if n.startswith("xl/worksheets/sheet")
        )
        root = ET.fromstring(zf.read(sheet_name))
        rows: list[list[str]] = []
        for row_el in root.findall(".//m:sheetData/m:row", ns):
            vals: dict[int, str] = {}
            for c in row_el.findall("m:c", ns):
                ref = c.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                col_idx = 0
                for ch in col_letters:
                    col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                col_idx -= 1
                ctype = c.attrib.get("t", "")
                v_el = c.find("m:v", ns)
                is_el = c.find("m:is", ns)
                if ctype == "s" and v_el is not None and v_el.text is not None:
                    vals[col_idx] = shared[int(v_el.text)]
                elif ctype == "inlineStr" and is_el is not None:
                    vals[col_idx] = "".join(
                        t.text or "" for t in is_el.findall(".//m:t", ns)
                    )
                elif v_el is not None and v_el.text is not None:
                    vals[col_idx] = v_el.text
            if vals:
                width = max(vals) + 1
                rows.append([vals.get(i, "") for i in range(width)])
    return pd.DataFrame(rows[1:], columns=rows[0])


def make_manifest(count: int, out_dir: Path) -> int:
    """Download TCIA RADCURE metadata and emit the compact manifest and CSVs."""
    RAW_CACHE.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    gc_path = RAW_CACHE / "GC_manifest_RADCURE_20260326.csv"
    clin_path = RAW_CACHE / "RADCURE_Clinical_v04_20241219.xlsx"

    with httpx.Client(
        timeout=120.0,
        follow_redirects=True,
        headers={"User-Agent": "MedDataOS-Benchmark-Curator/1.0"},
    ) as client:
        if not gc_path.exists():
            print(f"[radcure] downloading {GC_MANIFEST_URL}")
            gc_path.write_bytes(client.get(GC_MANIFEST_URL).content)
        if not clin_path.exists():
            print(f"[radcure] downloading {CLINICAL_XLSX_URL}")
            clin_path.write_bytes(client.get(CLINICAL_XLSX_URL).content)

    # Parse GC manifest -> group CT + RTSTRUCT series UIDs per patient
    rows = list(csv.DictReader(io.StringIO(gc_path.read_text(encoding="utf-8"))))
    by_patient: dict[str, dict[str, list[str]]] = {}
    for r in rows:
        pid = (r.get("Participant ID") or "").strip()
        mod = (r.get("Image Modality") or "").strip().upper()
        uid = (r.get("File Name") or "").strip().removesuffix(".zip")
        if not pid or not uid:
            continue
        bucket = by_patient.setdefault(pid, {"CT": [], "RTSTRUCT": []})
        if "RTSTRUCT" in mod:
            bucket["RTSTRUCT"].append(uid)
        elif "CT" in mod:
            bucket["CT"].append(uid)

    clin_df = _read_xlsx_stdlib(clin_path)
    id_col = next(
        (
            c
            for c in clin_df.columns
            if "patient" in str(c).lower() or "case" in str(c).lower()
        ),
        clin_df.columns[0],
    )
    site_col = next(
        (
            c
            for c in clin_df.columns
            if "disease" in str(c).lower() or "site" in str(c).lower()
        ),
        None,
    )
    clin_lookup = {
        str(row[id_col]).strip(): row.to_dict() for _, row in clin_df.iterrows()
    }

    # Filter to patients with BOTH CT + RTSTRUCT + official clinical row
    eligible = [
        pid
        for pid in sorted(by_patient)
        if by_patient[pid]["CT"] and by_patient[pid]["RTSTRUCT"] and pid in clin_lookup
    ]

    selected_ids: list[str] = []
    if "RADCURE-0006" in eligible:
        selected_ids.append("RADCURE-0006")

    by_site: dict[str, list[str]] = {}
    for pid in eligible:
        if pid in selected_ids:
            continue
        site = (
            str(clin_lookup[pid].get(site_col, "unknown")).strip()
            if site_col
            else "unknown"
        )
        by_site.setdefault(site or "unknown", []).append(pid)

    keys = sorted(by_site.keys())
    idx = 0
    while len(selected_ids) < count and any(by_site.values()):
        k = keys[idx % len(keys)]
        if by_site[k]:
            selected_ids.append(by_site[k].pop(0))
        idx += 1

    # Write compact .tcia manifest (for NBIA Data Retriever with user's TCIA login)
    series_uids: list[str] = []
    manifest_meta: list[dict[str, Any]] = []
    for pid in selected_ids:
        ct_uid = by_patient[pid]["CT"][0]
        rt_uid = by_patient[pid]["RTSTRUCT"][0]
        series_uids.extend([ct_uid, rt_uid])

        # Pre-populate official clinical CSV for every selected patient
        tab_dir = out_dir / pid / "Tabular"
        tab_dir.mkdir(parents=True, exist_ok=True)
        row = clin_lookup[pid]
        with (tab_dir / "clinical_record.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row.keys()))
            w.writeheader()
            w.writerow({k: ("" if pd.isna(v) else v) for k, v in row.items()})

        manifest_meta.append(
            {
                "patient_id": pid,
                "site": str(row.get(site_col, "")) if site_col else "",
                "ct_series_uid": ct_uid,
                "rtstruct_series_uid": rt_uid,
            }
        )

    tcia_header = [
        "downloadServerUrl=https://nbia.cancerimagingarchive.net/nbia-download/servlet/DownloadServlet",
        "includeAnnotation=true",
        "noOfrRetry=4",
        "databasketId=RADCURE-15patients-MedDataOS.tcia",
        "manifestVersion=3.0",
        "ListOfSeriesToDownload=",
    ]
    tcia_path = RAW_CACHE / f"radcure_{len(selected_ids)}patients.tcia"
    tcia_path.write_text("\n".join(tcia_header + series_uids) + "\n")
    (out_dir / "manifest.json").write_text(json.dumps(manifest_meta, indent=2))
    print(f"[radcure] wrote {len(series_uids)}-series NBIA manifest -> {tcia_path}")
    print(f"[radcure] wrote {len(selected_ids)} clinical CSVs -> {out_dir}")
    return 0


_IGNORE_PATTERNS = shutil.ignore_patterns(
    "*:Zone.Identifier",
    ".DS_Store",
    "Thumbs.db",
    ".imgtools",
)


def import_downloaded(src_dir: Path, out_dir: Path, *, force: bool = False) -> int:
    """Import downloaded RADCURE patient folders into the benchmark directory."""
    imported = 0
    for cand in sorted(src_dir.rglob("RADCURE-*")):
        if not cand.is_dir():
            continue
        pid = cand.name
        dest_rad = out_dir / pid / "Radiology"
        dest_rad.parent.mkdir(parents=True, exist_ok=True)
        needs_copy = force or not dest_rad.exists()
        if not needs_copy:
            src_dcms = sum(1 for _ in cand.rglob("*.dcm"))
            dst_dcms = sum(1 for _ in dest_rad.rglob("*.dcm"))
            has_junk = any(
                f.name.endswith(":Zone.Identifier")
                or f.name in {".DS_Store", "Thumbs.db"}
                for f in dest_rad.rglob("*")
                if f.is_file()
            )
            if src_dcms != dst_dcms or has_junk:
                shutil.rmtree(dest_rad)
                needs_copy = True
        elif dest_rad.exists():
            shutil.rmtree(dest_rad)
        if needs_copy:
            shutil.copytree(cand, dest_rad, ignore=_IGNORE_PATTERNS)
            imported += 1
    print(f"[radcure] imported {imported} patient DICOM folders into {out_dir}")
    return 0


def main() -> int:
    """CLI entrypoint for RADCURE manifest generation and DICOM import."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--make-manifest", action="store_true")
    parser.add_argument("--import-dir", type=Path, default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--count", type=int, default=15)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    if args.import_dir is not None:
        return import_downloaded(args.import_dir, args.out, force=args.force)
    return make_manifest(args.count, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
