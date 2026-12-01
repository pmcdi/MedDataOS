# Write a skill

A skill is the know-how for one capability: what to read, in what order, how to cite it, and when to stop. Skills are plain Markdown in `skills/<name>/SKILL.md`, so a clinician or domain lead can review and edit them without touching Python.

A skill says how, and nothing about who. Which agents carry it, and which tools they may call, is in their files. See [Define an agent](agents.md).

## The skills that ship

| Skill | What it produces | Needs | Carried by |
|---|---|---|---|
| `dicom-series` | The right series, and what its headers say | DICOM tools | `dicom` |
| `image-measurement` | A volume, diameter or HU statistic, by script | Sandbox | `dicom` |
| `anatomy-segmentation` | Normal anatomy on CT; a vertebral level | TotalSegmentator | `dicom` |
| `neck-nodal-levels` | The nodal levels a structure lies in | mira-neck | `dicom` |
| `radiology-reference` | Background from allowlisted sites | Reference tools | `dicom` |
| `chart-evidence` | A documented fact and its quote | Note tools | `notes` |
| `clinical-timeline` | When things happened, and how sure the date is | `fetch` | `notes` |
| `tumor-profile` | A tumour's features, each from the source that establishes it | `fetch` | `notes` |
| `radiotherapy-course` | What was prescribed, delivered to date and completed | `fetch` | `notes` |
| `source-conflicts` | Both sides of a disagreement, and which to prefer | `fetch` | `notes`, and the router between sources |
| `table-reading` | Values, trends and rows, with their cells | `describe`, `fetch` | `tabular` |
| `clinical-scores` | A score or interval, its inputs, and what is missing | `describe`, `fetch` | `tabular` |

## The file

```markdown
---
name: image-measurement
description: Measure on the images with code - a structure's volume, diameter or extent, a distance, HU or intensity statistics. For an answer that is a number taken from voxels rather than from a header or a report.
requires: fetch, exec
uses: view_image
---
# Image measurement

Takes a number from the voxels with a script, so that it can be checked.

## Steps

1. Read the structure from its RTSTRUCT or SEG: `fetch` `view=volume` with `roi=<name>`, ...

## Cite

- The value is a derived citation. `cite` is the exec token, ...

## Limits

- Do not estimate a measurement from headers or a preview.
```

| Key | | What it does |
|---|---|---|
| `name` | Required | The folder's name: lowercase words joined by hyphens. |
| `description` | Required | What it produces and when to use it. The router decides from it when to load the skill, so name the kinds of question it covers. |
| `requires` | Optional | The tools without which the procedure cannot be followed. A long list may continue on indented lines. |
| `uses` | Optional | Tools the procedure is better with and can do without. |

`license`, `compatibility` and `metadata` are allowed and ignored, so a skill can move between this harness and others that read the [Agent Skills](https://agentskills.io/specification) format, such as Claude Code and LangChain's Deep Agents. `tools` and `allowed-tools` grant nothing here: startup warns that grants belong in `agents/<name>.md`. Any other key, a name that is not the folder's, a missing description or body, and a tool that does not exist stop startup.

The body has three sections:

- **Steps**: what to read first, in which view, and what to check before using a value.
- **Cite**: the citation kind, and for a computed value what `result.value`, `inputs` and `method` hold.
- **Limits**: what this procedure must not claim, and when to say that the case cannot answer.

## When a skill can be used

`requires` is a precondition. It is checked at startup (an agent that carries the skill has to grant every name; a grant of `mcp__totalseg__*` covers any tool of that server, and a required `mcp__totalseg__*` is covered by a grant of any one of its tools) and again in each run. A skill whose tools are not offered in a run is left out of the prompt, and the agent is told which skill it is missing and why. So the text never hedges: write "measure with `exec`", not "if `exec` is offered". Only a tool under `uses` may be absent, and only there say what to do without it.

This is the reason to split by capability. One skill that covered headers, measurement and segmentation would be unusable whenever any one of them was.

## How it is used

- **By an agent**: the skills it lists are in its prompt, when they can be used. It does not call `load_skill`. `uses` is not checked against the agent's grant, since one skill serves several agents and the router, so each run lists the tools its skills name that it cannot call, and tells it to skip those steps.
- **By the router**: it sees the name and description of every skill it can follow with its own tools, and calls `load_skill` for the text. A skill that needs tools only an agent has is not in that list; the agent's line on `spawn_subagent` names it.

When the router loads a skill and lacks a tool the skill `uses` that an agent can use right now, the reply adds a note naming that agent. When no agent can, the note says why.

## Writing good instructions

- **One capability per skill.** If two parts need different tools, or two agents would want different parts, split it.
- **Say what to read first**, and which view. Most wrong answers come from reading the wrong thing.
- **Name every field, view and tool in code style.** Each name in backticks has to be one the tools really use: `tests/harness/test_definitions.py` collects them from the tools and fails on any other. A promise in plain words is not checked, and the first DICOM skill sent the model to headers for a slice thickness that no read returns.
- **Say how to cite**, down to what is refused. The refusals in a run's log (`reply 1/7 refused: …`) are the best source: a date given as a series cell, cells on a score, and `× 10³` read as the number 10 each became a line in a skill.
- **Say when to stop.** What the procedure cannot establish, and what is an abstention.
- **Do not repeat the rules.** What every answer must do is in the citation rule, and the server checks it.
- **Test it on real questions.** Add eval questions for the capability and compare runs before and after a change ([Run the evals](evals.md)).
