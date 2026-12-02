---
name: clinical-scores
description: Compute a score or an interval from a table - Child-Pugh, ALBI, MELD, FIB-4, BMI, days between two dates - and say which inputs it used and which are missing.
requires: describe, fetch
---
# Clinical scores

Computes a score from the draw that belongs to a date, and never fills a missing input.

## Steps

1. `describe` the table. `scores` lists each score with the inputs it needs.
2. `fetch` `view=score` with `name` (`child_pugh`, `albi`, `meld`, `fib4`, `bmi` or
   `interval`) and `at=YYYY-MM-DD`. Lab inputs come from the draw nearest `at`, within 14
   days unless `window_days` says otherwise. Without `at` it is the latest draw.
3. Read `components`: each input with its value, and the row and date it came from. When
   the draw is not on the date asked about, say which date it is.
4. An incomplete score lists what it lacks under `missing`. Pass a value in `inputs` only
   when the task, its context or a read of yours states it: `ascites` (none, mild, moderate
   to severe) and `encephalopathy` (none, grade 1 to 2, grade 3 to 4) for Child-Pugh, `age`
   for FIB-4, `height` in cm for BMI, `from_date` and `to_date` for an interval. Never guess
   one. What is missing is a need: clinical grades and ages are in the notes.
5. A score written in a note is a different fact from one computed here. When both exist
   and differ, give both.

## Cite

- A score is a derived citation. `cite` is the score's token, `result.value` is exactly what
  it returned, and `inputs` names that token and any read that supplied an input. It takes
  no `cells`: a score has none.
- Give the class or grade as `label` gives it. Say which inputs were supplied rather than
  read from the table.

## Limits

- MELD here is the original score, without sodium or a dialysis adjustment. Say so.
- Do not work a score out by hand, and do not say what it means for treatment.
