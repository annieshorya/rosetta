"""The agent as a LangGraph graph.

    model -> tools -> model -> ... -> guard -> end

`model` decides which governed function to call, `tools` runs it, and `guard` removes contact details
from the final answer. The model and tools are passed in, so tests run the same graph with a scripted
model, and Databricks runs it with ChatDatabricks and the Unity Catalog functions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from langchain_core.messages import AIMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from rosetta.agent.privacy import redact
from rosetta.agent.tools import TOOL_NAMES

MAX_TOOL_ROUNDS = 6
GAVE_UP = "I could not answer that within the allowed number of steps. Please ask a narrower question."


def read_prompt(semantic_dir: str | Path, version: str) -> str:
    if not re.fullmatch(r"v[0-9]+", version):
        raise ValueError(f"Prompt version must look like v1, got {version!r}")
    return (Path(semantic_dir) / "prompts" / f"churn_agent_{version}.txt").read_text(encoding="utf-8")


def short_name(tool_name: str) -> str:
    """UCFunctionToolkit names a tool catalog__schema__function."""
    return tool_name.rsplit("__", 1)[-1]


def message_text(message) -> str:
    """Content is a string, or a list of blocks for some models."""
    if isinstance(message.content, str):
        return message.content
    return "".join(
        block if isinstance(block, str) else block.get("text", "") for block in message.content
    )


def build_agent(llm, tools: Sequence, system_prompt: str):
    unknown = sorted({t.name for t in tools if short_name(t.name) not in TOOL_NAMES})
    if unknown:
        raise ValueError(f"Not governed tools: {', '.join(unknown)}")
    model = llm.bind_tools(tools)

    def call_model(state: MessagesState):
        rounds = sum(1 for m in state["messages"] if isinstance(m, AIMessage) and m.tool_calls)
        if rounds >= MAX_TOOL_ROUNDS:
            return {"messages": [AIMessage(content=GAVE_UP)]}
        return {"messages": [model.invoke([SystemMessage(content=system_prompt), *state["messages"]])]}

    def guard(state: MessagesState):
        last = state["messages"][-1]
        text = message_text(last)
        clean = redact(text)
        # The same id replaces the message, so the original does not stay in the state.
        return {"messages": [AIMessage(content=clean, id=last.id)]} if clean != text else {"messages": []}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode(tools))
    graph.add_node("guard", guard)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition, {"tools": "tools", END: "guard"})
    graph.add_edge("tools", "model")
    graph.add_edge("guard", END)
    return graph.compile()


def ask(agent, question: str) -> str:
    """One question, one answer, no memory between questions."""
    state = agent.invoke({"messages": [{"role": "user", "content": question}]})
    return message_text(state["messages"][-1])
