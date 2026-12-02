---
name: radiology-reference
description: Look up background the case does not hold - anatomy, classification and reporting systems such as LI-RADS, staging definitions, typical findings - on the allowlisted radiology sites.
requires: reference_search, reference_read
---
# Radiology reference

Finds what a term, a category or a structure means, apart from this patient.

## Steps

1. Search with `reference_search`, in general medical terms. Never send a name, an id,
   a date, or anything else about the patient.
2. Read the page with `reference_read`. `section` starts at a heading.
3. Answer from what the page says.

## Cite

- Name the page in prose, such as "per Radiology Assistant, LI-RADS". It takes no
  `[cite:]` marker: background is not evidence about the patient.

## Limits

- Do not apply a classification to the patient. A category is theirs only if a report
  assigned it.
- When no page covers it, say so. Do not answer from memory.
