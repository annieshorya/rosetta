"""The LangGraph graph with a scripted model, so no LLM or workspace is needed."""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from rosetta.agent.graph import GAVE_UP, MAX_TOOL_ROUNDS, ask, build_agent, read_prompt
from rosetta.agent.privacy import find_contact_details, redact
from semantic_fixtures import ROOT


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@tool("rosetta__ai__get_customer_summary")
def summary(customer_id: int) -> str:
    """One customer."""
    return f"customer {customer_id}: risk_band high"


@tool("drop_table")
def not_governed(name: str) -> str:
    """Not on the allow-list."""
    return name


def call(n):
    request = {"name": "rosetta__ai__get_customer_summary", "args": {"customer_id": n}, "id": f"c{n}"}
    return AIMessage(content="", tool_calls=[request])


def agent(*messages):
    return build_agent(ScriptedModel(messages=iter(messages)), [summary], "rules")


def test_the_model_calls_a_tool_and_answers_from_the_result():
    state = agent(call(31), AIMessage(content="Customer 31 is at high risk.")).invoke(
        {"messages": [{"role": "user", "content": "Is 31 at risk?"}]}
    )
    results = [m.content for m in state["messages"] if isinstance(m, ToolMessage)]
    assert results == ["customer 31: risk_band high"]
    assert state["messages"][-1].content == "Customer 31 is at high risk."


def test_only_governed_tools_are_accepted():
    with pytest.raises(ValueError, match="drop_table"):
        build_agent(ScriptedModel(messages=iter([])), [summary, not_governed], "rules")


def test_the_guard_removes_contact_details_and_the_original():
    state = agent(AIMessage(content="Email priya.nair.7@example.com or call 0412 345 678.")).invoke(
        {"messages": [{"role": "user", "content": "Contact?"}]}
    )
    assert state["messages"][-1].content == "Email [email removed] or call [phone removed]."
    assert "priya" not in str(state["messages"])


def test_a_model_that_never_stops_calling_tools_is_stopped():
    assert ask(agent(*[call(i) for i in range(MAX_TOOL_ROUNDS + 5)]), "loop") == GAVE_UP


def test_redaction_leaves_ordinary_numbers_alone():
    text = "Customer 4125 spends 187.72 AUD, used 3120.0 MB, invoice INV-2026-051883, service 104521."
    assert redact(text) == text
    assert len(find_contact_details("+61412345678, 0412 345 678, a.b@c.com.au")) == 3


def test_the_generated_phone_formats_are_all_caught(small):
    for row in small.feeds["crm_customers"]:
        assert redact(row["mobile"]) == "[phone removed]", row["mobile"]


def test_the_prompt_states_the_rules():
    prompt = read_prompt(ROOT / "semantic", "v1")
    assert "Never guess" in prompt and "date of birth" in prompt
    with pytest.raises(ValueError):
        read_prompt(ROOT / "semantic", "../v1")
