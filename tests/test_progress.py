import io
import contextlib
import json
import os
import tempfile
import unittest
from unittest import mock

from cm import claude_store, cli, config, daemon, procs, progress, state, tmux

SID = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-8888-7777-6666-555555555555"
WIN = SID[:8]
IDLE = "some output\n" + "─" * 40 + "\n❯\xa0\n" + "─" * 40 + "\n  ⏵⏵ auto mode on"
TYPED = IDLE.replace("❯\xa0", "❯ half a message")
PERM = "Do you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel"
AUQ = ("Pick one\n❯ 1. A\n  2. B\n  3. Type something.\n  4. Chat about this\n"
       "Enter to select · ↑/↓ to navigate · Esc to cancel")


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name, "XDG_STATE_HOME": self.tmp.name,
                                         "XDG_CACHE_HOME": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)


class FileTest(Env):
    def test_write_read_clear(self):
        path = progress.write(SID, 45, "  stage\ntwo ", "owner")
        self.assertEqual(path, progress.progress_dir() / f"{SID}.json")
        rec = progress.read(SID)
        self.assertEqual((rec["pct"], rec["stage"], rec["waiting"]), (45, "stage two", "owner"))
        self.assertIn("updated", rec)
        self.assertTrue(progress.clear(SID))
        self.assertIsNone(progress.read(SID))
        self.assertFalse(progress.clear(SID))

    def test_read_bad_files(self):
        progress.progress_dir().mkdir(parents=True)
        f = progress.path_for(SID)
        for body in ("not json", "[1]", '{"pct": "50"}', '{"pct": true}', "{}"):
            f.write_text(body)
            self.assertIsNone(progress.read(SID), body)
        f.write_text('{"pct": 150.4}')
        self.assertEqual(progress.read(SID)["pct"], 100)

    def test_bad_values(self):
        with self.assertRaises(ValueError):
            progress.write(SID, 101)
        with self.assertRaises(ValueError):
            progress.path_for("../etc/passwd")


class ResolveTest(unittest.TestCase):
    PS = f"""  PID  PPID ARGS
  10     1 tmux new-session -d -s cm
  20    10 claude --resume {SID} --fork-session --session-id {OTHER} --remote-control x
  30    20 /bin/bash -c cm progress 5
  40    30 python3 -m cm progress 5
  50     1 claude --resume {SID}
  60    50 bash
"""

    def procs(self):
        return procs.parse_ps(self.PS)

    def test_id_from_args(self):
        self.assertEqual(progress.id_from_args(f"claude --resume {SID} --session-id {OTHER}"), OTHER)
        self.assertEqual(progress.id_from_args(f"claude --resume {SID} --remote-control a b"), SID)
        self.assertEqual(progress.id_from_args(f"claude --session-id={SID}"), SID)
        self.assertIsNone(progress.id_from_args("claude --remote-control x"))

    def test_managed_ancestor_beats_env(self):
        got = progress.resolve_session_id({"CLAUDE_CODE_SESSION_ID": SID}, 30, self.procs(), {OTHER})
        self.assertEqual(got, OTHER)

    def test_env_when_ancestor_not_managed(self):
        got = progress.resolve_session_id({"CLAUDE_CODE_SESSION_ID": OTHER}, 60, self.procs(), set())
        self.assertEqual(got, OTHER)

    def test_ancestor_without_env(self):
        self.assertEqual(progress.resolve_session_id({}, 60, self.procs(), set()), SID)

    def test_nothing(self):
        self.assertIsNone(progress.resolve_session_id({}, 999, self.procs(), set()))


class InputEmptyTest(unittest.TestCase):
    def test_cases(self):
        self.assertTrue(progress.input_empty(IDLE))
        self.assertFalse(progress.input_empty(TYPED))
        self.assertTrue(progress.input_empty("> "))
        self.assertFalse(progress.input_empty("no prompt here"))


