---
name: tumor-profile
description: Report a tumour's documented features - site, size, histology, grade, margins, invasion, stage, LI-RADS, recurrence, metastasis - each from the source that establishes it, without mixing lesions or staging systems.
requires: fetch
uses: notes_search, ledger_query
---
# Tumour profile

Reports what the record establishes about a tumour, feature by feature.

## Steps

1. Name the lesion first. The primary, a recurrence and a metastasis are separate. The
   ledger files the size and site of any lesion or mass under `tumor.`, so a `tumor.`
   fact may be another lesion: read its quote to see which one it describes. Find them
   with `ledger_query`, or search with `notes_search`, and read each source with `fetch`.
2. Take each feature from the source that establishes it. Histology, grade, margins,
   vascular invasion and nodes: the pathology report. Size and site on imaging, LI-RADS,
   portal vein thrombosis: the radiology report, a final one over a preliminary read.
   What was removed and found: the operative note. Clinical stage and intent: the
   oncology note.
3. Size: the value, its unit, which dimension, and how it was measured (imaging or
   specimen), with the date.
4. Site: as written, to the segment or subsite. Dictated notes mishear numbers ("segment
   for a" is 4a): quote the words, then say how you read them.
5. Stage: the system, its prefix (c, p, yp) and its edition, as documented. TNM, stage
   group, BCLC and LI-RADS are different systems.
6. Recurrence: when, where, how it was established, and what was done.

## Cite

- Each feature is one `evidence` item, quoting the words that establish it.
- "Vascular invasion not identified" is a finding. Quote it.

## Limits

- Do not derive a stage from T, N and M, translate one system into another, or assign a
  grade or a LI-RADS category from a description.
- Do not combine a feature of one lesion with a feature of another.
