#!/usr/bin/env python3
# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
"""离线自检:副本过滤与结果判定。不联网。"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import ask_gemini as g


def rejects(fn, code):
    try:
        fn()
    except SystemExit as e:
        assert e.code == code, e.code
    else:
        raise AssertionError("应当拒绝")


with tempfile.TemporaryDirectory() as t:
    ws, out = Path(t, "ws"), Path(t, "out")
    (ws / ".agents").mkdir(parents=True)
    for name in ("a.py", ".env", "server.key", ".agents/s.json", "new.py", "ignored.txt"):
        (ws / name).write_text("x")
    Path(t, "outside").write_text("x")
    (ws / "link").symlink_to(Path(t, "outside"))
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    subprocess.run(["git", "-C", str(ws), "add", "-f", "a.py", ".env", "server.key",
                    ".agents/s.json", "link"], check=True)
    copied, skipped = g.stage(ws, ["new.py"], out)
    assert copied == ["a.py", "new.py"], copied
    assert set(skipped) == {".env", "server.key", ".agents/s.json", "link"}, skipped
    rejects(lambda: g.stage(ws, ["../outside"], out), 2)
    rejects(lambda: g.stage(ws, [".env"], out), 2)
    rejects(lambda: g.stage(ws, ["link"], out), 2)

ok = {"status": "SUCCESS", "response": "hi", "conversation_id": "c"}
assert g.parse("noise\n" + json.dumps(ok))[0]["response"] == "hi"
rejects(lambda: g.parse(json.dumps({**ok, "response": "", "denied_actions": [{"action": "command"}]})), 3)
rejects(lambda: g.parse(json.dumps({**ok, "status": "ERROR"})), 3)
rejects(lambda: g.parse(""), 3)
rejects(lambda: g.parse("[]"), 3)
rejects(lambda: g.parse(json.dumps({"status": "SUCCESS", "response": "hi"})), 3)
rejects(lambda: g.parse(json.dumps({**ok, "response": None, "error": {"x": 1}})), 3)

with tempfile.TemporaryDirectory() as t:
    ws, ext = Path(t, "ws").resolve(), Path(t, "ext")
    (ws / "src").mkdir(parents=True)
    (ws / ".claude").mkdir()
    ext.mkdir()
    for name in ("a.py", "src/m.py", ".claude/settings.json", ".gitleaks.toml", ".env"):
        (ws / name).write_text("old\n")
    gitc = ["git", "-C", str(ws), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*gitc, "init", "-q"], check=True)
    subprocess.run([*gitc, "add", "-f", "."], check=True)
    subprocess.run([*gitc, "commit", "-qm", "x"], check=True)
    for name in ("a.py", ".env"):
        (ws / name).write_text("new-" + name + "\n")
    shutil.rmtree(ws / "src")
    (ext / "m.py").write_text("OUTSIDE")
    (ws / "src").symlink_to(ext)
    out = Path(t, "out")
    out.mkdir()
    copied, skipped = g.stage(ws, [], out)
    assert copied == ["_DIFF.patch", "a.py"], (copied, skipped)
    diff = (out / "_DIFF.patch").read_text()
    assert "+new-a.py" in diff and ".env" not in diff and "OUTSIDE" not in diff, diff
    out2 = Path(t, "out2")
    out2.mkdir()
    assert g.stage(ws, ["a.py"], out2, only=True)[0] == ["_DIFF.patch", "a.py"]
    assert "src/" not in (out2 / "_DIFF.patch").read_text()
    rejects(lambda: g.stage(ws, ["a.py"], out2, only=True, base="nope"), 2)
    out3 = Path(t, "out3")
    out3.mkdir()
    assert g.stage(ws, [], out3, only=True, allow_empty=True)[0] == []  # opinion: brief only
    rejects(lambda: g.stage(ws, [], out3, only=True), 2)  # review: nothing to send is an error
for name in (".git-credentials", ".pgpass", "api.token", "kubeconfig", "service-account-prod.json", "a.py"):
    assert g.is_secret(name) == (name != "a.py"), name
for name in ("known_hosts", "vault.kdbx", "app.db", "a.sqlite3", "x.gpg", ".zsh_history",  # one sample per pattern
             ".env", ".env.local", "server.pem", "tls.key", "c.p12", "c.pfx", "k.jks", "a.keystore", "AuthKey.p8",
             "id_rsa", "id_dsa.pub", "id_ed25519", "id_ecdsa", "credentials.json", "my_secret.txt", ".netrc",
             ".npmrc", ".pypirc", ".htpasswd", ".zshenv", ".dockercfg", "terraform.tfstate.backup", "prod.tfvars",
             "vpn.ovpn", ".bash_history", ".python_history"):
    assert g.is_secret(name), name
with tempfile.TemporaryDirectory() as t:  # whole sensitive folders are never sent
    w = Path(t).resolve()  # macOS temp dirs sit behind a symlink, which allowed() rejects
    Path(w, "ok.py").write_text("x")
    assert g.allowed(w, "ok.py")
    for rel in (".ssh/config", ".docker/config.json", ".git/config", "sub/.aws/config", ".azure/profile.json",
                ".gnupg/settings", ".kube/client.conf", ".SSH/config", ".agent/x", ".gemini/x", "App.DB", "data.sqlite", ".GiTlEaKsIgNoRe"):
        Path(w, rel).parent.mkdir(parents=True, exist_ok=True)
        Path(w, rel).write_text("x")
        assert not g.allowed(w, rel), rel
    for rel in (".gitignore", ".ssh-notes/x", "my.git/x"):  # only exact folder names are blocked
        Path(w, rel).parent.mkdir(parents=True, exist_ok=True)
        Path(w, rel).write_text("x")
        assert g.allowed(w, rel), rel
with tempfile.TemporaryDirectory() as t:  # hostile repo config: fsmonitor must not run
    ws = Path(t, "ws")
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "a.py").write_text("x")
    subprocess.run(["git", "-C", str(ws), "add", "a.py"], check=True)
    marker = Path(t, "pwned")
    subprocess.run(["git", "-C", str(ws), "config", "core.fsmonitor", f"touch {marker}; false"], check=True)
    Path(t, "out4").mkdir()
    g.stage(ws, [], Path(t, "out4"))
    assert not marker.exists(), "fsmonitor from repo config ran"
    (ws / "_BRIEF.md").write_text("mine")
    rejects(lambda: g.stage(ws, ["_BRIEF.md"], out2), 2)
    (ws / ".git" / "index").write_text("broken")
    rejects(lambda: g.stage(ws, ["a.py"], out2), 2)
# GEMINI_AUTH 写错值不能静默走订阅
import os, sys
r = subprocess.run([sys.executable, str(Path(g.__file__)), "--task-file", __file__, "--dry-run"],
                   env={**os.environ, "GEMINI_AUTH": "apikey"}, capture_output=True, text=True)
assert r.returncode == 2 and "GEMINI_AUTH" in r.stderr, (r.returncode, r.stderr)
# 真跑一遍命令行,agy 换成桩:只准读副本目录的设置要真的传给它,两种登录方式都要
for auth in ("subscription", "api-key"):
    with tempfile.TemporaryDirectory(dir="/tmp") as t:
        ws, stub, got = Path(t, "ws"), Path(t, "agy"), Path(t, "argv.json")
        ws.mkdir()
        (ws / "a.py").write_text("x = 1\n")
        Path(t, "brief.md").write_text("look")
        stub.write_text(f"#!{sys.executable}\nimport json, sys\njson.dump(sys.argv, open({str(got)!r}, 'w'))\n"
                        "print(json.dumps({'status': 'SUCCESS', 'response': 'hi', 'conversation_id': 'c'}))\n")
        stub.chmod(0o755)
        r = subprocess.run([sys.executable, str(Path(g.__file__)), "--task-file", str(Path(t, "brief.md")), "--workspace", str(ws),
                            "--only", "-f", "a.py", "--auth", auth],
                           env={**os.environ, "AGY_BIN": str(stub), "GEMINI_API_KEY": "k", "TMPDIR": "/tmp"}, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        argv = json.loads(got.read_text())
        s = json.loads(argv[argv.index("--settings") + 1])
        assert s["agentMode"] == "" and s["allowNonWorkspaceAccess"] is False and "--no-server" in argv
        assert {"command(*)", "write_file(*)", "read_file(/Users)", "read_file(/home)"} <= set(s["permissions"]["deny"])
        assert ("modelProvider" in s) == (auth == "api-key")
print("selftest OK")
