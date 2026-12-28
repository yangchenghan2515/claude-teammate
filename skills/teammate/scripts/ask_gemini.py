#!/usr/bin/env python3
# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
"""只读调用 Gemini:把工作区副本交给 agy,打印审查意见或独立第二意见。

认证:默认 --auth subscription,用 agy 已缓存的 Google 账号登录(AI Pro/Ultra 订阅额度,
先在终端交互运行一次 agy 登录);--auth api-key 用环境变量 GEMINI_API_KEY。

--mode review(默认)审代码或文稿;--mode opinion 对简报里的问题独立给方案,可以只发简报(--only 不带 -f)。

退出码:0 有意见;2 本地拒绝(未发送任何内容);3 agy 失败或空回复。
"""
import argparse
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

AGY = Path(os.path.abspath(os.path.expanduser(os.environ.get("AGY_BIN") or shutil.which("agy") or Path.home() / ".local/bin/agy")))
SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
                "*.p8", "id_rsa*", "id_dsa*", "id_ed25519*", "id_ecdsa*", "credentials*", "*secret*", "*.token",
                ".netrc", ".npmrc", ".pypirc", ".pgpass", ".git-credentials", ".htpasswd",
                ".zshenv", ".dockercfg", "*.tfstate*", "*.tfvars*", "kubeconfig",
                "service-account*.json", "known_hosts", "*.kdbx", "*.db", "*.sqlite", "*.sqlite3",
                "*.ovpn", "*.gpg", ".bash_history", ".zsh_history", ".python_history")
AGENT_DIRS = {".agents", ".agent", ".gemini", ".claude"}  # agent 配置不进副本
SENSITIVE_DIRS = {".git", ".ssh", ".aws", ".docker", ".gnupg", ".kube", ".azure"}  # 整个目录不发
SCANNER_FILES = {".gitleaks.toml", ".gitleaksignore"}  # 被审仓库不能改写发送前的扫描规则
RESERVED = ("_BRIEF.md", "_DIFF.patch")
# 只准读副本目录。agy -p 不写模式就是 auto,目录外和家目录的文件都读得到,不报错(agy 1.6.4 实测)。
# agentMode "" 要人批准,没有人批准就等于拒绝,agy 整份不出回答;deny 压过用户自己设置里的 allow。联网搜索不归权限管,读网页照旧放行。
SETTINGS = {"agentMode": "", "toolPermission": "request-review", "allowNonWorkspaceAccess": False,
            "permissions": {"allow": ["read_url(*)"],
                            "deny": ["command(*)", "write_file(*)", "execute_url(*)", "mcp(*)", "read_file(/Users)", "read_file(/home)"]}}
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")

PROMPT = """You are an independent code reviewer. Review only; never modify files.
You have no directory listing or search tool, and shell commands are denied: calling one
discards your whole answer. Read files with your file viewing tool, using the paths below.
Read the brief first, then _DIFF.patch if listed (changes vs HEAD), then every file you need. Report findings with file:line and a
concrete failure scenario; say what you did not check. Start with `model_id: <your model>`.

Brief: {brief}

Files:
{files}
"""


OPINION = """You are an independent technical advisor giving a blind second opinion.
Another engineer is answering the same question separately; you cannot see their answer.
You have no directory listing or search tool, and shell commands are denied: calling one
discards your whole answer. Read the brief first, then any listed files with your file viewing
tool. Give your own recommendation, the main alternatives you rejected and why, the risks, and
what evidence would change your mind. Say what you did not check. Start with `model_id: <your model>`.

Brief: {brief}

Files:
{files}
"""


RESUME = """Follow-up review. The files have CHANGED since your previous turn and now live in a
new directory; everything you read before is stale. Read every file below again from these new
paths before answering. Same rules as before: review only, no shell commands. Answer the new
brief; do not repeat your earlier report. Start with `model_id: <your model>`.

New brief:
{brief}

Files:
{files}
"""


def die(code, msg):
    print(f"ask_gemini: {msg}", file=sys.stderr)
    sys.exit(code)


def is_secret(rel):
    return any(fnmatch.fnmatch(Path(rel).name.lower(), p) for p in SECRET_NAMES)


def allowed(ws, rel):
    """能否发送;rel 的任何一级是软链接时 resolve() 结果不同,一律不发。"""
    p = ws / rel
    parts = {s.lower() for s in Path(rel).parts}  # 大小写不敏感的卷上 .ClAuDe 就是 .claude
    return (not is_secret(rel) and not (AGENT_DIRS | SENSITIVE_DIRS) & parts
            and Path(rel).name.lower() not in SCANNER_FILES and p.resolve() == p)


