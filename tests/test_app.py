"""The chat page: who it acts as, how it calls the governed functions, and what it shows."""

import re
import sys
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from streamlit.testing.v1 import AppTest

from rosetta.agent.tools import TOOL_NAMES, parse_functions
from rosetta.agent.warehouse import NO_ROWS, LookupFailed, build_tools, warehouse_runner
from semantic_fixtures import ROOT

sys.path.insert(0, str(ROOT / "app"))
import chat  # noqa: E402

FUNCTIONS = parse_functions((ROOT / "src" / "agent" / "tools.sql").read_text(encoding="utf-8"))
SETTINGS = chat.Settings("rosetta", "w1", "some-model", "v2")


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class Recorder:
    """Stands in for the warehouse and remembers what it was asked."""

    def __init__(self, columns=("customer_key", "risk_band"), rows=(("31", "high"),)):
        self.columns, self.rows, self.calls = list(columns), list(rows), []

    def __call__(self, sql, parameters):
        self.calls.append((sql, parameters))
        return self.columns, self.rows


@pytest.fixture
def deployed(monkeypatch):
    """The environment inside Databricks Apps, where the app's own credentials are always present."""
    monkeypatch.setenv("DATABRICKS_APP_NAME", "rosetta-churn-assistant")
    monkeypatch.setenv("DATABRICKS_HOST", "example.cloud.databricks.com")
    monkeypatch.setenv("DATABRICKS_CLIENT_ID", "app-identity")
    monkeypatch.setenv("DATABRICKS_CLIENT_SECRET", "not-a-real-secret")
    # The SDK asks the host for its settings when a client is made. There is no such host.
    monkeypatch.setattr("databricks.sdk.config.Config._resolve_host_metadata", lambda self: None)


def test_the_deployed_app_acts_as_the_viewer(deployed):
    config = chat.user_client({chat.TOKEN_HEADER: "viewer-token"}).config
    assert (config.host, config.auth_type) == ("https://example.cloud.databricks.com", "pat")
    assert config.authenticate() == {"Authorization": "Bearer viewer-token"}


def test_the_deployed_app_never_falls_back_to_its_own_identity(deployed):
    with pytest.raises(chat.NotSignedIn):
        chat.user_client({})


def test_tools_send_values_as_parameters_and_leave_out_what_is_not_given():
    run = Recorder()
    tools = {t.name: t for t in build_tools(FUNCTIONS, "rosetta", run)}
    assert tuple(tools) == TOOL_NAMES
    text = tools["search_call_notes"].invoke({"search_text": "'; DROP TABLE x --"})
    assert text == "customer_key,risk_band\n31,high\n"
    tools["list_at_risk_customers"].invoke({"plan_filter": "MOB-45", "max_rows": 3})
    assert run.calls == [
        (
            "SELECT * FROM rosetta.ai.search_call_notes(search_text => :search_text)",
            [("search_text", "'; DROP TABLE x --", "STRING")],
        ),
        (
            "SELECT * FROM rosetta.ai.list_at_risk_customers(plan_filter => :plan_filter, max_rows => :max_rows)",
            [("plan_filter", "MOB-45", "STRING"), ("max_rows", 3, "INT")],
        ),
    ]


def test_no_rows_is_said_in_words():
    tools = {t.name: t for t in build_tools(FUNCTIONS, "rosetta", Recorder(rows=()))}
    assert tools["get_customer_summary"].invoke({"customer_id": 1}) == NO_ROWS


def test_a_failed_statement_is_an_error_not_an_empty_answer():
    from databricks.sdk.service.sql import StatementState

    status = SimpleNamespace(state=StatementState.FAILED, error=SimpleNamespace(message="no permission"))
    api = SimpleNamespace(execute_statement=lambda **kwargs: SimpleNamespace(status=status))
    with pytest.raises(RuntimeError, match="no permission"):
        warehouse_runner(SimpleNamespace(statement_execution=api), "w1")("SELECT 1", [])


