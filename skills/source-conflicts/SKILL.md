---
name: source-conflicts
description: Decide whether sources disagree about one thing, show each side, and say which to prefer and why - note against note, table or image header. For values that differ, and for whether something is reliable or consistent.
requires: fetch
uses: notes_conflicts, ledger_query, notes_search
---
# Source conflicts

Shows both sides of a disagreement, and does not settle it silently.

## Steps

1. Collect every value of the attribute. `notes_conflicts` lists what the ledger found,
   and `ledger_query` by `attribute` gives all the values; without a ledger, find them
   with `notes_search`. Read each source with `fetch`.
2. Compare like with like. Demographics, tumour, pathology, diagnosis, stage, allergies,
   family and social history compare across any dates. Labs, vitals, radiotherapy and
   performance status change: compare only the same date.
3. These are not disagreements: tumour sizes within 0.15 cm or 5 percent, and labs, vitals
   and doses within 5 percent (call it measurement variance); a vague site and a specific
   one; two staging systems; an age in whole years and in decimals; a recurrence and the
   primary.
4. Rank the sources: pathology; then a final radiology report or a lab table; then an
   operative note or a measurement on the images; then a physician note, a preliminary
   read, a chart table or an image header; then a nursing phone note; then a research form or a registry
   row. OCR text ranks after the same source typed. Between equals, prefer the latest.
5. Say what may explain it. Imaging and pathology sizes differ legitimately, and values
   more than a year apart may be a real change.

## Cite

- Each side has its own citation, with its own quote, cell or header field.
- When notes disagree, add a `conflicts` entry to a note citation: `attribute` is the
  ledger's name (`tumor.size_cm`, `tumor.location`, `demographics.age`,
  `social_history.smoking`, `note.date`); `severity` is high for tumour, diagnosis,
  pathology and allergy, medium for the rest and for values more than a year apart, and
  info for variance; `rationale` says why; and each value has its `note_label` and
  `note_id`.
- When a note disagrees with a table, a header or a finding you were given, the final
  answer carries it in `discrepancies`: `attribute`, `severity`, `rationale`,
  `preferred`, and one value per source with its `cite`. Give each value as its source
  does. Leave out a number or a date the source does not hold, such as a difference you
  worked out.
- The server adds notes that disagree with tables to the answer. Say which you prefer.
- Only the final answer has `discrepancies`. In an agent's reply, cite your own side,
  say in the response which value it disagrees with and where that came from, and add
  your value to `facts` under the ledger's name, so the final answer can set the two
  side by side.

## Limits

- Do not average, merge or drop a side. Give both, even when one is clearly better.
- Present and negated disagree. Documented and not mentioned do not.
