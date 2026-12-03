# Check saved answers

`pixi run verify` checks every saved answer of a case again, against the case folder, with no model and no network. Use it before you rely on an old answer, after the case folder changed, or to show someone else that an answer still holds.

```bash
pixi run verify data/RADCURE-0006
pixi run verify data/RADCURE-0006 --run 474123b5e516468bbaafc67f50ac525c
pixi run verify data/RADCURE-0006 --session <session_id> --json
```

`--store` points at a store folder other than `MEDDATAOS_STORE`. The exit status is 0 when every check passed, 1 when one failed, and 2 when the case has no saved answers or the arguments are wrong.

## What it checks

Each answer is kept in the [audit](../reference/storage.md#audit-run) with the command behind each citation, so each read can be repeated.

| Check | Passes when |
|---|---|
| `audit chain` | The run's hash matches what is stored for it, and follows the run before it. |
| `file …` | The file still has the SHA-256 it had when the question read it. |
| `quote …` | The quote is still at its characters in the note. |
| `cell …` | The cell still holds the value the citation names. |
| `computed …` | A value from a table is one the read still returns; a value from a run of code is one the run printed. The run is not repeated. |
| `output …` | What the run printed still matches the hash taken when it ran. |
| `metadata …` | The series still gives the header fields the citation names. |
| `numbers` | Every number and date in a sentence is in what the sentence cites, as when the answer was checked. |

A changed file fails its `file` check, and fails the quotes and cells that read it if they changed with it.

## What it cannot check

What a model judged needs a model to judge again: a description of an image (`image read …`, shown as not checked), and whether a quote supports its sentence. A run of code is not repeated, since it may need the sandbox and may not give the same output twice; its value is checked against what it printed. Runs saved before this check existed have no hashes and no findings text, and say so.

The audit chain shows a change only to someone who kept a later hash somewhere the store's owner cannot rewrite. Copy the `Audit head` line it prints, for example into a ticket or a signed message, when you want later runs to be checkable against it.
