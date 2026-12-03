"""Keep-alive daemon and session launching."""
from __future__ import annotations

import logging
import os
import re
import shlex
import signal
import time
from logging.handlers import RotatingFileHandler

from . import claude_store, config, progress, state, tmux

INITIAL_DELAY = 10
PROGRESS_INTERVAL = 60   # how often progress files are checked
MAX_DELAY = 600
HEALTHY_RESET = 600

log = logging.getLogger("cm")


def label(sess: dict) -> str:
    """Remote Control name cm gives the session (without a progress prefix)."""
    return config.display_name(config.CONTROL_NAME if sess["id"] == config.control_id() else sess["name"])


def build_command(sess: dict) -> str:
    sid = sess["id"]
    if sess.get("fork_from") and not claude_store.session_exists(sid):
        # First launch of a fork: new id for the forked conversation.
        args = ["claude", "--resume", sess["fork_from"], "--fork-session", "--session-id", sid]
    elif claude_store.session_exists(sid):
        args = ["claude", "--resume", sid]
    else:
        args = ["claude", "--session-id", sid]
    args += ["--remote-control", label(sess),
             "--permission-mode", sess.get("permission_mode") or config.default_permission_mode()]
    return shlex.join(args)


def launch(sess: dict) -> None:
    """(Re)start the tmux window for a managed session."""
    try:
        claude_store.trust_folder(sess["cwd"])
    except (OSError, ValueError) as e:
        log.warning("could not mark %s trusted: %s", sess["cwd"], e)
    name = state.short_id(sess["id"])
    tmux.start_window(name, sess["cwd"], build_command(sess))
    _answer_startup_prompts(name)
    if not sess.get("started"):
        state.update(sess["id"], started=time.time())


READY_MARK = "remote-control is active"
DIALOG_MARK = "Enter to confirm"
# Startup dialogs that block an unattended session, keyed by text unique to
# each; the answer is always the second option (Down, Enter).
#  - folder trust: still shown when .claude/settings.json pre-approves
#    permissions (hasTrustDialogAccepted doesn't skip it); the user asked cm
#    to run this folder, so we accept.
#  - Claude in Chrome: asked once the extension is detected; Remote Control
#    is already "active" behind it, but the session is unusable until answered.
#  - fullscreen renderer offer: decline.
STARTUP_PROMPTS = {
    "Yes, I trust this folder": "folder trust",
    "Yes, use my browser": "Claude in Chrome",
    "Try the new fullscreen renderer": "fullscreen renderer",
}


