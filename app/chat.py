"""What the page needs from the agent, without any Streamlit in it, so it can be tested on its own."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from rosetta.agent.graph import build_agent, message_text, read_prompt
from rosetta.agent.tools import parse_functions
from rosetta.agent.warehouse import LookupFailed, build_tools, warehouse_runner

ROOT = Path(__file__).resolve().parents[1]
TOKEN_HEADER = "x-forwarded-access-token"
MAX_HISTORY = 6  # earlier messages sent with a question, so "and their invoices?" works


class NotSignedIn(RuntimeError):
    """The app is deployed but Databricks sent no user token."""


@dataclass(frozen=True)
class Settings:
    catalog: str
    warehouse_id: str
    endpoint: str
    prompt_version: str

    @classmethod
    def from_environment(cls) -> Settings:
        return cls(
            catalog=os.environ.get("ROSETTA_CATALOG", "rosetta"),
            warehouse_id=os.environ["DATABRICKS_WAREHOUSE_ID"],
            endpoint=os.environ.get("AGENT_ENDPOINT", "databricks-meta-llama-3-3-70b-instruct"),
            prompt_version=os.environ.get("PROMPT_VERSION", "v2"),
        )


@dataclass(frozen=True)
class Step:
    """One function call, shown under the answer."""

    function: str
    arguments: dict
    result: str


@dataclass(frozen=True)
class Answer:
    text: str
    steps: tuple[Step, ...]


def explain(problem: Exception) -> str:
    """What the page says when a question fails: which part failed, without the technical text."""
    if isinstance(problem, LookupFailed) and problem.function == "search_call_notes":
        return (
            "The search over call notes is not available. It may still be building, or your account may not "
            "have access to it. "
            "Questions about one customer or the at-risk list do not need it."
        )
    if isinstance(problem, LookupFailed):
        return "The data could not be read. The warehouse may be starting, or you may not have access to this data."
    return "The assistant could not answer because of a technical problem. The reason is in the app's log."


def user_client(headers):
    """A Databricks client that acts as the person using the page.

    In the deployed app it is built from their token and nothing else. Falling back to the app's own service
    principal would answer with that identity's rights, not the viewer's, so a missing token is an error.
    On a laptop it is the developer's CLI login.
    """
    from databricks.sdk import WorkspaceClient

    token = headers.get(TOKEN_HEADER)
    if token:
        host = os.environ["DATABRICKS_HOST"]
        # auth_type: the app's own credentials are in the environment too, and the SDK refuses to choose.
        return WorkspaceClient(
            host=host if host.startswith("http") else f"https://{host}", token=token, auth_type="pat"
        )
    if os.environ.get("DATABRICKS_APP_NAME"):
        raise NotSignedIn("Databricks did not pass on who you are, so no question can be answered.")
    return WorkspaceClient()


def make_agent(client, settings: Settings, llm=None):
    if llm is None:
        from databricks_langchain import ChatDatabricks

        llm = ChatDatabricks(endpoint=settings.endpoint, temperature=0, workspace_client=client)
    functions = parse_functions((ROOT / "src" / "agent" / "tools.sql").read_text(encoding="utf-8"))
    tools = build_tools(functions, settings.catalog, warehouse_runner(client, settings.warehouse_id))
    return build_agent(llm, tools, read_prompt(ROOT / "semantic", settings.prompt_version))


def answer(agent, history: list[dict], question: str) -> Answer:
    """history: earlier {"role", "content"} messages, oldest first. Tool results are not sent again."""
    earlier = [{"role": m["role"], "content": m["content"]} for m in history[-MAX_HISTORY:]]
    state = agent.invoke({"messages": [*earlier, {"role": "user", "content": question}]})
    new = state["messages"][len(earlier) + 1 :]
    results = {m.tool_call_id: m for m in new if isinstance(m, ToolMessage)}
    steps = tuple(
        Step(call["name"], call["args"], message_text(results[call["id"]]))
        for m in new if isinstance(m, AIMessage)
        for call in m.tool_calls if call["id"] in results
    )  # fmt: skip
    return Answer(message_text(state["messages"][-1]), steps)
