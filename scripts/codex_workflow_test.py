#!/usr/bin/env python3
# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
"""codex_workflow.py 写路径自检: 全程在 mktemp 沙箱里跑脚本副本 (HOME 改写), 不碰真实 ~/.claude.

假 ask_codex.sh 顶替 Codex, FAKE_PLANT=<link>=<target> 时模拟 Codex 在运行中往 --output 位置埋软链.
派发确认框已删除: 假 osascript 只作绊线, 任何一次运行弹了框就判失败.
绊线只认按名字 (经 PATH) 调用的 osascript; 用绝对路径或别的弹窗方式时不会触发.
跑法: python3 ~/.claude/scripts/codex_workflow_test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REAL = Path(__file__).resolve().parent.parent  # 真实 ~/.claude, 只从这里拷副本
# realpath: macOS 的 /var 是 /private/var 的软链, 被测脚本比较的是解析后的物理路径
SANDBOX = Path(os.path.realpath(tempfile.mkdtemp(prefix="cwf-test-")))
CLAUDE = SANDBOX / "home" / ".claude"
TEAMMATE = CLAUDE / "skills" / "teammate"
BOARD_DIR = TEAMMATE / "workspace"
PROJ = SANDBOX / "proj"
DIALOG = SANDBOX / "dialog.log"
SENTINEL = CLAUDE / "CLAUDE.md"
FAILS = []

FAKE_OSASCRIPT = """#!{py}
import os, sys
with open(os.environ["DIALOG_LOG"], "a") as f:
    f.write(sys.argv[-2] + "\\n----\\n")  # 倒数第二个参数是弹窗正文
