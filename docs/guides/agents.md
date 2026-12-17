# Define an agent

An agent is a subagent: the same tool loop in a fresh context, with one task, the skills it carries, the tools it is granted, and the kinds of case file it may open. It does the reading away from the main conversation and returns checked findings the main model cites.

The main model, the router, is not an agent file. Its prompt stays in code. It gets every harness tool, plus MCP servers marked `router`.

## Who, how, must, now

A subagent's prompt is built from four parts. Each changes for its own reason, so each has one place, and nothing is said twice.

| Part | Answers | Lives in | Changes when |
|---|---|---|---|
| Agent | Who answers, on which files, with which tools, within which budget | `agents/<name>.md` | The division of work changes |
| Skill | How one kind of work is done | `skills/<name>/SKILL.md` | The procedure changes |
| Rules | What every subagent must do | `subagent_rules` in `server/dispatch.py` | The contract the server enforces changes |
| Run | What is offered right now, which files there are, who else can be asked | Added to each run | A server connects, the sandbox is turned on |

So an agent file holds no procedure, a skill names no agent, and neither says "if the sandbox is on": the run says what is off, and why.

## The agents that ship

| Agent | Reads | Skills | Not for |
|---|---|---|---|
| `dicom`, imaging analyst | DICOM | `dicom-series`, `image-measurement`, `anatomy-segmentation`, `neck-nodal-levels`, `radiology-reference` | Report conclusions, lab values |
| `notes`, chart abstractor | Notes | `chart-evidence`, `clinical-timeline`, `tumor-profile`, `radiotherapy-course`, `source-conflicts` | Lab trends and scores, anything on the images |
| `tabular`, table analyst | Tables | `table-reading`, `clinical-scores` | Values in notes, anything on the images |

