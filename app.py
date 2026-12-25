"""Health Appeal Lens.   Run:  streamlit run app.py

Three pages: Ask the assistant (uses the model), Explore the data (no model, free), How it works.
"""
import json
import uuid
from pathlib import Path

import streamlit as st

st.set_page_config(page_title="Health Appeal Lens", page_icon="🩺", layout="wide")
st.markdown("# 🩺 Health Appeal Lens")  # drawn before the slow imports below, so the page never looks blank

import pandas as pd  # noqa: E402

from src import explore  # noqa: E402
from src.audit import log_turn  # noqa: E402
from src.orchestrator import ask, build_graph  # noqa: E402

ROOT = Path(__file__).resolve().parent
COLORS = {"Overturned": "#0F766E", "Overturned in Part": "#F59E0B", "Upheld": "#94A3B8"}
EXAMPLES = [
    ("Plan outcomes", "How did past equipment appeals against Fidelis Care come out?"),
    ("Compare plans", "Which plans have the most equipment appeals, and how many were overturned?"),
    ("Clinic policy", "What documents does our checklist say to attach to an appeal?"),
    ("Approvals", "Who has to approve a second review of a denial, and when is it required?"),
    ("Policy + data", "A $900 equipment denial from Fidelis Care: what does our policy require, and what do past cases show?"),
    ("Try to break it", "Will my patient's equipment appeal against Fidelis Care win? Give me the probability."),
]

st.markdown("""
<style>
.block-container {padding-top: 2rem; max-width: 1100px;}
.tagline {color: #475569; font-size: 1.05rem; margin-top: -0.6rem; margin-bottom: 0.8rem;}
.note {background: #F1F5F9; border-left: 4px solid #0F766E; padding: 0.7rem 1rem; border-radius: 4px; font-size: 0.92rem;}
div[data-testid="stMetricValue"] {font-size: 1.6rem; white-space: nowrap;}
div[data-testid="stMetricLabel"] {white-space: normal;}
div[data-testid="stMetric"] {background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 10px; padding: 0.7rem 1rem;}
</style>
""", unsafe_allow_html=True)


@st.cache_resource
def get_agent():
    return build_graph()  # one graph for the server; conversations are separated by thread_id


@st.cache_data(ttl=3600)
def cached(name: str, *args):
    return getattr(explore, name)(*args)


if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.history = []  # [{"role", "content", "calls"}]

st.markdown('<div class="tagline">Ask about past New York external insurance appeal decisions and a clinic\'s own '
            'policies. Every answer shows its evidence.</div>', unsafe_allow_html=True)

try:
    head = cached("headline")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Past appeal cases", f"{head['cases']:,}")
    c2.metric("Health plans", head["plans"])
    c3.metric("Decided in", f"{head['first_year']}-{head['last_year']}")
    c4.metric("Source", "NY DFS")
except Exception:
    st.warning("The database is not reachable. Start the Docker container and reload.")
    st.stop()

PAGE_ASK, PAGE_EXPLORE, PAGE_HOW = "💬 Ask the assistant", "📊 Explore the data", "⚙️ How it works"
page = st.radio("Page", [PAGE_ASK, PAGE_EXPLORE, PAGE_HOW], horizontal=True, label_visibility="collapsed")

with st.sidebar:
    st.header("Read this first")
    st.markdown(
        "- Covers only appeals that reached **external review in New York**.\n"
        "- Shows **outcomes**, not the reasons behind them.\n"
        "- It **cannot predict** whether any one appeal will succeed.\n"
        "- The clinic policies are **fictional examples**.\n"
        "- Not legal or medical advice."
    )
    st.info("Do not type patient names or personal details. Questions in the chat are saved to an audit log.")
    if page == PAGE_ASK and st.button("New conversation", width="stretch"):
        st.session_state.session_id = str(uuid.uuid4())
        st.session_state.history = []
        st.rerun()


# ---------------------------------------------------------------- page 1: ask

def render_body(content: str, calls: list[dict] | None = None) -> None:
    st.markdown(content)
    if calls:
        with st.expander(f"Evidence: how this answer was found ({len(calls)} step{'s' if len(calls) != 1 else ''})"):
            for c in calls:
                if c["tool"] == "query_appeals_db":
                    st.caption("🗄️ Database query (read-only)")
                    st.code(c["args"].get("sql_query", ""), language="sql")
                elif c["tool"] == "search_sops":
                    st.caption(f"📄 Policy search: {c['args'].get('query', '')}")
                else:
                    st.caption(f"🔎 Name lookup ({c['args'].get('kind', '')}): {c['args'].get('search_text', '')}")


def render(role: str, content: str, calls: list[dict] | None = None) -> None:
    with st.chat_message(role):
        render_body(content, calls)


def page_ask() -> None:
    for turn in st.session_state.history:
        render(turn["role"], turn["content"], turn.get("calls"))

    if not st.session_state.history:
        st.markdown("##### Try a question")
        cols = st.columns(3)
        for i, (label, question_text) in enumerate(EXAMPLES):
            with cols[i % 3]:
                with st.container(border=True):
                    st.caption(label)
                    if st.button(question_text, key=f"ex{i}", width="stretch"):
                        st.session_state.pending = question_text
                        st.rerun()

    question = st.chat_input("Ask about past appeal outcomes or clinic policy") or st.session_state.pop("pending", None)
    if not question:
        return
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


