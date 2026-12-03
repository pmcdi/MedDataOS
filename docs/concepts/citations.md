# Cited answers

Every claim in an answer points at something the model read during that question, and the server checks that the claim matches what it read. This page explains what that means in practice. The exact JSON is in [Answer format](../reference/answer-format.md).

## Reads and cite tokens

When the model calls `describe` or `fetch`, the server records what came back and gives the read a token: `c1`, `c2`, and so on. The model cites by token, `[cite:c1]`, right after the words that read supports. Because the server holds the record, it can check the claim against the file instead of trusting the model's account of it.

Only reads count. A file the model never opened cannot be cited, and if it opened no file at all, it must answer in plain text without citations. The page marks such an answer as not from this patient's files.

A subagent is held to more. It cites the reads of its own run, and every claim must be cited, unless its answer is from reference pages alone. When it cites nothing, the router is shown what its files do not say and what it lacks, and not its prose: the router could only repeat that without a citation.

## What gets checked

| Source | The claim must | The page shows |
|---|---|---|
| A clinical note | Quote a passage copied exactly from the text that read returned. The server finds it and highlights it. A quote of the whole note is refused. | The note, with the passage highlighted |
| A table | Name cells (row, column, value) the read returned, and a number in the sentence must be one of them | The table or a chart, with the cells marked |
| A DICOM series | Describe what the read showed; metadata citations may name the fields they rest on | The slice or metadata |
| A computed value | Name how it was computed and which reads went in. The value must be one the cited run actually returned | The inputs and the method |

Every citation of the final answer must pass: one that fails sends the whole answer back to the router, even when its other citations pass. A subagent's citation that fails is dropped from its findings instead.

Two rules apply to every answer:

- **Numbers must come from the cited reads.** In a sentence cited only to reads with recorded output (table reads, sandbox runs, TotalSegmentator), every number must be one those reads returned, allowing for rounding. "AFP rose from 8.2 to 27.3" passes only if the read returned both values. The model is not allowed to do arithmetic in its head and present the result as data.
- **A unit is the read's unit.** A number written with a unit, in a sentence that cites a table read, has to carry the unit the read gives that number, or one that means the same (10^3/uL and 10^9/L, ng/mL and µg/L). "Bilirubin 3.4 µmol/L" for a read of 3.4 mg/dL is refused: the number is right and the unit is seventeen times off. A number the read gives with no unit is left to the rule above.
- **Numbers from a note are in its quotes.** In a sentence citing a note, every number and date has to be in the quotes it cites, or in the table reads and findings the same sentence cites. A date the quote writes in words may be given as `YYYY-MM-DD`. Quotes paraphrase ("fifty-one Gy", "~22 mo"), so by default this is only logged: the answer is delivered and what would have been refused is kept with the run under `warnings`, for review. `HARNESS_QUOTE_NUMBERS=enforce` sends such an answer back. A sentence that also cites an image a model looked at is not judged.
- **The router gives an agent's numbers as the agent did.** A sentence citing a finding, alone or with such reads, may only give numbers and dates the finding holds: in its checked cells, quotes or computed result, or in the sentence its agent wrote. So the router cannot change a value an agent found while writing the answer. Rounding is allowed, as above.
- **Markers go where the claim is.** They cannot be bunched at the end of the answer.

## Quotes that do not say what the sentence says

A quote can be a real passage and still not support its sentence: "Treatment completed" is in the note, and it does not back "A recurrence was found". So the harness model judges each quoted citation, in one batched call per reply, against the sentence that cites it, with the words around the quote for context. A sentence it finds unsupported is refused like any other failed citation. One it finds partly supported passes, and the verdict is kept on the citation as `support`. If the judge cannot be reached, only the deterministic checks apply. `HARNESS_SUPPORT_CHECK=off` turns it off.

## When the router cannot write a checked answer

The router's answer is sent back until it passes, up to seven times. If it never does, and subagents returned checked findings, the page shows those findings as the agents wrote them, under a line that says so, instead of only an error. The audit records that run as `fallback`.

## A documented death

When the question is about the patient's state or the case as a whole (current status, alive, outcome, last follow-up, a summary, the course), the notes ledger documents that the patient has died, and a cited answer does not mention it, the server reads that passage itself and adds a sentence citing it, so no such answer implies the patient is alive. The citation says it was read by the server. A question about one value, a dose or a series is answered as asked.

## Sources that disagree

When two sources give different values for one thing, the answer says so and lists it, and the page draws the values side by side with a badge for each source and a mark on the preferred one. Each value is held to what its source gave, as in the answer's sentences. The exact form is in [Answer format](../reference/answer-format.md#sources-that-disagree).

The server also compares notes with tables itself, so a disagreement the router misses is still shown. It works out the facts behind every checked citation of the question, its own and the agents' findings, cited or not: for a note, the ledger facts inside a quote it found in the note; for a table, what a cited cell or series point is, such as the value on a platelet row as `lab.platelets`. It never uses facts an agent reports. These are compared the way the ledger compares notes: an attribute that does not change (age, tumour size, stage) across all dates, a lab or vital only on the same date, numbers within measurement tolerance, and the more reliable source preferred. A disagreement on something the router already listed is left as the router gave it. The others are added to the answer, with the citation of each side. The router is told what an agent's findings disagree with when the agent answers, so it can say which value it prefers. A series header read is compared too, on the patient's sex only (`PatientSex`, read from the header of the series' first file): a header that disagrees with the notes may mean another patient's images. Other header fields are not compared, as most depend on the study date, and images and notes shift dates differently when de-identified. Notes against notes is the ledger's work. Without a built ledger, notes give no facts, so nothing is compared.

## Derived values

Some answers need a computation: a tumour volume, an ALBI score, a change over time. These are cited as **derived**, with:

- the method in plain words ("voxel count of the GTVp mask times voxel volume");
- the inputs, each a read from this question;
- the result value and unit.

A derived value must be one that a tool returned: a score or series summary from the controller, a number a sandbox script printed, or a measurement TotalSegmentator reported. A value worked out by hand from cells is refused.

## What is not evidence

Some tools help the model find things but are never evidence about the patient:

- **Reference sites** give background (what LI-RADS LR-5 means, typical anatomy). The model names the page in prose, without a marker.
- **The notes ledger** points to facts in the notes. The model then reads the passage itself with `fetch` and cites that read.
- **Navigation** tools (search, DICOM trees, links) lead to a read; the read is what gets cited.

A tool nobody declared is treated as background, so a new tool can never become evidence by accident. The system prompt's citing rule is generated from the same declarations the verifier uses, so the model is told exactly what will pass. [Tools](../reference/tools.md) lists every tool's class.

## What the checks do not cover

The verifier proves that a claim came from the source it cites. It does not prove the source is right, and it does not check the meaning of prose without numbers or quotes: "no nodal disease [cite:c3]" passes if `c3` is a real read of the right kind. A model's reading of an image is marked with `!` on the page because nothing can check it. A computed value shows that the tool returned it, not that the tool's method suits the question. Review the cited sources for anything that matters.
