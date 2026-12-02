---
name: clinical-timeline
description: Date and order events from the notes - diagnosis, treatment, recurrence, death, follow-up - with how certain each date is, the interval between two of them, and what "current" means. For when, how long, before, after and latest.
requires: fetch
uses: notes_timeline, notes_search, exec
---
# Clinical timeline

Says when things happened, and how sure the record is.

## Steps

1. List events with `notes_timeline` when it is offered, between `from_date` and
   `to_date` if you know them. Otherwise find the dated notes with `notes_search`.
2. Read `date_kind`. `explicit` is written in the note. `inferred` was worked out from
   another event ("22 months post-op"). `relative`, `note_date` and `note` carry only the
   date of the note, which is not the date of what it describes.
3. Read the source of each event with `fetch`, and cite that.
4. Keep the precision the note gives: 2011 stays 2011.
5. Never count days or months yourself. Quote the note's own interval when it gives
   one. Otherwise an interval is computed: by `fetch` `view=score` with `name=interval`
   and `inputs` `from_date` and `to_date`, on a table you may read, or by `exec`, with
   a script that prints the days between the two dates as the notes write them. Cite
   it as a derived citation whose `inputs` name the `exec` call and both note reads. If
   you can do neither, give both dates, and put the interval under needs.
6. For "today", "now" or "current", give the last documented value with its date, and the
   vital status if the notes give one. Never extrapolate past the record.

## Cite

- Each event is a note citation of its own read, with a quote that holds the date or the
  relative wording.
- Say when a date is inferred, and from what.

## Limits

- `date_outlier` marks a date years from the rest of the record, and
  `filename_date_disagrees` a note whose file name says otherwise. Report such a date as
  doubtful and say why. Do not correct it.
- De-identified cases may shift dates differently in notes, tables and image headers. Do
  not compute an interval between dates from two kinds of source.
