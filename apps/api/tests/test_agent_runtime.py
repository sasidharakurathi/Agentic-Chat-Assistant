"""Unit tests for ``Turn._absorb`` — the bits that don't need a driver."""

from __future__ import annotations

from app.agent.events import AgentEvent, ErrorEvent, TokenEvent, ToolCallEvent, UsageEvent
from app.agent.runtime import Turn
from app.models.conversation import RunStatus
from app.schemas.assistant_config import default_config


def _turn() -> Turn:
    return Turn(default_config(), prompt="hi")


def test_num_turns_is_taken_from_the_usage_event() -> None:
    turn = _turn()
    turn._absorb(UsageEvent(cost_usd=0.01, num_turns=7))
    assert turn.outcome.num_turns == 7


def test_max_turns_terminal_reason_aborts_the_run() -> None:
    turn = _turn()
    turn._absorb(UsageEvent(cost_usd=0.01, num_turns=24, terminal_reason="max_turns"))
    assert turn.outcome.status == RunStatus.aborted
    assert turn.outcome.error == "maximum agent turns reached"


def test_normal_completion_does_not_abort() -> None:
    turn = _turn()
    turn._absorb(UsageEvent(cost_usd=0.01, num_turns=3, terminal_reason="completed"))
    assert turn.outcome.status == RunStatus.ok


def test_error_event_still_marks_error() -> None:
    turn = _turn()
    turn._absorb(ErrorEvent(code="agent_error", message="boom"))
    assert turn.outcome.status == RunStatus.error
    assert turn.outcome.error == "boom"


def _feed(turn: Turn, events: list[AgentEvent]) -> None:
    """What the stream loop does with each event: a break first, if one is due."""
    for ev in events:
        if sep := turn._paragraph_break(ev):
            turn._absorb(sep)
        turn._absorb(ev)


def test_words_around_a_tool_call_are_two_paragraphs() -> None:
    turn = _turn()
    _feed(
        turn,
        [
            TokenEvent(text="I'll look that up."),
            ToolCallEvent(id="t1", name="mcp__caps__kb_search"),
            TokenEvent(text="Found it."),
        ],
    )
    assert turn.outcome.text == "I'll look that up.\n\nFound it."


def test_no_break_is_added_where_there_is_one_or_no_tool_ran() -> None:
    turn = _turn()
    _feed(
        turn,
        [
            TokenEvent(text="Looking."),
            ToolCallEvent(id="t1", name="mcp__caps__kb_search"),
            TokenEvent(text=" Found it."),
            TokenEvent(text=" More."),
        ],
    )
    assert turn.outcome.text == "Looking. Found it. More."
    # A subagent's tool call is the subagent's business, not the answer's.
    turn = _turn()
    _feed(
        turn,
        [
            TokenEvent(text="Asking."),
            ToolCallEvent(id="t2", name="mcp__caps__sql_query", parent_id="a1"),
            TokenEvent(text="Done."),
        ],
    )
    assert turn.outcome.text == "Asking.Done."