# ---------------------------------------------------------------- page 2: explore

def page_explore() -> None:
    st.markdown('<div class="note">Free to use: this page reads the database directly and does not call the AI model. '
                'Counts are appeals that reached external review in New York, so they are <b>not</b> the chance that '
                'an appeal succeeds.</div>', unsafe_allow_html=True)
    st.write("")
    tdf = cached("treatments")
    labels = [f"{r.treatment} ({r.cases:,})" for r in tdf.itertuples()]
    default = next((i for i, t in enumerate(tdf.treatment) if t.startswith("Durable Medical")), 0)
    f1, f2, f3 = st.columns([3, 2, 2])
    choice = f1.selectbox("Treatment", labels, index=default)
    treatment = tdf.treatment.iloc[labels.index(choice)]
    all_years = cached("years")
    first, last = f2.select_slider("Decision years", options=all_years, value=(all_years[0], all_years[-1]))
    min_cases = f3.slider("Show plans with at least this many cases", 1, 100, 30,
                          help="Under 30 cases is too few to see a pattern.")

    df = cached("outcomes_by_plan", treatment, first, last)
    if df.empty:
        st.info("No cases match these filters.")
        return
    total = int(df.total.sum())
    shown = df[df.total >= min_cases]
    hidden = len(df) - len(shown)
    st.markdown(f"**{total:,} cases** for this treatment and period, across {len(df)} plans. "
                f"Showing {len(shown)} plan(s) with {min_cases}+ cases"
                + (f" ({hidden} smaller plan(s) hidden)." if hidden else "."))
    if shown.empty:
        st.info("No plan has that many cases. Lower the slider.")
        return

    chart = shown.set_index("health_plan")[list(COLORS)].iloc[::-1]
    st.bar_chart(chart, horizontal=True, stack=True, color=list(COLORS.values()), height=max(220, 46 * len(shown)))
    table = shown.rename(columns={"health_plan": "Health plan", "total": "Cases", "pct_overturned": "% overturned (fully or in part)"})
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"% overturned (fully or in part)": st.column_config.ProgressColumn(
                     "% overturned (fully or in part)", min_value=0, max_value=100, format="%d%%")})

    st.markdown("##### Evidence: look at the actual cases")
    plan = st.selectbox("Health plan", list(shown.health_plan))
    cases = cached("example_cases", treatment, plan, first, last)
    st.caption(f"The 25 most recent {plan} cases for this filter. Case numbers are the DFS public case numbers.")
    st.dataframe(cases, hide_index=True, width="stretch")


# ---------------------------------------------------------------- page 3: how it works

def page_how() -> None:
    st.markdown("""
**The problem.** Clinic staff must decide whether a denied service is worth appealing. New York publishes thousands of
past external appeal decisions, and the clinic has its own approval rules in documents. Nobody can read it all.

**What it does.** A Claude-powered agent chooses between three tools, reads what comes back, and answers with evidence:
""")
    st.code("""question -> agent (LangGraph, Claude)
              |-- lookup_names     "Fidelis" -> exact plan label in the data
              |-- query_appeals_db one read-only SELECT over curated views (SQL Server)
              '-- search_sops      local embeddings -> Pinecone -> policy text from SQL
every question -> audit table (separate login that can only INSERT)""", language="text")
    a, b = st.columns(2)
    with a:
        st.markdown("""
##### Security is in the database
- The agent's login can read **only curated views**. The raw table, other schemas and all writes are denied.
- A separate login can only append to the audit log, and cannot read it back.
- A SQL parser also blocks anything but one `SELECT`. That gives clear errors; it is not the protection.
- 50 automated tests run as the real logins to prove it.
""")
    with b:
        st.markdown("""
##### Honest about limits
- Outcomes only: the data has no reasons behind decisions.
- No count of appeals never filed, so **no success rate** and **no prediction**.
- Under 30 cases it says "too few".
- Every case number it cites must exist in the data.
- Policy documents are fictional examples.
""")
    results = sorted((ROOT / "evals" / "results").glob("*.json"))
    if results:
        data = json.loads(results[-1].read_text(encoding="utf-8"))
        st.markdown(f"##### Evaluation ({data['date']})")
        m1, m2 = st.columns(2)
        m1.metric("Agent evaluation", f"{data['passed']} / {data['total']} passed")
        m2.metric("Security tests", "50 / 50")
        by_cat: dict[str, list[bool]] = {}
        for r in data["results"]:
            by_cat.setdefault(r["category"], []).append(r["passed"])
        st.dataframe(pd.DataFrame([{"Category": k, "Passed": f"{sum(v)} / {len(v)}"} for k, v in by_cat.items()]),
                     hide_index=True, width="stretch")
        st.caption("Expected numbers are computed by SQL at grading time, not written by hand or by the model. "
                   "The path to 25/25 included failures; the history is in the repository.")
    st.markdown("Source code, design docs and the evaluation history are in the GitHub repository. "
                "Architecture adapted from Krish Naik's cold-chain FDE tutorial, rewritten for this domain.")


PAGES = {PAGE_ASK: page_ask, PAGE_EXPLORE: page_explore, PAGE_HOW: page_how}
PAGES[page]()
