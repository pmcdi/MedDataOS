---
name: dicom-series
description: Find the right scan, structure set or segmentation and read its headers - study dates, modality, descriptions, image counts, spacing, contoured structures, which series reference which - or show one slice. First step of any imaging question.
requires: dicom_tree, dicom_groups, describe, fetch
uses: links, view_image
---
# DICOM series

Finds the series a question is about, and reads what its headers say.

## Steps

1. List the series. `dicom_groups` with a query such as `CT,RTSTRUCT` gives linked
   series; `dicom_tree` gives all of them, each with its `StudyInstanceUID`. Neither
   gives a date or a description.
2. Read headers with `fetch` `view=metadata` (`describe` adds the views a series has).
   The series of one study share a `StudyDate`: for dates read one series of each study,
   and for a question about series read each candidate. One turn can hold several
   fetches.
3. Choose by `series_kind`. `acquisition` is a scan. `localizer`, `calibration` and
   `derived` are not, though they are series: when counting, give the total and say
   how many are not acquisitions.
4. Structures are the `roi_names` of an RTSTRUCT or SEG. It references the scan they
   were drawn on, which `links` shows. `preferred_roi_z_mm` is the position of
   `preferred_roi` only; `roi_z_min_mm` and `roi_z_max_mm` span all the structures
   together.
5. Spacing is not in the headers returned. `fetch` `view=volume` gives `spacing` as
   x, y, z in mm. z is the distance between slices, so call it slice spacing. A
   thickness in `SeriesDescription` ("Delay 5.0 B31f") is the scanner's label: quote
   it as that. Of scans with the same `z_span_mm`, the one with the most images
   (`instance_count`) has the thinnest spacing.
6. Show a slice with `fetch` `view=preview`: `slice_index`, `window` (abdomen, liver,
   lung, bone, brain or minmax), and `overlay=true` with `roi` to draw a structure.
   It is saved at its `workspace_path`. You have seen it only after `view_image`.

## Cite

- A header is an imaging citation of the read it came from, with the keys in `fields`.
- A slice is an imaging citation of its preview. Say what that one slice shows.
- Cite one read per series named, so each date or count opens its own header.

## Limits

- Headers say how a scan was made, not what the patient has. What a radiologist
  concluded is in a report.
- An RTPLAN (`RTPlanLabel`) and an RTDOSE (`DoseUnits`, `DoseSummationType`) are what was
  planned, not proof of what was delivered.
- Do not describe a slice you have not looked at, and do not judge a lesion (benign,
  malignant, larger, smaller) from a preview.
- De-identified cases may shift dates. Give a header date as the header's.
