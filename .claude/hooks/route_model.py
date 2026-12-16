"""Pick the cheapest model that can do a subtask well.

PreToolUse on Agent. When the caller names a model, nothing changes.
When ``subagent_type`` names an agent definition whose frontmatter has a
``model``, nothing changes either: a model in the call wins over the model
of the definition. The hook finds a definition by the ``name`` field of
its frontmatter, in each ``*.md`` file under ``.claude/agents/`` of the
project and its subfolders, then under ``~/.claude/agents/``. A project
definition wins over a user definition of the same name. Plugin agents,
managed agents, agents of the ``--agents`` flag, and ``.claude/agents/``
folders above the project are out of scope, so their calls are routed.

Otherwise one rule fires, in this order:

1. An Explore agent reads and never writes: haiku.
2. A Plan agent designs: opus.
3. A prompt that names a protected path or symbol: opus. These are the
   places where a wrong change costs more than the tokens saved.
4. A prompt that uses a design word: opus.
5. A prompt longer than LONG_PROMPT_CHARS: opus. A subtask that needs
   that much context is not a bounded change.
6. Anything else is a bounded change with a test to hit: sonnet.

The bias is toward opus. A false positive costs tokens. A false negative
costs a bad change in a place that matters.

Every decision is appended to ``model-routing.jsonl`` in the session's
scratchpad, so the rules can be tuned from what actually happened.
"""

import json
import os
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from _common import read_input, replace_input

HOOK = "route_model"

HAIKU = "haiku"
SONNET = "sonnet"
OPUS = "opus"

LONG_PROMPT_CHARS = 4000

# Files and symbols where a change needs judgment rather than speed.
PROTECTED = (
    "bootstrap.py",
    "application/ports",
    "ranking.py",
    "vector_store/sqlite.py",
    "SCHEMA_VERSION",
    "VECTORS_VERSION",
    "SEMANTIC_WEIGHT",
    "is_code_like",
    "prefixes",
)

_DESIGN_WORD = re.compile(
    r"\b(design|spec|refactor|architecture|migrate|schema|why)\b",
    re.IGNORECASE,
)

READ_ONLY_AGENTS = frozenset({"Explore"})
DESIGN_AGENTS = frozenset({"Plan"})


FRONTMATTER = "---"
NULLS = frozenset({"", "~", "null", "Null", "NULL"})


def agent_dirs(project: str, home: Path) -> list[Path]:
    """Return the directories of agent definitions, the one that wins first."""
    user = home / ".claude" / "agents"
    if not project:
        return [user]
    return [Path(project) / ".claude" / "agents", user]


def _scalar(value: str) -> str | None:
    """Return a plain YAML scalar without its quotes, or None for a null."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1].strip() or None
    value = value.split(" #", 1)[0].strip()
    return None if value in NULLS else value


def frontmatter(path: Path) -> dict[str, str | None] | None:
    """Return the top-level keys of the frontmatter in *path*, or None.

    A file that cannot be read, or that has no closed frontmatter, gives
    None. An indented line belongs to the value above it, not to the top.
    """
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return None
    if not lines or lines[0].strip() != FRONTMATTER:
        return None
    keys: dict[str, str | None] = {}
    for line in lines[1:]:
        if line.strip() == FRONTMATTER:
            return keys
        if not line or line[0] in " \t#":
            continue
        key, colon, value = line.partition(":")
        if colon:
            keys[key.strip()] = _scalar(value)
    return None


def agent_model(agent: str, dirs: Sequence[Path]) -> str | None:
    """Return the model that the definition named *agent* declares, or None.

    The first definition found decides: the first directory, then the
    order of the paths. A file with no ``name`` is not a definition. An
    error of the file system declares no model, so the call is routed.
    """
    if not agent:
        return None
    try:
        for directory in dirs:
            for path in sorted(directory.rglob("*.md")):
                keys = frontmatter(path)
                if keys is not None and keys.get("name") == agent:
                    return keys.get("model")
    except (OSError, ValueError):
        return None
    return None


def route(tool_input: dict, dirs: Sequence[Path] = ()) -> tuple[str, str] | None:
    """Return ``(model, rule)`` for *tool_input*, or None to leave it alone.

    *dirs* are the directories of agent definitions, the one that wins first.
    """
    if tool_input.get("model"):
        return None

    agent = str(tool_input.get("subagent_type") or "")
    if agent_model(agent, dirs) is not None:
        return None
    text = f"{tool_input.get('description', '')}\n{tool_input.get('prompt', '')}"

    if agent in READ_ONLY_AGENTS:
        return HAIKU, "read-only agent"
    if agent in DESIGN_AGENTS:
        return OPUS, "design agent"
    hit = next((name for name in PROTECTED if name in text), None)
    if hit is not None:
        return OPUS, f"protected: {hit}"
    word = _DESIGN_WORD.search(text)
    if word is not None:
        return OPUS, f"design word: {word.group(1).lower()}"
    if len(text) > LONG_PROMPT_CHARS:
        return OPUS, "long prompt"
    return SONNET, "bounded change"


def log_decision(scratchpad: str, tool_input: dict, model: str, rule: str) -> None:
    """Append one line of evidence. A failure to log stops nothing."""
    if not scratchpad:
        return
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model": model,
        "rule": rule,
        "subagent_type": tool_input.get("subagent_type"),
        "description": tool_input.get("description"),
        "prompt_chars": len(str(tool_input.get("prompt", ""))),
    }
    try:
        path = Path(scratchpad) / "model-routing.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as out:
            out.write(json.dumps(entry) + "\n")
    except OSError:
        return


def main() -> int:
    data = read_input()
    if data is None or data.get("tool_name") != "Agent":
        return 0
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0

    project = os.environ.get("CLAUDE_PROJECT_DIR") or str(data.get("cwd") or "")
    chosen = route(tool_input, agent_dirs(project, Path.home()))
    if chosen is None:
        return 0
    model, rule = chosen
    log_decision(str(data.get("scratchpad_dir") or ""), tool_input, model, rule)
    return replace_input({**tool_input, "model": model})


if __name__ == "__main__":
    sys.exit(main())
