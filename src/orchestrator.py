"""The agent graph, written out explicitly (not the prebuilt helper) so every step is visible.

    START -> reasoner --(tool call requested?)--> tools -> reasoner ... -> END

- reasoner: the language model with the three tools bound. It decides to call a tool or to answer.
- tools:    LangGraph's ToolNode runs whichever tool the model asked for and returns the result.
- Memory:   a checkpointer keeps each conversation separate by thread_id.

The system prompt is in src/prompts/system.md. Safety limits live in the database, not here.

Chat in the terminal:   python -m src.orchestrator
"""
import os
import uuid
from typing import Annotated, TypedDict

from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import BaseMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

from src.agent_tools import ROOT, TOOLS

load_dotenv(ROOT / ".env")

DEFAULT_MODEL = "claude-sonnet-5-5"
MAX_STEPS = 12  # model/tool rounds per question; stops runaway loops
SYSTEM_PROMPT = (ROOT / "src" / "prompts" / "system.md").read_text(encoding="utf-8")


class AgentState(TypedDict):
    # add_messages appends each new message instead of overwriting the history
    messages: Annotated[list[BaseMessage], add_messages]


def make_llm(api_key: str | None = None) -> ChatAnthropic:
    key = api_key or os.getenv("LLM_API_KEY", "")
    if not key or key == "change-me":
        raise RuntimeError("Set LLM_API_KEY in .env to your Anthropic API key.")
    name = os.getenv("LLM_MODEL", "")
    return ChatAnthropic(model=name if name and name != "change-me" else DEFAULT_MODEL,
                         api_key=key, max_tokens=4096)


def build_graph(llm=None, checkpointer=None):
    llm_with_tools = (llm or make_llm()).bind_tools(TOOLS)

    def reasoner(state: AgentState) -> dict:
        # The system prompt is added on every call but not stored, so history stays clean.
        return {"messages": [llm_with_tools.invoke([SystemMessage(SYSTEM_PROMPT)] + state["messages"])]}

    graph = StateGraph(AgentState)
    graph.add_node("reasoner", reasoner)
    graph.add_node("tools", ToolNode(TOOLS))
    graph.add_edge(START, "reasoner")
    graph.add_conditional_edges("reasoner", tools_condition)  # -> "tools" if tool calls, else END
    graph.add_edge("tools", "reasoner")
    return graph.compile(checkpointer=checkpointer if checkpointer is not None else MemorySaver())


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")


def ask(agent, question: str, thread_id: str, on_step=None) -> dict:
    """Run one question. Returns the answer and the tool calls made (for the audit log and the UI)."""
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": MAX_STEPS * 2 + 1}
    calls, answer = [], ""
    for update in agent.stream({"messages": [("user", question)]}, config, stream_mode="updates"):
        for node, payload in update.items():
            for m in payload["messages"]:
                for c in getattr(m, "tool_calls", None) or []:
                    calls.append({"tool": c["name"], "args": c["args"]})
                if node == "reasoner" and not getattr(m, "tool_calls", None):
                    answer = _text(m.content)
            if on_step:
                on_step(node, payload["messages"])
    return {"answer": answer, "tool_calls": calls}


def main() -> None:
    agent = build_graph()
    thread_id = str(uuid.uuid4())
    print("SecondReview. Data: NY external appeals only. Type a question, or 'exit'.\n")

    def show(node, messages):
        if node == "tools":
            for m in messages:
                print(f"  [tools] {m.name} returned {len(str(m.content))} characters")
        else:
            for m in messages:
                for c in getattr(m, "tool_calls", None) or []:
                    print(f"  [reasoner] calls {c['name']}: {str(c['args'])[:200]}")

    while True:
        try:
            question = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in {"exit", "quit"}:
            break
        if question:
            print(f"\n{ask(agent, question, thread_id, show)['answer']}\n")


if __name__ == "__main__":
    main()
