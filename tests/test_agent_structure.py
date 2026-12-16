"""Structural tests for the dynamically orchestrated code_agent.

These assert the design decisions rather than the behaviour: no model is
called and no network is touched. The coordinator's routing choices live in a
prompt and cannot be unit-tested, but the guarantees around it are structural
- the coordinator cannot cite a file it never fetched because it holds no
GitHub tools - and a guarantee worth making is worth asserting.
"""

from __future__ import annotations

from google.adk.flows.llm_flows.extensions._agent_transfer import _get_transfer_targets

from atlas.agents.code_agent import agent as mod

SCOUTS = ("structure_scout", "dependency_scout", "code_scout")


def tool_names(llm_agent) -> set[str]:
    return {getattr(t, "__name__", getattr(t, "name", str(t))) for t in llm_agent.tools}


def test_the_root_is_an_llm_coordinator_over_all_three_scouts():
    assert [a.name for a in mod.root_agent.sub_agents] == list(SCOUTS)


def test_every_scout_is_called_as_a_tool_not_handed_control():
    # single_turn makes ADK wrap the scout as a tool whose result returns to
    # the coordinator; chat mode would hand the conversation over instead.
    for name in SCOUTS:
        assert getattr(mod, name).mode == "single_turn"
    offered = {t.name for t in mod.root_agent._build_mode_tools()}
    assert offered == set(SCOUTS)


def test_nothing_can_transfer_control():
    assert _get_transfer_targets(mod.root_agent) == []
    for name in SCOUTS:
        assert _get_transfer_targets(getattr(mod, name)) == []


def test_the_coordinator_holds_no_github_tools():
    # ADK appends the scout wrappers to .tools itself; those are its only tools.
    assert tool_names(mod.root_agent) == set(SCOUTS)


def test_each_scout_holds_only_the_tools_its_brief_needs():
    assert tool_names(mod.structure_scout) == {"list_repo_files"}
    assert tool_names(mod.dependency_scout) == {"list_repo_files", "read_repo_file"}
    assert tool_names(mod.code_scout) == {"search_repo_code", "read_repo_file"}


def test_no_scout_can_search_and_list_at_once():
    # Overlapping remits make the scouts duplicate each other's work.
    for name in SCOUTS:
        tools = tool_names(getattr(mod, name))
        assert not {"list_repo_files", "search_repo_code"} <= tools


def test_every_scout_description_says_when_to_use_it():
    # The coordinator routes on these descriptions, so they are routing rules.
    for name in SCOUTS:
        assert "Use when" in getattr(mod, name).description


def test_every_scout_carries_the_loop_guard():
    for name in SCOUTS:
        assert "Never repeat a tool call" in getattr(mod, name).instruction


def test_the_coordinator_is_told_an_empty_search_proves_nothing():
    assert "not evidence that something is absent" in mod.root_agent.instruction


def test_every_model_request_retries_throttling_and_saturation():
    for agent in (mod.root_agent, *(getattr(mod, n) for n in SCOUTS)):
        assert agent.generate_content_config is mod.RETRY
    retry = mod.RETRY.http_options.retry_options
    assert {429, 503} <= set(retry.http_status_codes)
    # A 429 asks for a retry up to about 58 seconds out.
    assert retry.max_delay >= 60.0