def git(ws, *args):
    # 被审仓库的 .git/config 不可信:关掉 fsmonitor(它会执行配置里的命令)
    return subprocess.run(["git", "-C", str(ws), "-c", "core.fsmonitor=false", "--literal-pathspecs", *args],
                          capture_output=True, env={**os.environ, "LC_ALL": "C"})


def tracked_files(ws):
    """跟踪文件;非 git 目录返回 None;其他 git 错误直接拒绝,不静默只审一部分。"""
    r = git(ws, "ls-files", "-z")
    if r.returncode == 0:
        return [p for p in r.stdout.decode().split("\0") if p]
    if b"not a git repository" in r.stderr:
        return None
    die(2, f"git ls-files 失败: {r.stderr.decode(errors='replace')[:300]}")


def stage(workspace, extra, dest, only=False, base="HEAD", allow_empty=False):
    """复制跟踪文件(only 时不复制)和点名文件,写 diff;返回 (已复制, 已跳过)。"""
    ws = workspace.resolve()
    tracked = None if only else tracked_files(ws)
    named = []
    for f in extra:
        p = (ws / f).resolve()
        if not p.is_file() or not p.is_relative_to(ws):
            die(2, f"-f 必须是工作区内的现有文件: {f}")
        rel = str(p.relative_to(ws))
        if p != Path(os.path.abspath(ws / f)) or not allowed(ws, rel):
            die(2, f"拒绝发送(软链接、疑似密钥或配置文件): {f}")
        named.append(rel)
    copied, skipped = [], []
    for rel in dict.fromkeys((tracked or []) + named):
        if rel in RESERVED:
            die(2, f"项目文件与保留名冲突: {rel}")
        src = ws / rel
        if not src.is_file() or not allowed(ws, rel):
            skipped.append(rel)
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        try:  # 检查后被换成软链接或特殊文件时拒绝,不跟随
            fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as e:
            die(2, f"拒绝发送(无法以不跟随软链接的方式打开): {rel}: {e.strerror}")
        with os.fdopen(fd, "rb") as fin:
            if not stat.S_ISREG(os.fstat(fin.fileno()).st_mode):
                die(2, f"拒绝发送(不是普通文件): {rel}")
            with open(dest / rel, "wb") as fout:
                shutil.copyfileobj(fin, fout)
        copied.append(rel)
    if not copied:
        if allow_empty:
            return copied, skipped
        die(2, "没有可发送的文件(非 git 目录请用 -f 点名)")
    paths = named if only else [r for r in (tracked or []) if allowed(ws, r)]
    has_base = git(ws, "rev-parse", "--verify", "-q", f"{base}^{{commit}}").returncode == 0
    if base != "HEAD" and not has_base:
        die(2, f"--base 不是有效提交: {base}")
    if paths and has_base:
        d = git(ws, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--relative",
                base, "--", *paths)
        if d.returncode != 0:
            die(2, f"git diff 失败: {d.stderr.decode(errors='replace')[:300]}")
        if d.stdout:
            (dest / "_DIFF.patch").write_bytes(d.stdout)
            copied.insert(0, "_DIFF.patch")
    if "_DIFF.patch" not in copied:
        print(f"ask_gemini: 注意:相对 {base} 没有 diff,审查者看不到改动(已提交请用 --base)", file=sys.stderr)
    return copied, skipped


