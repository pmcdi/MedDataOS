---
name: image-measurement
description: Measure on the images with code - a structure's volume, diameter or extent, a distance, HU or intensity statistics. For an answer that is a number taken from voxels rather than from a header or a report.
requires: fetch, exec
uses: view_image
---
# Image measurement

Takes a number from the voxels with a script, so that it can be checked.

## Steps

1. Read the structure from its RTSTRUCT or SEG: `fetch` `view=volume` with
   `roi=<name>`, and no `spacing`, since resampling can erase a small structure. Without
   `roi` every structure goes into one label map, and where two overlap only one keeps
   the voxel, so a larynx around a tumour comes out too small. Never measure from that
   map.
2. For intensities, also fetch the scan it was drawn on (`referenced_series_id` in the
   structure's volume), with `view=volume` and no `spacing`.
3. Write one script under `scripts/` and run it with `python` in `exec`. Volumes are
   at the `workspace_path` each fetch gave. Put outputs under `out/`.
4. Check before using a value. The mask holds voxels. The mask and the scan have the
   same size and spacing. CT values inside the mask lie between about -1024 and 3071:
   scanners pad around the body with values far outside that, so take statistics
   inside the mask, and prefer the median. When a value surprises you, draw the mask on
   the scan, save it under `out/`, and look at it with `view_image`.
5. Print every number the answer will give, with a label and a unit: the value, the
   voxel count, the spacing, and any threshold. A number the run did not print is
   refused in the sentence that cites it.

## Cite

- The value is a derived citation. `cite` is the exec token, `result.value` is the
  number as printed, `inputs` names each volume fetch and the exec call, and `method`
  says how it was computed, on which grid, with any resampling.
- Cite the structure's own fetch too, for where it is: the page shows that slice.
- Name the definition used, such as the longest diameter on one axial slice or the
  longest in 3D.

## Limits

- GTVp is the primary tumour and GTVn a node. CTV and PTV add margins, so their volumes
  are not tumour volumes.
- MR intensities have no fixed unit. Do not compare them between scans.
- A PET volume is in SUV only when its header held the scale factor, and the fetch does
  not say. Do not call a PET value an SUV.
- SimpleITK gives positions in LPS and nibabel in RAS: x and y change sign, z does not.
  Do not mix them.
- Do not estimate a measurement from headers or a preview.
