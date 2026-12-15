# Storage

## The project

`pixi run serve` keeps everything in `.meddataos/` in the current folder (the repository root under pixi), or in the folder named by `--project` or `MEDDATAOS_PROJECT`:

| Path | What it holds |
|---|---|
| `patients.json` | Each patient's id, name and where their folder is. |
| `patients/<id>/store/` | Chats, pins, reviews, audit runs and tables attached to a question. |
| `patients/<id>/cache/` | Notes ledger, workspaces and reference index. Rebuilt when deleted; the ledger costs model calls. |
| `uploads/<id>/` | Patient folders sent from a browser. |
| `logs/<id>.log` | Output of that patient's server. |

A patient added by path is read where it is. MedDataOS writes nothing in a patient's folder. Treat `.meddataos/` as patient data: it is closed to other users of the machine and ignored by git.

The id is the folder's name, with a number when another patient has it (`P001-2`). It is the patient's address on the page and never changes. The name is what the page shows; change it with **⋯** beside the patient in the sidebar. MedDataOS does not send the name to the model, which does see the folder's name.

**Remove**, also under **⋯**, takes a patient off the list and leaves their folder, uploaded copy and chats where they are. Add the same folder again to bring the chats back or start fresh. To delete the data as well, remove the patient, then delete `patients/<id>/`, `logs/<id>.log` and, if they were uploaded, `uploads/<id>/`.

## Chats

Chats, pins, review checklists, and audit runs for one patient are stored in SQLite, at `<store>/<hash>/store.db`, where `<hash>` is the first 16 hex characters of the SHA-256 of the resolved case path. `<store>` is `patients/<id>/store` in the project. With `pixi run serve <folder>` it is `data/cases`; chats saved there are copied into the project the first time the same folder is opened in a project. The database holds question text and answers, so treat it as patient data.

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

Each run stores the question, start and finish times, `duration_ms`, `outcome` (`success`, `failure`, or `fallback` when the router's answer was refused every time and the checked findings were shown instead), the step list, tool calls, citation-check refusals, the delivered answer, and citation summaries.

A tool call in the export is the cite token, tool name, file label, modality, `web_path`, and `by`: `router`, or the subagent that made the read. A refusal is the attempt number and the problem string. A citation summary keeps `cite`, `id`, `kind`, `web_path`, `summary`, `agent`, `inputs`, `finding`, and `basis` when those fields are present. A consult step keeps the question, context, and reply.

The export leaves out file bodies, evidence quotes, and the correction prompt sent back to the agent.

## How to read it

In the chat panel, **Export audit** downloads the current conversation. While the server is running:

| Route | Returns |
|---|---|
| `GET /api/session/{session_id}/audit` | Runs for that chat, newest first. |
| `GET /api/patients/{patient_id}/audit` | Runs for that patient across chats. |

Both accept `limit` (default 100, maximum 500).

From the shell, the same rows are in `audit_runs`:

```bash
sqlite3 .meddataos/patients/<id>/store/<hash>/store.db \
  "SELECT run_id, outcome, started_at, question FROM audit_runs ORDER BY started_at DESC LIMIT 10;"
```
