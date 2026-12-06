# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import subprocess
import sys

from preflight import find_conflicts, model_check, parse_dispatches

HERE = Path(__file__).resolve().parent
SNAP = "/Users/u/work/proj/tmp/review-r1/snap"
# One dispatch in the shape ps shows it on macOS (three wrapper lines, one dispatch; synthetic PIDs).
REAL_PS = f"""1002 script -q /dev/null /bin/bash -c cd {SNAP} && codex exec --cd {SNAP} --skip-git-repo-check --json --sandbox workspace-write -c approval_policy=\\"never\\" -m gpt-6.2-sol
1003 /bin/bash -c cd {SNAP} && codex exec --cd {SNAP} --skip-git-repo-check --json --sandbox workspace-write -c approval_policy=\\"never\\" -m gpt-6.2-sol
1004 /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/../CodexCLI.app/Contents/MacOS/codex exec --cd {SNAP} --skip-git-repo-check --json --sandbox workspace-write -c approval_policy="never" -m gpt-6.2-sol
1001 /Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python /Users/u/.claude/scripts/codex_workflow.py serial --intent test
"""


def line(pid: int, ws: str, sandbox: str | None = "workspace-write", exe: str = "/x/codex") -> str:
    tail = f" --sandbox {sandbox}" if sandbox else ""
    return f"{pid} {exe} exec --cd {ws} --skip-git-repo-check --json{tail} -m m"


def d(pid: int, ws: str, ro: bool = False) -> dict:
    return {"pid": pid, "workspace": ws, "read_only": ro}

CACHE = {
    "fetched_at": "2026-01-01T00:00:00Z",
    "models": [
        {"slug": "gpt-6-sol", "visibility": "list", "priority": 4},
        {"slug": "gpt-reserve", "visibility": "hide", "priority": 0},
        {"slug": "gpt-6.1-sol", "visibility": "list", "priority": 1},
        {"slug": "gpt-6-astra", "visibility": "list", "priority": 2},
    ],
}


class ModelCheckTests(unittest.TestCase):
    def run_check(self, config: str | None, cache: dict | None, ask_pin: str = "") -> dict:
        with tempfile.TemporaryDirectory() as d:
            if config is not None:
                Path(d, "config.toml").write_text(config, encoding="utf-8")
            if cache is not None:
                Path(d, "models_cache.json").write_text(json.dumps(cache), encoding="utf-8")
            ask = Path(d, "ask_codex.sh")
            ask.write_text(f'task_text=""\nmodel="{ask_pin}"\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {"CODEX_HOME": d}):
                return model_check(ask)

    def test_ask_codex_pin_wins_over_config(self):
        r = self.run_check('model = "gpt-6.1-sol"\n', CACHE, ask_pin="gpt-6-astra")
        self.assertEqual(r["codex_model"], "gpt-6-astra")
        self.assertFalse(r["codex_model_update_available"])  # sol ranks higher, but other tier

    def test_newer_same_tier(self):
        cache = {**CACHE, "models": CACHE["models"] + [
            {"slug": "gpt-6.1-astra", "visibility": "list", "priority": 0}]}
        r = self.run_check(None, cache, ask_pin="gpt-6-astra")
        self.assertEqual(r["codex_top_model"], "gpt-6.1-astra")
        self.assertTrue(r["codex_model_update_available"])

    def test_pin_delisted(self):
        r = self.run_check(None, CACHE, ask_pin="gpt-5-astra-old")
        self.assertTrue(r["codex_model_update_available"])

    def test_pinned_is_top(self):
        r = self.run_check('model = "gpt-6.1-sol"\n', CACHE)
        self.assertEqual(r["codex_top_model"], "gpt-6.1-sol")  # hidden priority-0 ignored
        self.assertFalse(r["codex_model_update_available"])

    def test_pinned_is_older(self):
        r = self.run_check('model = "gpt-6-sol"\n', CACHE)
        self.assertEqual(r["codex_top_model"], "gpt-6.1-sol")
        self.assertTrue(r["codex_model_update_available"])

    def test_no_pin_no_prompt(self):
        r = self.run_check('model_reasoning_effort = "high"\n', CACHE)
        self.assertFalse(r["codex_model_update_available"])

    def test_missing_cache_fails_open(self):
        r = self.run_check('model = "gpt-6-sol"\n', None)
        self.assertIn("model_check_error", r)


class ParseTests(unittest.TestCase):
    def test_real_dispatch_counts_once(self):
        got = parse_dispatches(REAL_PS)
        self.assertEqual([g["pid"] for g in got], [1004])
        self.assertFalse(got[0]["read_only"])
        self.assertEqual(got[0]["workspace"], os.path.realpath(SNAP))

    def test_empty(self):
        self.assertEqual(parse_dispatches(""), [])

    def test_bash_stub_line(self):
        got = parse_dispatches("5 /bin/bash /tmp/s/bin/codex exec --cd /tmp/w --skip-git-repo-check --json --sandbox read-only")
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["read_only"])

    def test_space_in_dir(self):
        ws = "/U/work/my proj/snap"
        got = parse_dispatches(line(7, ws))
        self.assertEqual(got[0]["workspace"], os.path.realpath(ws))
        self.assertEqual(find_conflicts(got, "/U/work/my proj/other", False), [])

    def test_no_cd_listed_never_conflicts(self):
        got = parse_dispatches("9 /x/codex exec --model m --skip-git-repo-check --sandbox read-only Reply")
        self.assertEqual(got, [d(9, "", True)])
        self.assertEqual(find_conflicts(got, "/", False), [])

    def test_cd_without_sandbox_is_write(self):
        self.assertFalse(parse_dispatches(line(3, "/a", sandbox=None))[0]["read_only"])

    def test_workflow_script_not_a_dispatch(self):
        self.assertEqual(parse_dispatches("1 python3.12 /u/codex_workflow.py exec --cd /a --skip-git-repo-check"), [])


