# Atlas

A small team assistant agent, built incrementally as the practice project for the
Agentic AI Developer Program.

**Status: Module 0, plus `code_agent` (TOR-27399).** This is the project skeleton — the package layout, tooling and
environment are in place. Each module of the program adds
a layer: schemas and async clients, then a single tool-calling agent, then retrieval,
then multiple agents, and so on.

## Requirements

- [uv](https://docs.astral.sh/uv/) — manages the Python version, the virtual
  environment and the dependencies
- A Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey)

You do not need to install Python yourself. uv reads `requires-python` and fetches a
matching interpreter; this project is pinned to 3.12.

## Setup

```bash
git clone https://github.com/rs-piyush-talegaonkar/atlas.git
cd atlas
uv sync
```

`uv sync` creates `.venv` and installs everything from `uv.lock`, so you get the exact
same package versions this was developed against.

Then create your local environment file:

```bash
cp .env.example .env
```

and put your Gemini API key in it. `.env` is git-ignored and must never be committed.

## Commands

| | |
|---|---|
| `uv run pytest` | run the test suite |
| `uv run pytest --cov` | run with coverage |
| `uv run ruff check .` | lint |
| `uv run ruff format .` | format |
| `uv add <package>` | add a dependency and update the lock file |

There is no need to activate the virtual environment — `uv run` executes inside it.

## Layout

```
src/atlas/
├── schemas/   Pydantic models: inputs, outputs, tool results
├── tools/     every network or database call lives here
├── agents/    agent definitions and prompts
└── api/       HTTP layer
tests/         pytest suite
evals/         agent evaluation sets
```

The separation is the point: tools own all I/O, agents own behaviour and prompts, and
schemas define the typed boundary between them. Keeping network calls out of agent
code is what makes the agents testable with a fake model.

## The code agent

`src/atlas/agents/code_agent/` answers questions about a GitHub repository by
reading its code. It is built on [Google ADK](https://adk.dev/) 2.x and
orchestrated **dynamically**: an LLM coordinator decides at run time which
scouts to call, with what request, and whether to send one back for more.

```mermaid
flowchart TD
    USER([question])
    COORD["code_agent - coordinator<br/>holds no GitHub tools"]

    S1["structure_scout<br/>list_repo_files"]
    S2["dependency_scout<br/>list_repo_files, read_repo_file"]
    S3["code_scout<br/>search_repo_code, read_repo_file"]

    OUT([answer])

    USER --> COORD
    COORD -.->|tool call: request| S1
    COORD -.->|tool call: request| S2
    COORD -.->|tool call: request| S3
    S1 -.->|report| COORD
    S2 -.->|report| COORD
    S3 -.->|report| COORD
    COORD --> OUT
```

Dotted edges are optional: the coordinator's model chooses them per question.
A question about one dependency calls `dependency_scout` alone; a question
about models and versions calls two or three, and may call `code_scout` again
with exact file paths once `structure_scout` has found them.

### How the dynamic call works

The scouts are the coordinator's `sub_agents` with `mode="single_turn"`. ADK
2.x wraps each such sub-agent as a tool on its parent, named after the agent
and described by its `description`. When the coordinator calls one, the scout
runs to completion on its own tools and its final text comes back as the tool
result, so control always returns to the coordinator, which writes the answer.

ADK offers two other ways to put agents under an LLM's control:

| mechanism | what happens | when to use it |
|---|---|---|
| `sub_agents`, `mode="single_turn"` (used here) | sub-agent runs as a tool call, result returns to the caller | the caller must combine several specialists' results |
| `sub_agents`, `mode="chat"` (default) | model calls `transfer_to_agent`; the sub-agent takes over the conversation | routing a user to the right specialist, who then talks to them directly |
| `tools=[AgentTool(agent)]` | explicit wrapper, same shape as single_turn | wrapping an agent that is not a sub-agent, or one shared between parents |

Each scout's `description` is therefore a routing rule ("Use when the question
is about ..."), and the scouts set `disallow_transfer_to_parent` and
`disallow_transfer_to_peers` because ADK otherwise hands even a single-turn
sub-agent a `transfer_to_agent` tool, which `code_scout` used mid-task.

The tool split still matters: the coordinator can fetch nothing itself, so it
cannot cite a file no scout opened. `tests/test_agent_structure.py` asserts
this and the rest of the wiring.

The previous version was a static graph (fan out to all three scouts, join,
reporter). It is in the git history at `676dbb1`. There is no like-for-like
benchmark, but on `gemini-3.1-flash-lite` a narrow dependency question called
one scout (3 tool calls, 26 s) and a two-part models-and-version question took
12 tool calls in about a minute. The graph ran every scout on every question; its one
completed run made 36 calls in 626 s, before the loop guard existed.

Run it with the ADK dev UI, which renders the graph and every tool call as a
trace you can step through, including each coordinator-to-scout call:

```bash
uv run adk web src/atlas/agents --port 8000
```

Configuration lives in `.env` (see `.env.example`):

| variable | purpose |
|---|---|
| `GOOGLE_API_KEY` | Gemini key from Google AI Studio |
| `GITHUB_TOKEN` | fine-grained PAT; Contents and Metadata read-only is enough |
| `GITHUB_REPO` | repository to read, as `owner/name` |
| `ATLAS_MODEL` | model override. Free-tier flash models allow only 20 requests per day, flash-lite 15 per minute |

Note that the agent reads the repository's **default branch on GitHub**, not
your local working tree. Unpushed work is invisible to it.

## Learning log

[`LEARNING_LOG.md`](LEARNING_LOG.md) carries the per-module notes — what was built,
what the measurements said, and what went wrong. Model comparisons, token and latency
numbers and cost estimates go there rather than in commit messages.
