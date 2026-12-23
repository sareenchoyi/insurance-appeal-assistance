"""Health Appeal Lens: chat UI.   Run:  streamlit run app.py"""
import uuid

import streamlit as st

from src.audit import log_turn
from src.orchestrator import ask, build_graph

st.set_page_config(page_title="Health Appeal Lens", page_icon="🩺", layout="centered")

EXAMPLES = [
    "How did past appeals for durable medical equipment against Fidelis Care come out?",
    "Which plans have the most equipment appeals in the data, and how many were overturned?",
    "What documents does our clinic checklist say to attach to an appeal?",
    "Who has to approve a second review of a denial, and when is it required?",
]


@st.cache_resource
def get_agent():
    return build_graph()  # one graph for the server; conversations are separated by thread_id


if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.history = []  # [{"role", "content", "calls"}]

with st.sidebar:
    st.header("About")
    st.markdown(
        "Answers questions about **past New York external insurance appeal decisions** "
        "(2019-2026) and this clinic's policy documents.\n\n"
        "- The data covers only appeals that reached **external review in New York**.\n"
        "- It shows outcomes, not the reasons behind them.\n"
        "- It **cannot predict** whether any one appeal will succeed.\n"
        "- The policy documents are fictional examples.\n\n"
        "**Do not type patient names or other personal details.** Questions are saved to an audit log."
    )
    if st.button("New conversation"):
        st.session_state.session_id = str(uuid.uuid4())
        st.session_state.history = []
        st.rerun()

st.title("Health Appeal Lens")
st.caption("Past New York external appeal outcomes + clinic policy search. Not legal or medical advice.")


def render_body(content: str, calls: list[dict] | None = None) -> None:
    st.markdown(content)
    if calls:
        with st.expander(f"How this answer was found ({len(calls)} tool call{'s' if len(calls) != 1 else ''})"):
            for c in calls:
                if c["tool"] == "query_appeals_db":
                    st.caption("Database query")
                    st.code(c["args"].get("sql_query", ""), language="sql")
                elif c["tool"] == "search_sops":
                    st.caption(f"Policy search: {c['args'].get('query', '')}")
                else:
                    st.caption(f"Name lookup ({c['args'].get('kind', '')}): {c['args'].get('search_text', '')}")


def render(role: str, content: str, calls: list[dict] | None = None) -> None:
    with st.chat_message(role):
        render_body(content, calls)


for turn in st.session_state.history:
    render(turn["role"], turn["content"], turn.get("calls"))

if not st.session_state.history:
    st.write("Try one of these:")
    for example in EXAMPLES:
        if st.button(example, key=example):
            st.session_state.pending = example
            st.rerun()

question = st.chat_input("Ask about past appeal outcomes or clinic policy") or st.session_state.pop("pending", None)

if question:
    st.session_state.history.append({"role": "user", "content": question})
    render("user", question)
    answer, calls, error = "", [], None
    with st.chat_message("assistant"):
        with st.spinner("Looking through the data and policies..."):
            try:
                out = ask(get_agent(), question, st.session_state.session_id)
                answer, calls = out["answer"], out["tool_calls"]
            except Exception as exc:  # show a plain message; the details go to the audit log
                error = f"{type(exc).__name__}: {' '.join(str(exc).split())[:300]}"
                answer = "Sorry, something went wrong while answering. Please try again."
        render_body(answer, calls)
    st.session_state.history.append({"role": "assistant", "content": answer, "calls": calls})
    problem = log_turn(st.session_state.session_id, question, answer, calls, error)
    if problem:
        st.warning(f"Note: {problem}")