def test_the_page_says_which_lookup_failed():
    def refused(sql, parameters):
        raise RuntimeError("no such index")

    tools = {t.name: t for t in build_tools(FUNCTIONS, "rosetta", refused)}
    with pytest.raises(LookupFailed) as search:
        tools["search_call_notes"].invoke({"search_text": "calls drop"})
    with pytest.raises(LookupFailed) as summary:
        tools["get_customer_summary"].invoke({"customer_id": 1})
    assert "search over call notes" in chat.explain(search.value)
    assert "could not be read" in chat.explain(summary.value)
    assert "no such index" not in chat.explain(search.value) + chat.explain(summary.value)


def scripted_agent(monkeypatch, *messages):
    monkeypatch.setattr(chat, "warehouse_runner", lambda client, warehouse_id: Recorder())
    return chat.make_agent(None, SETTINGS, llm=ScriptedModel(messages=iter(messages)))


LOOKUP = AIMessage(
    content="", tool_calls=[{"name": "get_customer_summary", "args": {"customer_id": 31}, "id": "c1"}]
)


def test_an_answer_shows_the_lookups_behind_it(monkeypatch):
    agent = scripted_agent(monkeypatch, LOOKUP, AIMessage(content="Customer 31 is at high risk."))
    found = chat.answer(agent, [], "Is 31 at risk?")
    assert found.text == "Customer 31 is at high risk."
    assert found.steps == (chat.Step("get_customer_summary", {"customer_id": 31}, "customer_key,risk_band\n31,high\n"),)


def test_only_recent_messages_are_sent_and_never_old_results():
    seen = {}

    def invoke(state):
        seen.update(state)
        return {"messages": [*state["messages"], AIMessage(content="ok")]}

    history = [{"role": "user", "content": str(i), "steps": ("secret",)} for i in range(20)]
    assert chat.answer(SimpleNamespace(invoke=invoke), history, "now") == chat.Answer("ok", ())
    assert [m["content"] for m in seen["messages"]] == ["14", "15", "16", "17", "18", "19", "now"]
    assert all(set(m) == {"role", "content"} for m in seen["messages"])


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setenv("DATABRICKS_WAREHOUSE_ID", "w1")
    monkeypatch.setattr(chat, "user_client", lambda headers: None)
    return AppTest.from_file(str(ROOT / "app" / "app.py"), default_timeout=30)


def test_the_page_answers_and_starts_over(page, monkeypatch):
    agent = scripted_agent(monkeypatch, LOOKUP, AIMessage(content="31 spends $70 of $90."))
    monkeypatch.setattr(chat, "make_agent", lambda client, settings: agent)
    page.run()
    assert not page.exception and len(page.button) == 3
    page.button[0].click().run()
    assert not page.exception
    assert [m.name for m in page.chat_message] == ["user", "assistant"]
    assert page.chat_message[1].markdown[0].value == r"31 spends \$70 of \$90."
    assert "get_customer_summary(customer_id=31)" in page.chat_message[1].markdown[1].value
    page.sidebar.button[0].click().run()
    assert not page.chat_message and len(page.button) == 3


def test_the_page_hides_the_details_of_an_error(page, monkeypatch):
    def broken(client, settings):
        raise RuntimeError("token abc was refused")

    monkeypatch.setattr(chat, "make_agent", broken)
    page.run()
    page.chat_input[0].set_value("Is 31 at risk?").run()
    assert not page.exception
    assert "technical problem" in page.error[0].value and "abc" not in page.error[0].value


def test_the_pinned_list_covers_what_the_page_asks_for():
    names = {
        file: {re.split(r"[<>=]", line)[0].strip() for line in (ROOT / file).read_text(encoding="utf-8").splitlines()
               if line and not line.startswith("#")}
        for file in ("app/requirements.in", "requirements.txt")
    }  # fmt: skip
    assert names["app/requirements.in"] <= names["requirements.txt"]
