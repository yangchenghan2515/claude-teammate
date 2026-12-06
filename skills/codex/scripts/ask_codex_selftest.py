# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
"""Self-test: ask_codex.sh conflict check + dispatch lock, with a stub codex.

    python3 -I ~/.claude/skills/codex/scripts/ask_codex_selftest.py   (~1.5 min)

Runs a copy of ask_codex.sh and teammate/scripts/preflight.py in a temp tree
(the lock lands in the copy's .runtime, never the real one), CODEX_BIN points at
a bash stub, env -i with a minimal PATH, so the real codex can never start.
The stub logs "<pid> <args>", sleeps, then prints a minimal Codex JSON stream.
Not named test_* on purpose: it starts processes and waits 30 s.
"""
import os, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path

REAL = Path(__file__).resolve().parents[2]  # .../skills
root = Path(tempfile.mkdtemp(prefix="askcodex-stub-"))
(root / "skills/codex/scripts").mkdir(parents=True)
(root / "skills/teammate/scripts").mkdir(parents=True)
shutil.copy2(REAL / "codex/scripts/ask_codex.sh", root / "skills/codex/scripts/")
shutil.copy2(REAL / "teammate/scripts/preflight.py", root / "skills/teammate/scripts/")
ASK = root / "skills/codex/scripts/ask_codex.sh"
LOCK = root / "skills/codex/.runtime/dispatch.lock"
PREFLIGHT = root / "skills/teammate/scripts/preflight.py"
LOG = root / "stub.log"
(root / "bin").mkdir()
stub = root / "bin/codex"
stub.write_text(
    '#!/bin/bash\necho "$$ $*" >> "$STUB_LOG"\ncat >/dev/null\nsleep "${STUB_SLEEP:-3}"\n'
    'echo \'{"type":"thread.started","thread_id":"stub-thread"}\'\n'
    'echo \'{"type":"item.completed","item":{"type":"agent_message","text":"STUB-OK"}}\'\n'
    'echo \'{"type":"turn.completed"}\'\n')
stub.chmod(0o755)
(root / "home").mkdir()
PY_DIR = str(Path((shutil.which("python3.12") or shutil.which("python3"))).parent)
JQ_DIR = str(Path(shutil.which("jq")).parent)

results = []
def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))

def env(sleep=3, **extra):
    e = {"PATH": f"{PY_DIR}:{JQ_DIR}:/usr/bin:/bin", "HOME": str(root / "home"),
         "CODEX_BIN": str(stub), "STUB_LOG": str(LOG), "STUB_SLEEP": str(sleep)}
    e.update(extra)
    return e

def ws(name):
    p = root / "ws" / name
    p.mkdir(parents=True, exist_ok=True)
    return p

def start(w, ro=False, sleep=3, extra_args=(), **extra):
    args = ["/bin/bash", str(ASK), "-w", str(w)] + (["--read-only"] if ro else []) + list(extra_args) + ["task"]
    return subprocess.Popen(args, env=env(sleep, **extra), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, stdin=subprocess.DEVNULL)

def log_lines():
    return LOG.read_text().splitlines() if LOG.exists() else []

def wait_log(n, limit=10):
    t = time.time()
    while time.time() - t < limit:
        if len(log_lines()) >= n:
            return True
        time.sleep(0.05)
    return False

def finish(*ps):
    return [(p.wait(60), *p.communicate()) for p in ps]

def reset():
    LOG.unlink(missing_ok=True)
    assert not LOG.exists()

# 0 / -o: plain dispatch, no WARN; xcold-style -o path does not trip set -u
reset()
rc, out, err = finish(start(ws("o"), extra_args=["-o", str(root / "o.md")], sleep=0))[0]
check("stub actually ran (not the real codex)", len(log_lines()) == 1, err)
check("no 'conflict check unavailable' on a normal dispatch", "conflict check unavailable" not in err, err)
check("-o dispatch has no unbound variable", "unbound variable" not in err and rc not in (4, 5), f"rc={rc} {err}")
check("success path: rc 0, -o file holds the agent message, stdout has no stray pids",
      rc == 0 and "STUB-OK" in (root / "o.md").read_text() and not out.strip().split()[0].isdigit() if out.strip() else rc == 0,
      f"rc={rc} out={out[:200]!r} err={err[:300]}")

# --session (exec resume) skips the lock entirely: no 5 s hold
reset()
while LOCK.exists():  # the previous dispatch's releaser may still hold it
    time.sleep(0.05)