class CliTest(Env):
    def run_cm(self, *argv, env=None, ps=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}), \
                mock.patch.object(procs, "ps_all", lambda: procs.parse_ps(ps)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_env_session(self):
        code, out, _ = self.run_cm("progress", "45", "этап", "--waiting", "ревью", env={"CLAUDE_CODE_SESSION_ID": SID})
        self.assertEqual(code, 0, out)
        rec = json.loads(progress.path_for(SID).read_text())
        self.assertEqual((rec["pct"], rec["stage"], rec["waiting"]), (45, "этап", "ревью"))

    def test_session_by_name_and_clear(self):
        state.add(state.new_entry(SID, "/tmp", "work"))
        self.assertEqual(self.run_cm("progress", "7", "--session", "work")[0], 0)
        self.assertEqual(progress.read(SID)["pct"], 7)
        self.assertEqual(self.run_cm("progress", "--clear", "--session", "work")[0], 0)
        self.assertIsNone(progress.read(SID))

    def test_errors(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
            self.assertEqual(self.run_cm("progress", "5")[0], 1)
        self.assertEqual(self.run_cm("progress", "150", "--session", SID)[0], 1)
        self.assertEqual(self.run_cm("progress", "--session", SID)[0], 1)
        self.assertEqual(self.run_cm("progress", "5", "--clear", "--session", SID)[0], 1)


class PassTest(Env):
    def setUp(self):
        super().setUp()
        self.entry = state.new_entry(SID, "/tmp", "work")
        state.add(self.entry)
        self.screen = IDLE
        self.panes = [100]
        self.keys = []
        for name, fn in (("is_alive", lambda n: True),
                         ("window_pane_pids", lambda n: list(self.panes)),
                         ("capture", lambda n, l=50: self.screen),
                         ("send_keys", lambda n, *k: self.keys.append((n, k)))):
            p = mock.patch.object(tmux, name, fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(daemon.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        self.title = None
        p = mock.patch.object(claude_store, "last_custom_title", lambda sid: self.title)
        p.start()
        self.addCleanup(p.stop)
        self.track = {SID: {}}

    def renames(self):
        return [k[1] for _, k in self.keys if k[0] == "-l"]

    def run_pass(self):
        daemon.progress_pass(state.load(), self.track)

    def test_no_file_no_rename(self):
        self.run_pass()
        self.assertEqual(self.keys, [])

    def test_rename_once_per_change(self):
        progress.write(SID, 45)
        self.run_pass()
        label = daemon.label(self.entry)
        self.assertEqual(self.renames(), [f"/rename [45%] {label}"])
        self.assertEqual(self.keys[-1], (WIN, ("Enter",)))
        self.run_pass()
        self.assertEqual(len(self.renames()), 1)
        progress.write(SID, 60, "other stage")
        self.run_pass()
        self.assertEqual(self.renames()[-1], f"/rename [60%] {label}")
        progress.clear(SID)
        self.run_pass()
        self.assertEqual(self.renames()[-1], f"/rename {label}")
        self.run_pass()
        self.assertEqual(len(self.renames()), 3)

    def test_same_pct_other_stage_no_rename(self):
        progress.write(SID, 45, "a")
        self.run_pass()
        progress.write(SID, 45, "b")
        self.run_pass()
        self.assertEqual(len(self.renames()), 1)

    def test_blocked_screens_wait(self):
        progress.write(SID, 45)
        for scr in (PERM, AUQ, TYPED):
            self.screen = scr
            self.run_pass()
        self.assertEqual(self.keys, [])
        self.screen = IDLE
        self.run_pass()
        self.assertEqual(len(self.renames()), 1)

    def test_relaunch_renames_again(self):
        progress.write(SID, 45)
        self.run_pass()
        self.panes = [200]
        self.run_pass()
        self.assertEqual(len(self.renames()), 2)

    def test_control_untouched(self):
        cid = config.control_id()
        state.add(state.new_entry(cid, "/tmp", config.CONTROL_NAME))
        self.track[cid] = {}
        progress.write(cid, 45)
        self.run_pass()
        self.assertEqual(self.keys, [])

    def test_dead_session_skipped(self):
        progress.write(SID, 45)
        with mock.patch.object(tmux, "is_alive", lambda n: False):
            self.run_pass()
        self.assertEqual(self.keys, [])


class PassRaceTest(PassTest):
    def test_stale_prefix_removed_once(self):
        self.title = "[45%] old"
        self.run_pass()
        self.assertEqual(self.renames(), [f"/rename {daemon.label(self.entry)}"])
        self.run_pass()
        self.assertEqual(len(self.renames()), 1)

    def test_plain_title_left_alone(self):
        self.title = "my own name"
        self.run_pass()
        self.run_pass()
        self.assertEqual(self.keys, [])

    def test_dialog_appears_before_lock(self):
        progress.write(SID, 45)
        real = tmux.window_lock
        def lock_then_dialog(win):
            self.screen = PERM
            return real(win)
        with mock.patch.object(tmux, "window_lock", lock_then_dialog):
            self.run_pass()
        self.assertEqual(self.keys, [])
        self.screen = IDLE
        self.run_pass()
        self.assertEqual(len(self.renames()), 1)

    def test_relaunch_before_lock(self):
        progress.write(SID, 45)
        real = tmux.window_lock
        def lock_then_relaunch(win):
            self.panes = [300]
            return real(win)
        with mock.patch.object(tmux, "window_lock", lock_then_relaunch):
            self.run_pass()
        self.assertEqual(self.keys, [])


class StopClearsTest(Env):
    def test_stop_removes_progress(self):
        state.add(state.new_entry(SID, "/tmp", "work"))
        progress.write(SID, 10)
        with mock.patch.object(tmux, "kill", lambda n: None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["stop", "work"]), 0)
        self.assertIsNone(progress.read(SID))


class TitleTest(Env):
    def test_last_custom_title(self):
        proj = os.path.join(self.tmp.name, "claude", "projects", "p")
        os.makedirs(proj)
        with open(os.path.join(proj, f"{SID}.jsonl"), "w") as fh:
            fh.write('{"type":"custom-title","customTitle":"a","sessionId":"x"}\n')
            fh.write('{"type":"user","message":"custom-title"}\n')
            fh.write('{"type":"custom-title","customTitle":"[5%] b","sessionId":"x"}\n')
            fh.write('broken "custom-title"\n')
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": os.path.join(self.tmp.name, "claude")}):
            self.assertEqual(claude_store.last_custom_title(SID), "[5%] b")
            self.assertIsNone(claude_store.last_custom_title(OTHER))


class TickTest(Env):
    def test_tick_runs_pass_at_interval(self):
        calls = []
        with mock.patch.object(daemon, "ensure_control", lambda: None), \
                mock.patch.object(state, "load", lambda: []), \
                mock.patch.object(daemon, "progress_pass", lambda s, t: calls.append(1)):
            track = {}
            daemon.tick(track)
            daemon.tick(track)
            self.assertEqual(len(calls), 1)
            track[""]["progress_at"] -= daemon.PROGRESS_INTERVAL
            daemon.tick(track)
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