sys.exit(1)
"""

FAKE_ASK_CODEX = """#!{py}
import os, sys
sys.stdin.read()
with open(os.path.join(os.environ["SANDBOX"], "ask.log"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
plant = os.environ.get("FAKE_PLANT")
if plant:
    link, target = plant.split("=", 1)
    os.symlink(target, link)
out = os.path.join(os.environ["SANDBOX"], "codex-reply.md")
with open(out, "w") as f:
    f.write("fake reply\\n===HANDOFF===\\ndone\\n===END===\\n")
print("session_id=fake-session")
print("output_path=" + out)
"""

# 写前复查刚通过就把父目录换成外指软链(竞态): 逐级 O_NOFOLLOW 必须让写入失败并改打 stdout
RACE = """
import os, sys
sys.path.insert(0, sys.argv[1])
import codex_workflow as cw
proj, outside = sys.argv[2], sys.argv[3]
os.mkdir(os.path.join(proj, "d"))
check = cw._contained
def check_then_swap(path, root, flag):
    resolved = check(path, root, flag)
    os.rename(os.path.join(proj, "d"), os.path.join(proj, "d.old"))
    os.symlink(outside, os.path.join(proj, "d"))
    return resolved
cw._contained = check_then_swap
sys.exit(3 if not cw._write_output(os.path.join(proj, "d", "r.md"), "RACED", proj) else 0)
"""


def setup():
    for rel in ("codex_workflow.py", "file_lock.py", "compose_prompt.py", "check_inbox.py"):
        (CLAUDE / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy2(REAL / "scripts" / rel, CLAUDE / "scripts" / rel)
    shutil.copytree(REAL / "prompts", CLAUDE / "prompts")
    (TEAMMATE / "scripts").mkdir(parents=True)
    for rel in ("sync_task_board.py", "state_machine.py", "parallel_scheduler.py"):
        shutil.copy2(REAL / "skills" / "teammate" / "scripts" / rel, TEAMMATE / "scripts" / rel)
    BOARD_DIR.mkdir()
    (BOARD_DIR / "task-board.md").write_text("")
    for path, body in ((SANDBOX / "bin" / "osascript", FAKE_OSASCRIPT),
                       (CLAUDE / "skills" / "codex" / "scripts" / "ask_codex.sh", FAKE_ASK_CODEX)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body.format(py=sys.executable))
        path.chmod(0o755)
    PROJ.mkdir()
    SENTINEL.write_text("SENTINEL\n")


def env(**extra):
    e = dict(os.environ, HOME=str(SANDBOX / "home"), SANDBOX=str(SANDBOX),
             PATH=f"{SANDBOX / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
             DIALOG_LOG=str(DIALOG))
    for k in ("FAKE_PLANT", "CLAUDECODE"):
        e.pop(k, None)
    e.update({k: v for k, v in extra.items() if v})
    return e


def run(*args, plant=None):
    DIALOG.unlink(missing_ok=True)
    p = subprocess.run([sys.executable, str(CLAUDE / "scripts" / "codex_workflow.py"), *args],
                       capture_output=True, text=True, cwd=PROJ, timeout=120,
                       env=env(FAKE_PLANT=plant, CLAUDECODE="1"))
    if DIALOG.exists():  # 绊线: 确认框已删, 不该再弹
        check(f"no confirmation dialog: {' '.join(args)[:80]}", False, DIALOG.read_text())
    return p


def asked():
    log = SANDBOX / "ask.log"
    return log.read_text() if log.exists() else ""


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name)
    if not ok:
        FAILS.append(name)
        print("      " + detail.strip()[-1200:].replace("\n", "\n      "))


def main():
    setup()
    serial = ("serial", "--intent", "research", "--task", "t")

    # (A) record-phase --board 越界: 直接路径 / ../ 穿越 / 外指软链 / 软链环 / 目录本身
    (BOARD_DIR / "link.md").symlink_to(SENTINEL)
    (BOARD_DIR / "loop.md").symlink_to("loop.md")
    (BOARD_DIR / "sub").mkdir()
    for board in (SENTINEL, BOARD_DIR / ".." / ".." / ".." / "CLAUDE.md", BOARD_DIR / "link.md",
                  BOARD_DIR / "loop.md", BOARD_DIR / "sub"):
        p = run("record-phase", "--board", str(board), "--subject", "x", "--body", "PWNED")
        check(f"A  record-phase rejects --board {board}",
              p.returncode == 2 and SENTINEL.read_text() == "SENTINEL\n"
              and not (CLAUDE / "CLAUDE.md.lock").exists()
              and not (TEAMMATE / "messages.jsonl").exists(), p.stderr)
    p = run("record-phase", "--subject", "fallback", "--body", "BODY-OK")
    check("A  record-phase on the default board still records",
          p.returncode == 0 and "BODY-OK" in (BOARD_DIR / "task-board.md").read_text(), p.stderr)

    # (B) --output 出了 workspace(未给 -w 时是 cwd)在派发前就被拒
    outside = SANDBOX / "outside.md"
    (PROJ / "adir").mkdir()
    for extra in (("-o", str(outside)), ("-o", "../outside.md"), ("-o", str(PROJ / "adir")),
                  ("-w", str(PROJ / "sub"), "-o", str(PROJ / "x.md"))):
        (SANDBOX / "ask.log").unlink(missing_ok=True)
        p = run(*serial, *extra)
        check(f"B  rejects {' '.join(extra)} before dispatch",
              p.returncode == 2 and not outside.exists() and not (PROJ / "x.md").exists()
              and not asked(), p.stderr)

    # (C) parallel --tasks 不收 --output(它永远不会被写)
    plan = json.dumps([{"task": "a", "read_only": True}])
    (SANDBOX / "ask.log").unlink(missing_ok=True)
    p = run("parallel", "--tasks", plan, "-o", str(PROJ / "sum.md"))
    check("C  --tasks rejects --output (it would never be written)",
          p.returncode == 2 and not asked(), p.stderr)

    # (D) 直接派发, 不弹框; 跑在 -w 给的目录(软链解析后)
    (PROJ / "a").mkdir()
    (PROJ / "wslink").symlink_to(PROJ / "a")
    (SANDBOX / "ask.log").unlink(missing_ok=True)
    p = run(*serial, "-w", str(PROJ / "wslink"))
    check("D  serial dispatches at once in the resolved -w dir",
          p.returncode == 0 and f"--workspace {PROJ / 'a'}" in asked(), p.stdout + p.stderr + asked())

    # (D) --tasks 真派发: 每个任务跑在自己解析后的目录, 全局 --read-only 不覆盖任务自己的设置
    (PROJ / "b").mkdir()
    plan = json.dumps([{"task": "w", "workspace": str(PROJ / "wslink"), "read_only": False},
                       {"task": "r", "workspace": str(PROJ / "b"), "read_only": True}])
    (SANDBOX / "ask.log").unlink(missing_ok=True)
    p = run("parallel", "--read-only", "--tasks", plan)
    lines = asked().splitlines()
    wl = [l for l in lines if f"--workspace {PROJ / 'a'}" in l]
    rl = [l for l in lines if f"--workspace {PROJ / 'b'}" in l]
    check("D  --tasks runs each task in its resolved dir with its own read_only",
          p.returncode == 0 and len(lines) == 2 and len(wl) == 1 and "--read-only" not in wl[0]
          and len(rl) == 1 and "--read-only" in rl[0], p.stdout + p.stderr + asked())

    # 正常写出(--output 事先是指向外部文件的硬链接: 换新 inode, 不改外部内容)
    # + Codex 运行中埋软链不被跟随
    out = PROJ / "result.md"
    os.link(SENTINEL, out)
    p = run(*serial, "-w", str(PROJ), "-o", str(out))
    check("B  run writes --output inside the workspace, not through a hardlink",
          p.returncode == 0 and "Collaboration Result" in out.read_text()
          and SENTINEL.read_text() == "SENTINEL\n", p.stderr)
    planted = PROJ / "planted.md"
    p = run(*serial, "-w", str(PROJ), "-o", str(planted), plant=f"{planted}={SENTINEL}")
    check("B  symlink planted during the Codex run is not written through (result goes to stdout)",
          p.returncode == 1 and SENTINEL.read_text() == "SENTINEL\n"
          and "Collaboration Result" in p.stdout, p.stderr)
    outdir = SANDBOX / "outdir"
    outdir.mkdir()
    p = subprocess.run([sys.executable, "-c", RACE, str(CLAUDE / "scripts"), str(PROJ), str(outdir)],
                       capture_output=True, text=True, env=env(), timeout=60)
    check("B  parent dir swapped right after the write-time check is not followed",
          p.returncode == 3 and not (outdir / "r.md").exists() and "RACED" in p.stdout,
          p.stdout + p.stderr)

    if FAILS:
        print(f"\n{len(FAILS)} FAILED; sandbox kept at {SANDBOX}")
        return 1
    shutil.rmtree(SANDBOX)
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
