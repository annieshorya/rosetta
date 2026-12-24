"""Rosetta churn assistant: a chat page over the governed agent (Phase 6).

    streamlit run app/app.py        # on a laptop, with DATABRICKS_WAREHOUSE_ID set and a CLI login
"""

import sys
from pathlib import Path

import streamlit as st

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parent)]

import chat  # noqa: E402

EXAMPLES = (
    "Which five high-risk customers spend the most?",
    "Who complained that their calls keep dropping?",
    "Why is customer 4980 at risk of leaving?",
)

st.set_page_config(page_title="Rosetta churn assistant", page_icon=":material/support_agent:")
st.title("Churn assistant")
st.caption(
    "Ask about AcmeTel customers who may leave. Answers use governed functions only, and you see what your own "
    "Databricks access allows. All data is synthetic."
)

messages = st.session_state.setdefault("messages", [])
if messages and st.sidebar.button("New conversation", icon=":material/add:"):
    messages.clear()
    st.rerun()


def show(message: dict) -> None:
    with st.chat_message(message["role"]):
        st.markdown(message["content"].replace("$", r"\$"))  # two dollar signs would start a formula
        steps = message.get("steps", ())
        if steps:
            with st.expander(f"Where this came from ({len(steps)} lookup{'s' if len(steps) > 1 else ''})"):
                for step in steps:
                    given = ", ".join(f"{k}={v!r}" for k, v in step.arguments.items() if v is not None)
                    st.markdown(f"`{step.function}({given})`")
                    st.code(step.result, language=None)


for message in messages:
    show(message)

question = st.chat_input("Ask about a customer, a plan or a complaint")
if not messages and not question:
    for example in EXAMPLES:
        if st.button(example):
            question = example

if question:
    show({"role": "user", "content": question})
    try:
        with st.spinner("Looking it up"):
            agent = chat.make_agent(chat.user_client(st.context.headers), chat.Settings.from_environment())
            found = chat.answer(agent, messages, question)
    except chat.NotSignedIn as problem:
        st.error(f"{problem} Reload the page to sign in again.")
    except Exception as problem:
        print(f"Question failed: {type(problem).__name__}: {problem}")  # app log; never the question or a token
        st.error("That question could not be answered. The model or the warehouse may be busy: try again in a minute.")
    else:
        messages += [
            {"role": "user", "content": question},
            {"role": "assistant", "content": found.text, "steps": found.steps},
        ]
        st.rerun()