def parse(stdout):
    """取 agy 的 JSON 结果行;失败、空回复、格式异常都算错(被拒权限时 agy 仍报 SUCCESS)。"""
    try:
        r = json.loads(stdout.strip().splitlines()[-1])
        denied = [d.get("action") for d in r.get("denied_actions") or []]
        ok = (r.get("status") == "SUCCESS" and r["response"].strip()
              and isinstance(r["conversation_id"], str))
    except (IndexError, ValueError, KeyError, TypeError, AttributeError):
        die(3, f"agy 返回格式异常: {stdout.strip()[-600:]}")
    if not ok:
        die(3, f"status={r.get('status')} 空回复或失败 denied={denied} "
               f"conversation={r.get('conversation_id')} error={str(r.get('error') or '')[:600]}")
    return r, denied


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--task-file", required=True, type=Path, help="审查简报(需求原话、改了什么、清单)")
    ap.add_argument("--workspace", type=Path, default=Path.cwd())
    ap.add_argument("-f", "--file", action="append", default=[], help="额外发送的文件(未跟踪文件)")
    ap.add_argument("--only", action="store_true", help="只发 -f 点名的文件和它们的 diff,不发其他跟踪文件")
    ap.add_argument("--base", default="HEAD", help="diff 的基准提交;改动已提交时用,如 HEAD~1")
    ap.add_argument("--auth", choices=("subscription", "api-key"),
                    default=os.environ.get("GEMINI_AUTH") or "subscription",
                    help="subscription: agy 缓存的 Google 账号登录(默认);api-key: GEMINI_API_KEY")
    ap.add_argument("--mode", choices=("review", "opinion"), default="review",
                    help="review: 审代码或文稿;opinion: 对简报里的问题给独立第二意见")
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL") or "gemini-4-neon-high")
    ap.add_argument("--resume", help="上次打印的 conversation_id,用于复审")
    ap.add_argument("--dry-run", action="store_true", help="只列出会发送的文件,不发送")
    a = ap.parse_args()
    if a.auth not in ("subscription", "api-key"):  # argparse 不校验来自 GEMINI_AUTH 的默认值
        die(2, f"--auth/GEMINI_AUTH 只能是 subscription 或 api-key,收到 {a.auth!r}")
    if not a.dry_run and a.auth == "api-key" and not os.environ.get("GEMINI_API_KEY"):
        die(2, "--auth api-key 需要 GEMINI_API_KEY")
    if not a.dry_run and not (AGY.is_file() and os.access(AGY, os.X_OK)):
        die(2, f"找不到 agy: {AGY}")
    if not shutil.which("gitleaks"):
        die(2, "缺少 gitleaks,无法扫描密钥,不发送")
    brief = a.task_file.read_text(encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="gemini-review-") as tmp:
        dest = Path(tmp)
        copied, skipped = stage(a.workspace, a.file, dest, a.only, a.base,
                                allow_empty=a.mode == "opinion" and a.only)
        (dest / "_BRIEF.md").write_text(brief, encoding="utf-8")
        try:
            scan = subprocess.run(["gitleaks", "dir", ".", "--no-banner", "--redact", "-v",
                                   "--ignore-gitleaks-allow"], cwd=dest, stdout=sys.stderr).returncode
        except OSError as e:
            die(2, f"gitleaks 无法启动,未发送: {e}")
        if scan != 0:
            die(2, "gitleaks 报告疑似密钥或扫描失败,未发送(可用 --only -f 缩小发送范围)")
        print(f"# 发送 {len(copied)} 个文件,跳过 {len(skipped)} 个: {skipped[:20]}", file=sys.stderr)
        if a.dry_run:
            print("\n".join(["_BRIEF.md", *copied]))
            return
        # subscription:不传 key,agy 用缓存的账号登录;api-key:只在本次会话切到 key
        settings = {**SETTINGS, "modelProvider": "gemini"} if a.auth == "api-key" else SETTINGS
        env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
        if a.auth == "api-key":
            env["GEMINI_API_KEY"] = os.environ["GEMINI_API_KEY"]
        if str(dest.resolve()).startswith(("/Users/", "/home/")):  # 副本也会被上面的 deny 挡住
            die(2, "临时目录在家目录下,未发送;换一个 TMPDIR(如 /tmp)")
        # --no-server:接上共享服务时,本次的设置管不到它
        cmd = [str(AGY), "--settings", json.dumps(settings), "--no-server", "--sandbox",
               "--model", a.model, "--output-format", "json", "--print-timeout", "20m",
               "-p", RESUME.format(brief=brief, files="\n".join(str(dest.resolve() / f) for f in copied))
               if a.resume else (OPINION if a.mode == "opinion" else PROMPT).format(
                   brief="_BRIEF.md", files="\n".join(copied) or "(none; answer from the brief)")]
        if a.resume:
            cmd += ["--conversation", a.resume]
        try:
            p = subprocess.run(cmd, cwd=dest, capture_output=True, text=True, timeout=1300,
                               env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            die(3, f"agy 启动失败或超时: {type(e).__name__}")
        if p.returncode != 0:
            hint = ("\n先在终端交互运行一次 agy 完成 Google 账号登录"
                    if "authentication required" in (p.stderr + p.stdout).lower() else "")
            die(3, f"agy exit={p.returncode}: {(p.stderr or p.stdout)[:800]}{hint}")
        r, denied = parse(p.stdout)

    print(r["response"])
    print(f"\n---\nconversation_id: {r['conversation_id']}\nrequested_model: {a.model}\nauth: {a.auth}\n"
          f"usage: {json.dumps(r.get('usage', {}))}")
    if denied:
        print(f"WARNING: 有操作被拒,审查可能不完整: {denied}")


if __name__ == "__main__":
    main()
