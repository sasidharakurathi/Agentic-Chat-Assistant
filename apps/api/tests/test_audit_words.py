"""Every action the API records has words on the audit log page
(apps/web/lib/audit-words.ts). New ones showed as their codes, like
"conversation.handoff", until they were added there."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
WORDS = Path(__file__).resolve().parents[2] / "web" / "lib" / "audit-words.ts"


def test_every_recorded_action_has_words() -> None:
    if not WORDS.exists():
        pytest.skip("the web app isn't beside the API here")
    recorded: set[str] = set()
    for path in APP.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        recorded |= set(re.findall(r'action="([a-z_]+(?:\.[a-z_]+)+)"', text))
    worded = set(re.findall(r'^\s*"([a-z_.]+)":', WORDS.read_text(encoding="utf-8"), re.M))
    assert recorded, "the search found the API's actions"
    assert sorted(recorded - worded) == []
