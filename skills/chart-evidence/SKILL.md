---
name: chart-evidence
description: Find what the clinical notes document and quote it - history, findings, reports, treatment, negated findings - and say what they do not document. First step of any question answered from notes.
requires: notes_search, describe, fetch
uses: ledger_query
---
# Chart evidence

Finds a documented fact and the exact words behind it.

## Steps

1. Split the question into the facts it asks for. Find each, and every documented
   instance of it: all risk factors, all sites, all treatments.
2. Look in the ledger when it is offered: `ledger_query` by `attribute` prefix
   (`tumor.`, `lab.afp`, `social_history.`) or by words in `text`. Where the ledger has
   nothing, or only part, use `notes_search`.
3. Read the source. A fact's `note_id`, `start` and `end` go to `fetch` `view=span` (up
   to 8000 characters). Read a short note whole with `view=text`.
4. `view=text` stops at 4000 characters unless `max_chars` is higher. Check `truncated`
   before saying a note does not mention something. `describe` gives a note's length;
   `view=sections`, then `view=span`, reads a long one in parts.
5. Read how it is asserted. Present, negated ("no ascites"), possible ("cannot
   exclude"), historical, planned and family history are different facts: a plan is not
   a treatment given.
6. A scanned PDF has no text: its `text_quality` or `page_quality` is poor or empty. A
   ledger fact whose `note_id` holds `#ocr` was read from such a page, and `fetch` cannot
   read it back. Say it is only on a scanned page.

## Cite

- One note citation per read, with one `evidence` item per claim. Each `quote` is a short
  passage copied exactly from the `text` of that read: not the whole note, and not from
  the context around a span.
- Put the marker after each claim it supports.
- Give a value with its unit and date, and the kind of note it came from.

## Limits

- The ledger finds things and is not evidence. Cite the read.
- Not documented is not absent. "No portal vein thrombosis" is a finding. A note that
  does not mention it is not.
- Never fill a gap from general knowledge.