class ConflictTests(unittest.TestCase):
    def c(self, running: dict, ws: str, ro: bool) -> bool:
        return bool(find_conflicts([running], ws, ro))

    def test_rules(self):
        cases = [  # (running dir, running ro, new dir, new ro, conflict?)
            ("/a/b", False, "/a/b", False, True),     # both write, same
            ("/a", False, "/a/b", False, True),       # both write, running is ancestor
            ("/a/b", False, "/a", False, True),       # both write, new is ancestor
            ("/a/b", False, "/a/c", False, False),    # siblings
            ("/a/b", False, "/a/bc", False, False),   # string prefix only
            ("/a/b", True, "/a/b", False, True),      # read + write, same dir
            ("/a/b", False, "/a/b", True, True),
            ("/a/b", False, "/a", True, False),       # read in ancestor, write below
            ("/a", False, "/a/b", True, False),       # write in ancestor, read below
            ("/a/b", True, "/a/b", True, False),      # both read
        ]
        for rw, rro, nw, nro, want in cases:
            with self.subTest(running=(rw, rro), new=(nw, nro)):
                self.assertEqual(self.c(d(1, rw, rro), nw, nro), want)

    def test_symlink_same_dir(self):
        with tempfile.TemporaryDirectory() as t:
            real = Path(t, "real"); real.mkdir()
            link = Path(t, "link"); link.symlink_to(real)
            running = parse_dispatches(line(4, str(real)))
            self.assertTrue(find_conflicts(running, str(link), False))


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str, py: str = sys.executable) -> subprocess.CompletedProcess:
        return subprocess.run([py, str(HERE / "preflight.py"), *args], capture_output=True, text=True)

    def test_workspace_required(self):
        r = self.run_cli()
        self.assertEqual(r.returncode, 2)
        self.assertIn("--workspace", r.stderr)

    def test_check_on_stdlib_39(self):
        # /usr/bin/python3 has no tomllib; --check must not need it.
        with tempfile.TemporaryDirectory() as t:
            r = self.run_cli("--check", "--workspace", t, py="/usr/bin/python3")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_check_sees_non_ascii_dir_under_c_locale(self):
        with tempfile.TemporaryDirectory() as t:
            stub = Path(t, "codex")
            stub.write_text("#!/bin/bash\nsleep 5\n")
            stub.chmod(0o755)
            ws = Path(t, "中文目录"); ws.mkdir()
            p = subprocess.Popen(["/bin/bash", str(stub), "exec", "--cd", str(ws), "--skip-git-repo-check", "--sandbox", "workspace-write"])
            try:
                import time
                time.sleep(0.3)
                r = subprocess.run([sys.executable, str(HERE / "preflight.py"), "--check", "--workspace", str(ws)],
                                   capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
                self.assertEqual(r.returncode, 4, r.stderr)
            finally:
                p.kill(); p.wait()

    def test_check_exit_4_on_conflict(self):
        with tempfile.TemporaryDirectory() as t:
            stub = Path(t, "codex")
            stub.write_text("#!/bin/bash\nsleep 5\n")
            stub.chmod(0o755)
            ws = Path(t, "w"); ws.mkdir()
            p = subprocess.Popen(["/bin/bash", str(stub), "exec", "--cd", str(ws), "--skip-git-repo-check", "--sandbox", "workspace-write"])
            try:
                import time
                time.sleep(0.3)
                r = self.run_cli("--check", "--workspace", str(ws))
                self.assertEqual(r.returncode, 4, r.stderr)
                self.assertIn(f"pid={p.pid}", r.stderr)
                self.assertEqual(self.run_cli("--check", "--workspace", t, "--read-only").returncode, 0)
            finally:
                p.kill(); p.wait()


if __name__ == "__main__":
    unittest.main()
