"""A GitHub code-reading agent, orchestrated dynamically by an LLM coordinator.

The coordinator owns no GitHub tools. Its three scouts are sub-agents in
``single_turn`` mode, which ADK 2.x exposes to the coordinator as callable
tools. The coordinator's model decides, per question, which scouts to call, in
what order, with what request, and whether to call one again. Each scout runs
to completion and its report comes back as a tool result, so control never
leaves the coordinator and it writes the final answer itself.

                        +--> structure_scout   (list_repo_files)
    user --> coordinator +--> dependency_scout (list_repo_files, read_repo_file)
                        +--> code_scout        (search_repo_code, read_repo_file)

Compared with the earlier static graph (fan out to all three, join, report),
a narrow question now costs one scout instead of three, and a follow-up can
send a scout back with a sharper request. The price is that the plan is no
longer visible in code: it lives in the coordinator's instruction.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.genai import types

from atlas.tools.github import list_repo_files, read_repo_file, search_repo_code

# adk web is launched from an arbitrary working directory, so point dotenv at
# the project root rather than trusting the cwd.
load_dotenv(Path(__file__).resolve().parents[4] / ".env")

# Model choice on the free tier is a quota decision as much as a capability
# one: the full flash models allow only 20 requests PER DAY, while flash-lite
# allows 15 per minute with a far larger daily budget.
MODEL = os.environ.get("ATLAS_MODEL", "gemini-3.8-flash")

# Retry at the HTTP layer, per model request. The static graph used a node
# RetryConfig, but a single_turn sub-agent runs inside the coordinator's tool
# call rather than as a workflow node, so that hook no longer covers every
# request. Retrying one request is also the narrowest unit: nothing that
# already succeeded is repeated. 429 is a per-minute quota on flash-lite and
# asks for a wait of up to ~58s, so the ladder starts at 5s and tops out at 75s.
RETRY = types.GenerateContentConfig(
    http_options=types.HttpOptions(
        retry_options=types.HttpRetryOptions(
            attempts=6,
            initial_delay=5.0,
            max_delay=75.0,
            exp_base=2.0,
            jitter=0.3,
            http_status_codes=[429, 500, 503],
        )
    )
)

# gemini-3.1-flash-lite looped on an identical list_repo_files call 19 times
# in a row. Stating the rule explicitly is cheaper than hoping the model infers
# it, and it holds for stronger models under an ambiguous result too.
LOOP_GUARD = """

Never repeat a tool call you have already made with identical arguments: the
answer will not change. If a result does not move you forward, change the
argument or stop and report what you have. Stopping early beats calling the
same tool again."""

# ADK still offers a single_turn sub-agent transfer_to_agent back to its parent
# and peers, and code_scout used it mid-task in testing. A scout's job ends by
# returning its report to the coordinator's tool call, so close both exits.
SCOUT_SCOPE = {"disallow_transfer_to_parent": True, "disallow_transfer_to_peers": True}

# The coordinator reads each scout's description to decide whether to call it,
# so the descriptions are routing rules, not labels. Say when to use each one.
structure_scout = LlmAgent(
    model=MODEL,
    name="structure_scout",
    mode="single_turn",
    **SCOUT_SCOPE,
    description=(
        "Lists directories to map the repository layout. Use when the question "
        "is about where things live, what modules exist, or how the project is "
        "organised."
    ),
    instruction="""Map the parts of the repository layout that bear on the request.

Walk the tree with list_repo_files, following only where the request points.
Do not enumerate the whole repository. Report the paths you saw."""
    + LOOP_GUARD,
    tools=[list_repo_files],
    generate_content_config=RETRY,
)

dependency_scout = LlmAgent(
    model=MODEL,
    name="dependency_scout",
    mode="single_turn",
    **SCOUT_SCOPE,
    description=(
        "Reads manifests such as pyproject.toml, package.json or pom.xml. Use "
        "when the question is about libraries, versions, build tooling or "
        "project configuration."
    ),
    instruction="""Establish what this project depends on and how it is configured.

Find and read the manifests that bear on the request with list_repo_files and
read_repo_file. Quote versions exactly as written. If there is no manifest,
say so."""
    + LOOP_GUARD,
    tools=[list_repo_files, read_repo_file],
    generate_content_config=RETRY,
)

code_scout = LlmAgent(
    model=MODEL,
    name="code_scout",
    mode="single_turn",
    **SCOUT_SCOPE,
    description=(
        "Searches the source and reads the matching files. Use when the "
        "question is about what code does, where a symbol is defined, or "
        "whether something is implemented."
    ),
    instruction="""Find the source code that answers the request.

Search for the symbols or phrases from the request with search_repo_code, then
read only the files the search points at. Quote the exact path of every file
you open. If the request names file paths, read exactly those and do not
search. If a search comes back empty with a note, do not retry it with
rephrased queries: the index is not covering this repository. Report that the
search index returned nothing, which is not the same as the code being absent,
and stop."""
    + LOOP_GUARD,
    tools=[search_repo_code, read_repo_file],
    generate_content_config=RETRY,
)

SCOUTS = (structure_scout, dependency_scout, code_scout)

root_agent = LlmAgent(
    model=MODEL,
    name="code_agent",
    description="Answers questions about a GitHub repository by reading its code.",
    instruction="""You answer a developer's questions about one GitHub repository.

You cannot read the repository yourself. Your scouts can, and you call them as
tools: structure_scout, dependency_scout and code_scout. Each one's
description says when to use it.

Plan before you call:
- Call only the scouts the question needs. A question about one dependency
  needs dependency_scout alone; do not call all three by habit.
- Give each scout a specific request, not the raw question: name the files,
  symbols or directories you want it to look at when you can.
- If a report leaves the question open, call a scout again with a narrower
  request, or call a different one. Stop after at most four scout calls.
- An empty code search is not evidence that something is absent: GitHub's
  search index can miss a repository entirely. Before you say something does
  not exist, have structure_scout list the directory where it would live down
  to individual files, then send code_scout the exact file paths to read, for
  example "read src/pkg/models/user.py and src/pkg/models/order.py". Never
  send code_scout to search again after a search came back empty.
- Never conclude something is absent while a directory that plausibly holds
  it has files nobody has read.

Then answer. Lead with the answer itself, then the file paths it rests on.
Use only what the scouts reported: if they did not find something, say so
plainly instead of filling the gap with plausible detail. Questions that are
not about the repository you can answer directly, without calling a scout.""",
    sub_agents=list(SCOUTS),
    generate_content_config=RETRY,
)
