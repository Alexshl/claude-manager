"""Session progress files: ~/.cache/claude-progress/<session_id>.json.

A session writes its own file (`cm progress 45 "stage"`); the daemon reads
the files of managed sessions and shows the percentage in the Remote
Control name via `/rename "[45%] <label>"`.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import procs

MAX_STAGE = 200
_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def progress_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "claude-progress"


def path_for(session_id: str) -> Path:
    if not _ID_RE.match(session_id):
        raise ValueError(f"bad session id '{session_id}'")
    return progress_dir() / f"{session_id}.json"


def _oneline(text: str, limit: int = MAX_STAGE) -> str:
    return " ".join((text or "").split())[:limit]


def write(session_id: str, pct: int, stage: str = "", waiting: str = "") -> Path:
    if not 0 <= pct <= 100:
        raise ValueError("pct must be 0..100")
    path = path_for(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"pct": pct, "stage": _oneline(stage), "waiting": _oneline(waiting),
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)
    return path


def clear(session_id: str) -> bool:
    try:
        path_for(session_id).unlink()
        return True
    except FileNotFoundError:
        return False


def read(session_id: str) -> dict | None:
    """The progress record, or None when absent or unreadable. `pct` is an int 0..100."""
    try:
        data = json.loads(path_for(session_id).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pct = data.get("pct")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        return None
    data["pct"] = max(0, min(100, int(round(pct))))
    return data


def title(pct: int, label: str) -> str:
    return f"[{pct}%] {label}"


def id_from_args(args: str) -> str | None:
    """Session id of a `claude` command line: --session-id wins over --resume (forks have both)."""
    words = args.split()
    for flag in ("--session-id", "--resume", "-r"):
        if flag in words:
            i = words.index(flag)
            if i + 1 < len(words) and _ID_RE.match(words[i + 1]):
                return words[i + 1]
        for w in words:
            if w.startswith(flag + "=") and _ID_RE.match(w.split("=", 1)[1]):
                return w.split("=", 1)[1]
    return None


def ancestor_session_id(pid: int, all_procs: list[procs.Proc]) -> str | None:
    """Walk up from `pid` to the first `claude` process and read its session id from its args."""
    by_pid = {p.pid: p for p in all_procs}
    seen = set()
    while pid and pid not in seen:
        seen.add(pid)
        p = by_pid.get(pid)
        if p is None:
            return None
        if procs._is_claude(p.args):
            return id_from_args(p.args)
        pid = p.ppid
    return None


def resolve_session_id(env: dict, start_pid: int, all_procs: list[procs.Proc],
                       managed_ids: set[str]) -> str | None:
    """Which session is calling `cm progress`.

    1. the id on the command line of the ancestor `claude` process when cm
       manages it (stays the cm id even if /clear gave the conversation a new one);
    2. CLAUDE_CODE_SESSION_ID, which Claude Code sets for tool commands;
    3. the ancestor's id even when cm does not manage it.
    """
    anc = ancestor_session_id(start_pid, all_procs)
    if anc and anc in managed_ids:
        return anc
    env_id = env.get("CLAUDE_CODE_SESSION_ID")
    if env_id and _ID_RE.match(env_id):
        return env_id
    return anc


def input_empty(screen: str) -> bool:
    """True when the prompt line (last line starting with ❯ or >) has no text typed into it."""
    for line in reversed(screen.splitlines()):
        s = line.replace("\xa0", " ").strip()
        if s.startswith("❯") or s.startswith(">"):
            return not s[1:].strip()
    return False