def _answer_startup_prompts(name: str, timeout: float = 45) -> None:
    """Answer every known startup dialog until the session is ready."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1)
        try:
            # Only the bottom of the pane: answered dialogs may linger above.
            screen = "\n".join(tmux.capture(name, 60).splitlines()[-25:])
        except tmux.TmuxError:
            return
        prompt = next((what for text, what in STARTUP_PROMPTS.items() if text in screen), None)
        if prompt:
            log.info("answering %s prompt in %s", prompt, name)
            tmux.send_keys(name, "Down")
            time.sleep(0.3)
            tmux.send_keys(name, "Enter")
            time.sleep(1)
            continue
        if DIALOG_MARK in screen:
            continue  # an unknown dialog may still be drawing; give it time
        if READY_MARK in screen:
            return
    log.warning("session %s not ready after %ss; check `cm logs`", name, timeout)


def ensure_control() -> dict:
    """Register the control session in state (id fixed in config)."""
    cid = config.control_id()
    with state.lock():
        sessions = state.load()
        for s in sessions:
            if s["id"] == cid:
                return s
        entry = state.new_entry(cid, str(config.CONTROL_DIR), config.CONTROL_NAME)
        sessions = [s for s in sessions if s.get("name") != config.CONTROL_NAME]
        sessions.append(entry)
        state.save(sessions)
        return entry


def _setup_logging() -> None:
    path = config.log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    if os.isatty(2):
        log.addHandler(logging.StreamHandler())


PROGRESS_PREFIX = re.compile(r"^\[\d{1,3}%\] ")
_UNKNOWN = "?"  # name shown in the window is not known (daemon start, relaunch)


def _safe_to_type(win: str) -> bool:
    """No dialog, no question widget, nothing typed in the prompt."""
    from . import screen  # screen imports daemon
    text = tmux.capture(win, screen.SCREEN_LINES)
    return (screen.classify(text) == "other" and not screen.widget_open(text)
            and progress.input_empty(screen.tail(text)))


def rename(win: str, name: str, panes: list[int]) -> bool:
    """Type `/rename <name>` + Enter (works while the session is busy).

    The screen and the pane are checked again under the window lock, right
    before typing, so a dialog that appeared meanwhile or a relaunched window
    never gets our keys. False when it was not safe.
    """
    with tmux.window_lock(win):
        if tmux.window_pane_pids(win) != panes or not _safe_to_type(win):
            return False
        tmux.send_keys(win, "-l", "/rename " + name)
        time.sleep(0.3)
        tmux.send_keys(win, "Enter")
    return True


def progress_pass(sessions: list[dict], track: dict[str, dict]) -> None:
    """Show each managed session's progress as "[NN%] <label>" in its Remote Control name.

    Renames only when the percentage changed since the last rename in the same
    tmux pane, and only when the screen shows no dialog or question widget and
    nothing is typed in the prompt (else it retries next pass). Without a
    progress file the name is left alone, except that a "[NN%] " prefix left
    from before (file removed, daemon restarted, session relaunched) is
    removed once.
    """
    control = config.control_id()
    for s in sessions:
        sid = s["id"]
        if sid == control:
            continue  # never type into the manager session
        win = state.short_id(sid)
        t = track.get(sid)
        if t is None:
            continue
        try:
            if not tmux.is_alive(win):
                continue
            panes = tmux.window_pane_pids(win)
            if t.get("progress_pane") != panes:
                t["progress_pane"] = panes
                t["shown"] = _UNKNOWN
            rec = progress.read(sid)
            want = rec["pct"] if rec else None
            if want == t.get("shown", _UNKNOWN):
                continue
            if want is None and t.get("shown", _UNKNOWN) == _UNKNOWN:
                title = claude_store.last_custom_title(sid) or ""
                if not PROGRESS_PREFIX.match(title):
                    t["shown"] = None
                    continue
            base = label(s)
            if not rename(win, progress.title(want, base) if want is not None else base, panes):
                continue
            log.info("progress of %s (%s): %s", win, s.get("name"), f"{want}%" if want is not None else "cleared")
            t["shown"] = want
        except Exception as e:
            log.error("progress update of %s failed: %s", win, e)


def tick(track: dict[str, dict]) -> None:
    """One pass. `track` holds per-session backoff data across passes."""
    try:
        ensure_control()
        sessions = state.load()
    except (OSError, state.StateError) as e:
        log.error("state error: %s", e)
        return
    now = time.time()
    ids = {s["id"] for s in sessions}
    for gone in [k for k in track if k and k not in ids]:
        del track[gone]
    for s in sessions:
        sid = s["id"]
        t = track.setdefault(sid, {"delay": INITIAL_DELAY, "next": 0.0, "started": None})
        name = state.short_id(sid)
        try:
            if tmux.is_alive(name):
                if t["started"] and now - t["started"] >= HEALTHY_RESET:
                    t["delay"] = INITIAL_DELAY
                continue
            if now < t["next"]:
                continue
            log.info("session %s (%s) is not alive, restarting", name, s.get("name"))
            first = not s.get("started")  # very first launch is not a "restart"
            launch(s)
            t["started"] = now
            t["next"] = now + t["delay"]
            t["delay"] = min(t["delay"] * 2, MAX_DELAY)
            if not first:
                state.update(sid, restarts=s.get("restarts", 0) + 1, last_restart=now)
        except Exception as e:  # keep daemon alive whatever happens
            log.error("restart of %s failed: %s", name, e)
            t["next"] = now + t["delay"]
            t["delay"] = min(t["delay"] * 2, MAX_DELAY)
    meta = track.setdefault("", {})
    if now - meta.get("progress_at", 0) >= PROGRESS_INTERVAL:
        meta["progress_at"] = now
        try:
            progress_pass(sessions, track)
        except Exception as e:  # keep daemon alive whatever happens
            log.error("progress pass failed: %s", e)


def run(once: bool = False, interval: int = 30) -> None:
    _setup_logging()
    stop = {"flag": False}

    def _term(signum, frame):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    log.info("daemon started (interval %ss)", interval)
    track: dict[str, dict] = {}
    while not stop["flag"]:
        tick(track)
        if once:
            break
        deadline = time.time() + interval
        while not stop["flag"] and time.time() < deadline:
            time.sleep(min(1, max(0, deadline - time.time())))
    log.info("daemon stopped")