t = time.time()
subprocess.run(["/bin/bash", str(ASK), "-w", str(ws("resume")), "--session", "abc", "task"], env=env(0),
               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
check(f"--session dispatch leaves no lock behind (took {time.time() - t:.2f}s)", not LOCK.exists())

# two different dirs, write, concurrently
reset()
r = finish(start(ws("d1")), start(ws("d2")))
check("two write dispatches in different dirs both run", len(log_lines()) == 2 and all(x[0] not in (4, 5) for x in r), str(r))

# same dir, two writes
reset()
a = start(ws("same"), sleep=4)
wait_log(1)
stub_pid = log_lines()[0].split()[0]
time.sleep(0.3)
b = start(ws("same"))
rcb, _, errb = finish(b)[0]
check("same dir second write -> exit 4", rcb == 4, f"rc={rcb} {errb}")
check("exit-4 stderr names the stub codex pid", f"pid={stub_pid}" in errb, errb)
check("lock dir gone after exit 4", not LOCK.exists())
c = start(ws("third"), sleep=0)
rcc, _, errc = finish(c)[0]
check("third dispatch in another dir runs", rcc not in (4, 5) and len(log_lines()) == 2, f"rc={rcc} {errc}")
finish(a)

# read vs write in the same dir, both directions
reset()
a = start(ws("rw"), sleep=4); wait_log(1); time.sleep(0.3)
rc, _, err = finish(start(ws("rw"), ro=True))[0]
check("write running, same-dir read-only -> exit 4", rc == 4, f"rc={rc} {err}")
finish(a)
reset()
a = start(ws("rw2"), ro=True, sleep=4); wait_log(1); time.sleep(0.3)
rc, _, err = finish(start(ws("rw2")))[0]
check("read-only running, same-dir write -> exit 4", rc == 4, f"rc={rc} {err}")
finish(a)

# 4 read-only, same dir, at once; 4 writes, different dirs, at once
reset()
r = finish(*[start(ws("r4"), ro=True, sleep=1) for _ in range(4)])
check("4 same-dir read-only at once all run, no exit 5", len(log_lines()) == 4 and all(x[0] not in (4, 5) for x in r), str([x[0] for x in r]))
reset()
r = finish(*[start(ws(f"w4-{i}"), sleep=1) for i in range(4)])
check("4 different-dir writes at once all run, no exit 5", len(log_lines()) == 4 and all(x[0] not in (4, 5) for x in r), str([x[0] for x in r]))

# lock release timing
reset()
a = start(ws("t"), sleep=3)
wait_log(1, 15); seen = time.time()
while LOCK.exists() and time.time() - seen < 6:
    time.sleep(0.02)
gap = time.time() - seen
check(f"lock released within 1 s of the stub appearing (took {gap:.2f}s)", gap < 1.0)
finish(a)
reset()
t = time.time()
subprocess.run(["/bin/bash", str(ASK), "-w", str(ws("fast")), "task"], env=env(0),
               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
el = time.time() - t
check(f"instant stub: caller's subprocess.run returns within 2 s (took {el:.2f}s)", el < 2.0)
time.sleep(5.5)  # let that releaser finish

# outer ask_codex.sh SIGKILLed while the stub keeps running
reset()
a = start(ws("orphan"), sleep=5); wait_log(1); time.sleep(0.3)
os.kill(a.pid, signal.SIGKILL); a.wait()
time.sleep(0.2)
r = subprocess.run([sys.executable, str(PREFLIGHT), "--check", "--workspace", str(ws("orphan"))], capture_output=True, text=True)
check("after kill -9 of the outer script the orphan codex still counts (exit 4)", r.returncode == 4, r.stderr)
time.sleep(5)

# CODEX_DISPATCH_GROUP exempts both modes
reset()
g = {"CODEX_DISPATCH_GROUP": "run-x"}
r = finish(start(ws("grp"), sleep=2, **g), start(ws("grp"), sleep=2, **g), start(ws("grp"), ro=True, sleep=2, **g))
check("group workers in one dir (2 write + 1 read) all run", len(log_lines()) == 3 and all(x[0] not in (4, 5) for x in r), str([x[0] for x in r]))

# stale lock -> exit 5 for both modes after ~30 s
reset()
LOCK.mkdir(parents=True, exist_ok=True)
t = time.time()
r = finish(start(ws("s1")), start(ws("s2"), ro=True))
el = time.time() - t
check(f"stale lock: write and read-only both exit 5 (after {el:.0f}s)", [x[0] for x in r] == [5, 5] and 28 < el < 40, str([x[0] for x in r]))
check("exit-5 stderr names the lock path", str(LOCK) in r[0][2], r[0][2])
check("stale lock: stub never ran", not log_lines())
LOCK.rmdir()

# .runtime not writable -> immediate exit 5 naming the dir, not a 30 s wait
rt = LOCK.parent
rt.chmod(0o555)
try:
    t = time.time()
    rc, _, err = finish(start(ws("ro-runtime")))[0]
    check(f"unwritable .runtime: exit 5 at once (took {time.time() - t:.1f}s)",
          rc == 5 and time.time() - t < 3 and "not writable" in err, f"rc={rc} {err}")
finally:
    rt.chmod(0o755)

print(f"\n{sum(results)}/{len(results)} passed; tree {root}")
sys.exit(0 if all(results) else 1)
