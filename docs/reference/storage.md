# Storage

Chats, pins, review checklists, and audit runs for the opened folder are stored in SQLite. The path is `data/cases/<hash>/store.db`, where `<hash>` is the first 16 hex characters of the SHA-256 of the resolved case path. `data/` is gitignored. The database holds question text and answers, so treat it as patient data.

A leftover `store.json` in that folder is imported once, then renamed `store.json.bak`.

Restarting the server on the same folder restores the rows. A question that was still running comes back idle. Its history stays. Tool-call scratch state (`calls`, `reads`, `cited`) is memory only and is not restored.

## Tables

| Table | What it holds |
|---|---|
| `sessions` | One row per chat: patient id, message history, and the last uploaded file path. |
| `pins` | Citation and text pins, keyed by patient and pin id. |
| `reviews` | Checklist state, keyed by patient and citation path. |
| `audit_runs` | One row per finished question. Append-only. |
| `meta` | Schema version and the case path. |

Sessions, pins, and reviews are rewritten when the page changes them. Audit runs are inserted when an answer is delivered, including a failure message.

## Audit run

Each run stores the question, start and finish times, `duration_ms`, `outcome` (`success`, `failure`, or `fallback` when the router's answer was refused every time and the checked findings were shown instead), the step list, tool calls, citation-check refusals, the delivered answer, citation summaries, the agents' findings, warnings, and two hashes.

A tool call in the export is the cite token, tool name, `arguments` (enough to repeat the read), file label, modality, `web_path`, and `by`: `router`, or the subagent that made the read. A read also keeps `sha256`, the hash of the file it opened (for a DICOM series, of every file in its folder by name). A run of code or an MCP tool keeps `output_sha256`, the hash of what it printed, and `output` itself when it is under 20,000 characters; an MCP tool also keeps `tool_digest`, the hash of its description and schema when it was listed. A refusal is the attempt number and the problem string. A citation summary keeps `cite`, `id`, `kind`, `web_path`, `summary`, `agent`, `inputs`, `finding`, and `basis` when those fields are present. A finding is its `id`, `agent`, and the `text` its agent wrote. A warning is what a check that only logs would have refused: `by` (the router or an agent), `check` (`quote_numbers`), and the `problem`. A consult step keeps the question, context, and reply.

The export leaves out file bodies, note text, and the correction prompt sent back to the agent. The delivered answer keeps its citations whole, quotes and cells included.

## The audit chain

Each run's `run_hash` is the SHA-256 of its stored fields and of `prev_hash`, the `run_hash` of the run stored before it. A run changed, removed or put in after it was written breaks the chain from there on, and [`pixi run verify`](../guides/verify.md) says where. This shows a change only to someone who kept a later hash somewhere the database's owner cannot rewrite: anyone who can write the database can rebuild the whole chain. Runs saved before the chain (schema version 1) have empty hashes; opening an older store adds the new columns.

## How to read it

In the chat panel, **Export audit** downloads the current conversation. While the server is running:

| Route | Returns |
|---|---|
| `GET /api/session/{session_id}/audit` | Runs for that chat, newest first. |
| `GET /api/patients/{patient_id}/audit` | Runs for that patient across chats. |

Both accept `limit` (default 100, maximum 500).

From the shell, the same rows are in `audit_runs`:

```bash
sqlite3 data/cases/<hash>/store.db \
  "SELECT run_id, outcome, started_at, question FROM audit_runs ORDER BY started_at DESC LIMIT 10;"
```
