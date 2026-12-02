---
name: neck-nodal-levels
description: Say which cervical lymph-node levels (IA to V, VIIA) a contoured node or other neck structure lies in, from a level map segmented on the CT.
requires: fetch, mcp__mira-neck__*
---
# Neck nodal levels

Overlaps a contoured structure with nodal levels segmented by mira-neck.

## Steps

1. Read the CT: `fetch` `view=volume` with no `spacing`.
2. Call `mcp__mira-neck__segment_neck_levels` with the CT's `workspace_path` as
   `image_path`. It takes about five minutes, so once per question. `label_map` in the
   result is the path of the level map.
3. Read the structure from its RTSTRUCT: `fetch` `view=volume` with `roi=<name>`.
4. Call `mcp__mira-neck__levels_of_structure` with the structure's path as `mask_path`
   and the level map as `label_map_path`.
5. Report each level's share of the structure, the part outside every level, and the
   level that holds the centroid.

## Cite

- A share or volume is a derived citation. `cite` is the `levels_of_structure` token,
  `result.value` is the number as returned, `inputs` names the CT fetch, the structure
  fetch and both mira-neck calls, and `method` gives the model and version returned.

## Limits

- It segments IA, and IB, II, III, IV, V and VIIA on each side. It has no level VI, so
  a laryngeal or glottic structure can lie outside every level. Say that. Do not name a
  level it did not return.
- Levels are anatomy, not disease. A level is involved only if the case's own contours
  or reports put disease there.