The agents split the case by kind of file. Comparing what the kinds say is the router's work: it sees every agent's findings, and no agent does. It loads `source-conflicts` for that, the same skill `notes` carries for two notes that disagree, and lists what it finds under [`discrepancies`](../reference/answer-format.md#sources-that-disagree).

## The file

```markdown
---
name: dicom
description: Imaging analyst. Finds and reads the scans, structure sets and segmentations, and measures on them
not_for: what a radiology or pathology report concluded (notes), or lab values and scores (tabular)
reads: dicom
skills: dicom-series, image-measurement, anatomy-segmentation, neck-nodal-levels,
  radiology-reference
tools: dicom_tree, dicom_groups, links, describe, fetch, exec, view_image,
  reference_search, reference_read, mcp__totalseg__*, mcp__mira-neck__*
max_steps: 24
---
# Imaging analyst

You answer from this case's images: ...

## Order of work

1. Find the series first, every time (dicom-series). ...

## A finished answer holds

- The series it rests on: modality, description and date.
- ...
```

| Key | | What it does |
|---|---|---|
| `name` | Optional | The file is `agents/<name>.md`, and this matches it. Lowercase letters, digits and underscores, starting with a letter, because findings are cited by it (`dicom.1`). `router` is refused: it is the main model's. |
| `description` | Required | What the agent does. The router and the other agents see it. |
| `not_for` | Optional | What it does not do, naming who does. The router sees it, and so does the agent. |
| `reads` | See below | The kinds of case file it may open: `note`, `structured`, `dicom`. Left out, it opens none. |
| `skills` | Optional | Skills to carry, in order. Each must exist. |
| `tools` | Required | The only grant. A plain tool name, an exact `mcp__<server>__<tool>`, or `mcp__<server>__*`. |
| `max_steps` | Optional | Turns before it must answer, default 16. The agent is told. |
| `model_api`, `model`, `reasoning_effort` | Optional | Prefer [`[agent.<name>]`](../reference/harness-config.md), so a shared file does not hard-code one deployment. |

The body is required. It has two sections in the agents that ship:

- **Order of work**: which skill for which kind of task, cheapest first, and when to stop.
- **A finished answer holds**: what a complete answer contains, what goes under abstentions, and what goes under needs.

## Scope

`describe` and `fetch` read every kind of file, so a tool grant cannot keep an agent to its own kind. `reads` does. A read of another kind is refused with a message that tells the agent to put what it lacks under needs, and its list of case files holds only its own kinds. An agent is offered to the router only when the case holds something it reads.

`reads` and `tools` cannot contradict each other: granting `describe` or `fetch` with no `reads`, or `notes_search` without `note`, stops startup.

!!! note "The sandbox sees the whole case"
    `exec` mounts the case folder read-only, so `reads` is not a boundary for an agent that holds it. Grant `exec` to agents that measure.

## Grants

The `tools` line is the only grant, and it is checked when a tool is called, not only when tools are listed: a model that names a tool it was never offered gets an error.

A grant is a permission, not a dependency. `mcp__totalseg__*` becomes that server's tools once it has connected, and no others. A tool that is granted but unavailable is not offered: the sandbox being off drops `exec` and `view_image`, and a server that has not connected drops its tools.

A grant may name a server this checkout has not registered, such as one that lives only in a gitignored `configs/mcp.local.json`. Startup logs a warning once and continues:

```text
agents/dicom.md grants mira-neck, which is not registered here; its tools are not offered
```

`spawn_subagent` cannot be granted, because a subagent cannot spawn. Neither can `load_skill`, because an agent's skills are already in its prompt.

## Skills in a run

A skill an agent carries is used in a run only when every tool the skill `requires` is offered to that agent. Otherwise its text is left out, and the agent is told:

```text
Skills you cannot use in this run: image-measurement (the sandbox is off); neck-nodal-levels
(mira-neck is not connected). If the task needs one, say so under needs. Do not estimate instead.
```

At startup, the grant has to cover every carried skill's `requires`, or that skill could never be used.

## What it is told

The system prompt is, in order:

1. The subagent rules: report what the files show, cite what was read, the answer schema.
2. The agent's body.
3. Each skill it can use, under its name.
4. This run: what can be cited, how many turns it has, the skills it cannot use, what is not its work, the other agents, and its case files.

## What it returns

One JSON object (`SubagentReply` in `core/verifier/schema.py`):

| Field | Holds |
|---|---|
| `response`, `citations` | The answer and its citations, checked like the router's own answer. Each citation that holds becomes a finding. |
| `abstentions` | What the task asked for that its files do not say |
| `needs` | What it lacks, each with `what`, `why`, and `from`: the agent that can supply it |
| `facts` | The keyed values behind its citations, such as `lab.afp`, under the notes ledger's attribute names |

The server holds it to three things:

- **It cites what it read in this run.** A path it did not open is not evidence, and neither is another run's read.
- **Every claim is cited.** A plain-text reply is sent back, whether the agent read the case, only searched it, or called nothing. A reply that cites nothing may only report gaps, and then the router is shown its abstentions and needs, not its prose.
- **An answer from reference pages alone is plain text.** The run looked some up, and saw nothing of the patient. The router gets it marked `background`.

## Hand-offs

An agent cannot ask another agent. It returns a need, the router asks the agent named in `from`, and then asks the first one again with what came back as `context`. A Child-Pugh score is the usual case: the labs are in the tables, and the grades of ascites and encephalopathy are in the notes.

## How the router chooses

`spawn_subagent` lists each agent with its description, what it is not for, the skills it can use now, and the ones it cannot, with why. The list is built for each question, so it follows what is connected:

```text
- dicom: Imaging analyst. Finds and reads the scans, ... Not for what a radiology or pathology
  report concluded (notes), ... Skills now: dicom-series, radiology-reference. Not now:
  image-measurement (the sandbox is off); ...
```

The router is told to launch an agent when it has a skill that is not in its own list, or when the work takes many reads or several steps of one kind; to do a quick lookup itself; to launch several agents in one turn when a question spans areas; and to write a task that stands alone and says what to find, not how: the agent's skills choose the method, and an agent follows its skill when a task suggests another. Its own list holds the skills it can follow with its own tools ([Write a skill](skills.md#how-it-is-used)).

## Add an agent, or a skill?

- **Same files and tools, a new kind of question**: add to a skill, or write a new skill and list it on an agent.
- **A procedure that two agents need**: a skill, carried by both.
- **A tool only some work should have** (a new model server, the sandbox): a skill that requires it, on the agent that does that work.
- **A different set of files, a grant others should not have, or work that would crowd out an agent's context**: a new agent.
- **A step the router can do in one or two reads**: neither.

An agent whose description could be another's is one agent too many. Write `not_for` first: if you cannot say what it leaves to the others, it has no job of its own.

## What stops startup

The server stops and names the file when an agent could not work as written: a key nobody reads (`tool:` for `tools:`), a key given twice, a name its findings could not carry, no description or body, no tools, an unknown skill or plain tool, a skill or tool listed twice, reads that its tools contradict, a skill's `requires` left uncovered, or a bad `max_steps` or `model_api`. So does a `[agent.<name>]` table with no file, or with a key nobody reads.

What would load and work badly is in `tests/harness/test_definitions.py`: an agent that does not say when to use a skill it carries, a tool no skill of its uses, a tool one of its skills uses that it is not granted, a `not_for` that forgets another agent, two agents with one job.

## Local overrides

`configs/harness.toml` holds overrides only. They win over the file:

```toml
[agent.dicom]
max_steps = 32
reasoning_effort = "high"
# enabled = false    # its skills stay loadable; this agent is not offered
```

A leftover `[subagent.*]` table stops startup: those tables moved here and to `agents/`.

## Budgets and finding ids

Agents of one question share a budget: 3 runs of one agent, 8 runs in all. The same task, context and resources asked twice returns the first answer and does not count again.

Findings are keyed by the agent name. The first checked citation from the DICOM agent is `dicom.1`, the next `dicom.2`. The main model cites them as `[cite:dicom.1]` and does not copy the citation.
