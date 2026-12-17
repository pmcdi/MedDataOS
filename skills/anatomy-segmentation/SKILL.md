---
name: anatomy-segmentation
description: Segment normal anatomy on CT that the case has no contours for - vertebrae, organs, vessels, muscles, spinal canal - for an organ's volume or the vertebral level of a structure. It finds anatomy, never tumours.
requires: fetch, mcp__totalseg__*
uses: exec
---
# Anatomy segmentation

Outlines normal structures on a CT with TotalSegmentator, and places others among them.

## Steps

1. Use the case's own contours when they hold the structure. Segment only what nobody
   drew.
2. Read the CT: `fetch` `view=volume` with no `spacing`. TotalSegmentator resamples it
   itself.
3. Get names from `mcp__totalseg__list_structures` (`contains` filters them). Call
   `mcp__totalseg__segment` once, with the CT's `workspace_path` as `image_path` and
   only the structures you need. It takes about a minute. `fast` is a coarser model:
   not for a value you report.
4. For each structure read `found`, `volume_ml`, `centroid_mm` and
   `cut_by_scan_edge`. When the scan edge cuts it, the volume is only the part inside
   the scan: say so.
5. For a vertebral level, segment the vertebrae around the structure and compare the z
   of centroids. The structure's comes from its mask with `exec`, or is
   `preferred_roi_z_mm` when it is its RTSTRUCT's `preferred_roi`. The nearest vertebra
   names the level; between two, name both and say which is nearer. Do not compare
   extents: neighbouring vertebrae overlap.

## Cite

- A value is a derived citation. `cite` is the segment token, `result.value` is the
  number as returned, `inputs` names the CT fetch and the segment call, and `method`
  gives the model, version, task and resolution it reported.
- A level is a name, not a returned value: name it in the sentence, and give the
  vertebra's centroid z as `result.value`. Cite the structure's position as well.
- Keep settings such as a resampling size in `method`. In the sentence they are numbers
  the run did not return.

## Limits

- CT only. It never finds a tumour: a GTV comes from the RTSTRUCT.
- Never judge a vertebral level by eye, from a slice, a preview or a reformat. A level
  comes from segmented vertebrae, as in step 5.
- `spinal_cord` covers the contents of the canal, not the cord alone.
- The outline is a model's. Say it is TotalSegmentator's, not an expert contour.
