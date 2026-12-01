---
name: table-reading
description: Read the case's tables - a lab or vital on a date, its trend, lowest, highest or change, medications, encounters, treatment logs and registry rows - with the cell behind every number. First step of any question answered from tables.
requires: describe, fetch
---
# Table reading

Every number comes out of a read. You never compute one.

## Steps

1. `describe` the table: its `shape`, columns, dates and, for a lab table, its tests under
   `items`. A test that is not there is not in the table.
2. One measurement over time: `fetch` `view=series`, with `item=<test>` as the table names
   it, without its unit (or `column=<column>` on a wide table). `stats` gives first, last,
   min, max, change, percent change, days and n. A rows read has none of those.
3. A period: bound the series with `from_date` and `to_date`. If you do not know the
   dates, read the table that holds them first.
4. Rows as they are (a registry row, a medication, an encounter): `view=rows` with
   `where`, `order_by`, `columns` and `limit`, in the table's own column names. It returns
   20 rows unless `limit` is higher: check `truncated`.
5. Look at what a series set aside. `superseded` results were corrected, so report the
   value that replaced them. `other_units` could not be converted, and `text_values` such
   as "<5" are not numbers. None of them is in `stats`.

## Cite

- A value on a date, and a lowest, highest, first or last value, is a table citation with
  its cell: the `row` the read gave, and `value`, the measurement. On a series the date is
  not a cell.
- A change, a percent change, a number of days or an n is a derived citation.
  `result.value` is exactly what the read returned, and `inputs` names that read.
- Each sentence gives the value, its unit and its date, then the marker. Write the unit as
  the read does: `10^3/uL`, never `× 10³`, whose 10 is taken for a value.

## Limits

- Give H, L or a reference range only as the read gives it.
- A rows read returns no count that can be checked. List the rows instead of counting them.
- A table whose `rows_read` is below its `row_count` was read in part: say so.
- When the tables do not hold it, say "not in the tables".
