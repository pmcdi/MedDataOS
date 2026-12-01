---
name: radiotherapy-course
description: Report a radiotherapy course - intent, target, technique, dose and fractions prescribed, delivered to date and completed, start and end dates, breaks, toxicity. For any question about radiation treatment.
requires: fetch
uses: notes_search, ledger_query, notes_timeline
---
# Radiotherapy course

Reports what was prescribed, what was given, and when.

## Steps

1. Find the notes of the course with `ledger_query` (`rt.`), `notes_timeline` or
   `notes_search`, and read each with `fetch`.
2. Keep three things apart: what was prescribed (the consult or plan), what had been
   delivered by a visit (an on-treatment note), and what was completed (the completion
   note). The completion note is the record of what was given.
3. Dose: the total and the number of fractions, and the dose per fraction when the note
   gives it, for each site or phase. Write it in the note's unit. 100 cGy is 1 Gy: if you
   add the other unit, keep the written one beside it.
4. A dose to date belongs to its visit. Never report it as the total.
5. Dates: the first and the last treatment day, and any break with its reason. A
   completion note's own date is the last treatment day only if it says so.
6. Toxicity: the grade only when a note gives one, with its date.

## Cite

- Each of dose, fractions, start and end is one `evidence` item, with its own quote.
- Name the note each came from: consult, on-treatment visit, completion or follow-up.

## Limits

- Do not compute a biologically effective dose, a dose to date, or missed fractions.
- A target name (GTV, CTV, PTV) is a planning term. It says what was treated, not what
  the tumour is.
