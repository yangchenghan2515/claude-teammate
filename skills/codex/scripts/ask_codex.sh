#!/usr/bin/env bash
# Derived from claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# Modifications Copyright 2026 yangchenghan2515.
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

# --- Timing instrumentation (writes to stderr) ---
if [[ "${CODEX_TIMING:-}" == "1" ]]; then
  _ts() {
    local ts
    ts="$(date +%s%3N 2>/dev/null || true)"
    if [[ "$ts" =~ ^[0-9]+$ ]]; then
      echo "$ts"
    else
      python -c "import time; print(int(time.time()*1000))"
    fi
  }
  _timing_events_file=""
  _timing_record() {
    local key="$1" ts
    ts="$(_ts)"
    echo "[timing] ${key}=${ts}" >&2
    if [[ -n "${_timing_events_file:-}" ]]; then
      printf '%s=%s\n' "$key" "$ts" >> "$_timing_events_file"
    fi
  }
  _timing_first() {
    local key="$1"
    [[ -n "${_timing_events_file:-}" && -s "$_timing_events_file" ]] || return 0
    awk -F= -v key="$key" '$1 == key { print $2; exit }' "$_timing_events_file"
  }
  _timing_value() {
    local key="$1" value="$2"
    if [[ -n "$value" ]]; then
      echo "[timing] ${key}=${value}" >&2
    else
      echo "[timing] ${key}=NA" >&2
    fi
  }
  _timing_delta() {
    local label="$1" start="$2" finish="$3"
    if [[ "$start" =~ ^[0-9]+$ && "$finish" =~ ^[0-9]+$ ]]; then
      echo "[timing] ${label}=$((finish - start))ms" >&2
    else
      echo "[timing] ${label}=NA" >&2
    fi
  }
  _t_start=$(_ts)
  echo "[timing] script_start=$_t_start" >&2
fi

usage() {
  cat <<'USAGE'
Usage:
  ask_codex.sh <task> [options]
  ask_codex.sh -t <task> [options]

Task input:
  <task>                       First positional argument is the task text
  -t, --task <text>            Alias for positional task (backward compat)
  (stdin)                      Pipe task text via stdin if no arg/flag given

File context (optional, repeatable):
  -f, --file <path>            Priority file path

Multi-turn:
      --session <id>           Resume a previous session (thread_id from prior run)

Options:
  -w, --workspace <path>       Workspace directory (default: current directory)
      --model <name>           Model override
      --reasoning <level>      Reasoning effort, e.g. low/medium/high/xhigh/max (default: $CODEX_REASONING, else ~/.codex/config.toml)
      --sandbox <mode>         Sandbox mode override
      --read-only              Read-only sandbox (no file changes)
      --full-auto              Full-auto mode (default)
  -o, --output <path>          Output file path
  -h, --help                   Show this help

Output (on success):
  session_id=<thread_id>       Use with --session for follow-up calls
  output_path=<file>           Path to response markdown

Examples:
  # New task (positional)
  ask_codex.sh "Add error handling to api.ts" -f src/api.ts

  # With explicit workspace
  ask_codex.sh "Fix the bug" -w /other/repo

  # Continue conversation
  ask_codex.sh "Also add retry logic" --session <id>
USAGE
}

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "[ERROR] Missing required command: $1" >&2
    exit 1
  fi
}

# Locate the codex binary even when PATH lacks the npm global bin dir. This
# happens when ask_codex.sh is spawned by a process whose PATH was not set up
# by the user's interactive shell (e.g. a python interpreter launched outside
# the login shell). Mirrors the Git Bash discovery fallback in codex_workflow.py:
# explicit override -> already-on-PATH -> common npm global locations.
ensure_codex_on_path() {
  # 1. Explicit override (point CODEX_BIN at the codex executable)
  if [[ -n "${CODEX_BIN:-}" && -x "${CODEX_BIN}" ]]; then
    PATH="$(cd "$(dirname "${CODEX_BIN}")" && pwd):$PATH"
    return
  fi
  # 2. Already reachable
  command -v codex >/dev/null 2>&1 && return
  # 3. Common npm global locations (npm's configured prefix first, if any)
  local candidates=(
    "$HOME/.npm-global/bin"
    "$HOME/.npm/bin"
    "/usr/local/bin"
    "/opt/homebrew/bin"
  )
  if command -v npm >/dev/null 2>&1; then
    local npm_prefix
    npm_prefix="$(npm prefix -g 2>/dev/null || true)"
    [[ -n "$npm_prefix" ]] && candidates=("$npm_prefix/bin" "${candidates[@]}")
  fi
  local dir
  for dir in "${candidates[@]}"; do
    if [[ -x "$dir/codex" ]]; then
      PATH="$dir:$PATH"
      return
    fi
  done
}

trim_whitespace() {
  # Pure-bash edge trim. The previous awk RS="" (paragraph mode) version
  # concatenated blank-line-separated paragraphs with no separator, silently
  # mangling every multi-paragraph prompt.
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

to_abs_if_exists() {
  local target="$1"
  if [[ -e "$target" ]]; then
    local dir
    dir="$(cd "$(dirname "$target")" && pwd)"
    echo "$dir/$(basename "$target")"
    return
  fi
  echo "$target"
}

resolve_file_ref() {
  local workspace="$1" raw="$2" cleaned
  cleaned="$(trim_whitespace "$raw")"
  [[ -z "$cleaned" ]] && { echo ""; return; }
  if [[ "$cleaned" =~ ^(.+)#L[0-9]+$ ]]; then cleaned="${BASH_REMATCH[1]}"; fi
  if [[ "$cleaned" =~ ^(.+):[0-9]+(-[0-9]+)?$ ]]; then cleaned="${BASH_REMATCH[1]}"; fi
  if [[ "$cleaned" != /* ]]; then cleaned="$workspace/$cleaned"; fi
  to_abs_if_exists "$cleaned"
}

append_file_refs() {
  local raw="$1" item
  IFS=',' read -r -a items <<< "$raw"
  for item in "${items[@]}"; do
    local trimmed
    trimmed="$(trim_whitespace "$item")"
    [[ -n "$trimmed" ]] && file_refs+=("$trimmed")
  done
}

# --- Parse arguments ---

workspace="${PWD}"
task_text=""
# 默认钉 -sol 档：teammate 的派发多数是审核。改成你的账号能用的模型；单次换模型用 CODEX_MODEL=<型号>。
# 只管经本脚本的调用，用户自己开 Codex 仍按 ~/.codex/config.toml。preflight.py 读这一行。
model="gpt-6.2-sol"
model_flag=""
reasoning_effort=""
sandbox_mode=""
read_only=false
full_auto=true
output_path=""
session_id=""
file_refs=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -w|--workspace)   workspace="${2:-}"; shift 2 ;;
    -t|--task)        task_text="${2:-}"; shift 2 ;;
    -f|--file|--focus) append_file_refs "${2:-}"; shift 2 ;;
    --model)          model="${2:-}"; model_flag=1; shift 2 ;;
    --reasoning)      reasoning_effort="${2:-}"; shift 2 ;;
    --sandbox)        sandbox_mode="${2:-}"; full_auto=false; shift 2 ;;
    --read-only)      read_only=true; full_auto=false; shift ;;
    --full-auto)      full_auto=true; shift ;;
    --session)        session_id="${2:-}"; shift 2 ;;
    -o|--output)      output_path="${2:-}"; shift 2 ;;
    -h|--help)        usage; exit 0 ;;
    -*)               echo "[ERROR] Unknown option: $1" >&2; usage >&2; exit 1 ;;
    *)                if [[ -z "$task_text" ]]; then task_text="$1"; shift; else echo "[ERROR] Unexpected argument: $1" >&2; usage >&2; exit 1; fi ;;
  esac
done

ensure_codex_on_path
require_cmd codex
require_cmd jq

# --- Validate inputs ---

if [[ ! -d "$workspace" ]]; then
  echo "[ERROR] Workspace does not exist: $workspace" >&2; exit 1
fi
workspace="$(cd "$workspace" && pwd)"

if [[ -z "$task_text" && ! -t 0 ]]; then
  task_text="$(cat)"
fi
task_text="$(trim_whitespace "$task_text")"

if [[ -z "$task_text" ]]; then
  echo "[ERROR] Request text is empty. Pass a positional arg, --task, or stdin." >&2; exit 1
fi

# --- Prepare output path ---

if [[ -z "$output_path" ]]; then
  timestamp="$(date -u +"%Y%m%d-%H%M%S")"
  skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  # $$ + RANDOM: arena/parallel spawn several instances within the same second;
  # a bare second-resolution timestamp collides and every agent reads one file.
  output_path="$skill_dir/.runtime/${timestamp}-$$-${RANDOM}.md"
fi
output_dir="$(dirname "$output_path")"
[[ -d "$output_dir" ]] || mkdir -p "$output_dir"
output_base="$(basename "$output_path")"
raw_events_path="$output_dir/${output_base%.*}.events.jsonl"

# --- Build file context block ---

file_block=""
if (( ${#file_refs[@]} > 0 )); then
  file_block=$'\nPriority files (read these first before making changes):'
  for ref in "${file_refs[@]}"; do
    resolved="$(resolve_file_ref "$workspace" "$ref")"
    [[ -z "$resolved" ]] && continue
    exists_tag="missing"
    [[ -e "$resolved" ]] && exists_tag="exists"
    file_block+=$'\n- '"${resolved} (${exists_tag})"
  done
fi

# --- Build prompt ---

prompt="$task_text"
if [[ -n "$file_block" ]]; then
  prompt+=$'\n'"$file_block"
fi

# --- Determine reasoning effort ---

# CODEX_MODEL: one dispatch on another model (e.g. the user names gpt-6.1-sol) without moving the pinned
# default above, which other sessions and preflight.py rely on. --model still wins.
[[ -z "$model_flag" && -n "${CODEX_MODEL:-}" ]] && model="$CODEX_MODEL"
if [[ -z "$reasoning_effort" ]]; then
  # CODEX_REASONING is set by codex_workflow.py --reasoning so every dispatch
  # path (serial, arena, parallel) inherits it without threading a flag through.
  # Neither set → pass no -c override, so ~/.codex/config.toml's
  # model_reasoning_effort governs (a hardcoded medium used to mask it).
  reasoning_effort="${CODEX_REASONING:-}"
fi

# --- Build codex command ---

if [[ -n "$session_id" ]]; then
  # Resume mode: continue a previous session.
  # Note: --sandbox/--full-auto are omitted because `codex exec resume`
  # reuses the sandbox settings from the original session.
  # Verified with codex-cli 0.150.1: resume <thread_id> + stdin prompt works;
  # event schema (thread.started/turn.*/item.completed) unchanged.
  cmd=(codex exec resume --skip-git-repo-check --json)
  [[ -n "$reasoning_effort" ]] && cmd+=(-c "model_reasoning_effort=\"$reasoning_effort\"")
  [[ -n "$model" ]] && cmd+=(-m "$model")
  cmd+=("$session_id")
else
  # New session
  cmd=(codex exec --cd "$workspace" --skip-git-repo-check --json)
  [[ -n "$reasoning_effort" ]] && cmd+=(-c "model_reasoning_effort=\"$reasoning_effort\"")
  if [[ "$read_only" == true ]]; then
    cmd+=(--sandbox read-only)
  elif [[ -n "$sandbox_mode" ]]; then
    cmd+=(--sandbox "$sandbox_mode")
  elif [[ "$full_auto" == true ]]; then
    # codex-cli 0.150+ 移除了 --full-auto(0.144 起 deprecated),传入即 clap 解析
    # 报错秒退(无任何 JSON 事件)。等价写法 = --sandbox workspace-write +
    # approval_policy=never(0.150.1 起验证可用)。没有 agent 消息的 exit 3 常是 OpenAI
    # 服务端内容过滤掐断 turn(events.jsonl 里 type=error / turn.failed),
    # 任务文本里的某些措辞会概率性触发,与沙箱/审批参数无关。
    # 另:~/.codex/models_cache.json 跨版本 schema 双向不兼容(0.144⇄0.150 互相
    # missing field),升降级后启动即失败的先 rm 该文件让 codex 重拉。
    # 报 400 "not supported when using Codex with a ChatGPT account"(+ "Model
    # metadata not found")时,常见原因是 CLI 过旧而不是账号(0.150.1 上遇到,
    # 0.156.1 起正常):先 `npm view @openai/codex version` 比版本、升级 CLI,再疑账号。
    cmd+=(--sandbox workspace-write -c 'approval_policy="never"')
  fi
  [[ -n "$model" ]] && cmd+=(-m "$model")
fi

# --- Progress watcher function ---

print_progress() {
  local line="$1"
  local item_type cmd_str preview
  # Fast string checks before calling jq
  case "$line" in
    *'"item.started"'*'"command_execution"'*)
      cmd_str=$(printf '%s' "$line" | jq -r '.item.command // empty' 2>/dev/null | sed 's|^/bin/zsh -lc ||; s|^/bin/bash -c ||' | cut -c1-100)
      [[ -n "$cmd_str" ]] && echo "[codex] > $cmd_str" >&2
      ;;
    *'"item.completed"'*'"agent_message"'*)
      preview=$(printf '%s' "$line" | jq -r '.item.text // empty' 2>/dev/null | head -1 | cut -c1-120)
      [[ -n "$preview" ]] && echo "[codex] $preview" >&2
      ;;
  esac
}

# --- Execute and capture JSON output ---

stderr_file="$(mktemp)"
json_file="$(mktemp)"
prompt_file="$(mktemp)"
timing_events_file="$(mktemp)"
# The lock clause matters only between taking the dispatch lock and handing it
# to the background releaser (see "Conflict check before dispatch" below).
_lock_held=""
trap 'rm -f "$stderr_file" "$json_file" "$prompt_file" "$timing_events_file"; if [[ -n "$_lock_held" ]]; then rmdir "$dispatch_lock" 2>/dev/null || true; fi' EXIT
if [[ "${CODEX_TIMING:-}" == "1" ]]; then
  _timing_events_file="$timing_events_file"
fi

# Write prompt to a temp file and pipe from there to avoid shell argument
# length issues and encoding problems with very long or multi-byte prompts.
printf "%s" "$prompt" > "$prompt_file"

# --- Conflict check before dispatch (2026-11-25) ---
# Two Codex runs must not share a directory when either writes (rule:
# teammate/scripts/preflight.py find_conflicts). Who is running comes from ps.
# The lock spans "check" to "our codex is visible in ps", so two dispatches a
# few seconds apart still see each other. parallel_scheduler.py sets
# CODEX_DISPATCH_GROUP: its workers share one dir by design and skip this.
# Exit 4 = conflict, exit 5 = lock busy for 30 s or not creatable; both happen
# before codex runs. Self-test: ask_codex_selftest.py next to this script.
codex_skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
dispatch_lock="$codex_skill_dir/.runtime/dispatch.lock"
# `exec resume` (--session) has no --cd in ps, so it is neither checked nor
# seen by others; holding the lock for it would only add 5 s.
if [[ -z "${CODEX_DISPATCH_GROUP:-}" && -z "$session_id" ]]; then
  preflight_py="$codex_skill_dir/../teammate/scripts/preflight.py"
  check_py="$(command -v python3.12 || command -v python3 || true)"
  check_ro_flag=""
  for ((i = 0; i + 1 < ${#cmd[@]}; i++)); do
    if [[ "${cmd[i]}" == "--sandbox" && "${cmd[i+1]}" == "read-only" ]]; then check_ro_flag="--read-only"; fi
  done
  mkdir -p "$codex_skill_dir/.runtime"
  if [[ ! -w "$codex_skill_dir/.runtime" ]]; then  # would otherwise wait 30 s and blame a busy lock
    echo "[ERROR] cannot create dispatch lock: $codex_skill_dir/.runtime is not writable" >&2
    exit 5
  fi
  _lock_tries=0
  until mkdir "$dispatch_lock" 2>/dev/null; do
    if (( _lock_tries >= 60 )); then  # 60 x 0.5 s
      echo "[ERROR] dispatch lock busy for 30s: $dispatch_lock (mtime $(stat -f '%Sm' "$dispatch_lock" 2>/dev/null || echo '?')). If it is over a minute old and no Codex dispatch is starting, rmdir it and retry." >&2
      exit 5
    fi
    sleep 0.5
    _lock_tries=$((_lock_tries + 1))
  done
  _lock_held=1
  known_pids=""
  if [[ -n "$check_py" && -f "$preflight_py" ]]; then
    check_rc=0
    check_err_file="$(mktemp)"
    known_pids="$("$check_py" "$preflight_py" --check --workspace "$workspace" ${check_ro_flag:+--read-only} 2>"$check_err_file")" || check_rc=$?
    check_err="$(cat "$check_err_file")"
    rm -f "$check_err_file"
    if (( check_rc == 4 )); then
      rmdir "$dispatch_lock" 2>/dev/null || true
      _lock_held=""
      echo "[ERROR] workspace busy: another Codex dispatch overlaps $workspace (exit 4; teammate SKILL.md Step 1)" >&2
      printf '%s\n' "$check_err" >&2
      exit 4
    elif (( check_rc != 0 )); then
      echo "[WARN] conflict check unavailable: rc=$check_rc ${check_err:0:300}" >&2
    fi
  else
    echo "[WARN] conflict check unavailable: no python3, or missing $preflight_py" >&2
  fi
  # Release once our codex shows up in ps (<= 5 s). Own process that ignores
  # group signals (tmux kill-session, Ctrl-C); silent so callers' pipes close.
  (
    trap '' HUP INT TERM
    # Without a working check the lock protects nothing: release at once.
    if [[ -n "$check_py" && -f "$preflight_py" ]]; then
      "$check_py" "$preflight_py" --wait-visible --workspace "$workspace" --known "$known_pids" || true
    fi
    rmdir "$dispatch_lock"
  ) >/dev/null 2>&1 </dev/null &
  _lock_held=""
fi

# Use a pseudo-TTY to force line-buffered JSONL output from codex on Linux/macOS
# (via `script`). On Windows, `script` is not available so we fall back to direct
# execution — output may block-buffer and progress won't stream in real-time, but
# functional results are identical.

inner_cmd="cd $(printf '%q' "$workspace") && $(printf '%q ' "${cmd[@]}") < $(printf '%q' "$prompt_file") 2>$(printf '%q' "$stderr_file")"

process_output() {
  while IFS= read -r line; do
    if [[ "${CODEX_TIMING:-}" == "1" ]]; then
      case "$line" in
        *'"thread.started"'*)  _timing_record "event_thread_started" ;;
        *'"turn.started"'*)    _timing_record "event_turn_started" ;;
        *'"agent_message"'*)   _timing_record "event_agent_message" ;;
        *'"turn.completed"'*)  _timing_record "event_turn_completed" ;;
      esac
    fi
    # Strip terminal artifacts (carriage return, ^D EOF marker, ANSI escapes, other control chars)
    cleaned="${line//$'\r'/}"
    cleaned="${cleaned//$'\004'/}"
    # Strip ANSI escape sequences: remove the ESC byte first, then CSI sequences, then non-JSON prefix
    cleaned="$(printf '%s' "$cleaned" | tr -d '\033' | sed 's/\[[0-9;]*[a-zA-Z]//g; s/^[^{]*//')"
    [[ -z "$cleaned" ]] && continue
    # Only process JSON lines (must start with '{')
    [[ "$cleaned" != \{* ]] && continue
    # Write to json_file for later parsing
    printf '%s\n' "$cleaned" >> "$json_file"
    # Only parse progress-relevant events (fast string check before jq)
    case "$cleaned" in
      *'"item.started"'*|*'"item.completed"'*) print_progress "$cleaned" ;;
    esac
  done
}

pipeline_exit=0
if [[ "${CODEX_TIMING:-}" == "1" ]]; then
  _t_before_exec=$(_ts)
  echo "[timing] before_codex_exec=$_t_before_exec" >&2
fi
if command -v script &>/dev/null; then
  # Linux/macOS: script creates a pseudo-TTY so codex line-buffers its JSONL output
  script -q /dev/null /bin/bash -c "$inner_cmd" | process_output || pipeline_exit=$?
else
  # Windows / fallback: run directly via bash -c (same command string as the
  # script path). No pseudo-TTY available, so output may block-buffer and
  # progress won't stream in real-time, but results are still correct.
  /bin/bash -c "$inner_cmd" | process_output || pipeline_exit=$?
fi

if [[ -s "$stderr_file" ]] && grep -q '\[ERROR\]' "$stderr_file" 2>/dev/null; then
  echo "[ERROR] Codex command failed" >&2
  cat "$stderr_file" >&2
  exit 1
fi

if [[ -s "$stderr_file" ]]; then
  cat "$stderr_file" >&2
fi

# Preserve the complete raw Codex JSON event stream next to the markdown
# summary so downstream timeline tools can inspect full-fidelity events.
cp "$json_file" "$raw_events_path"

# --- Extract thread_id and all messages from JSON stream ---

thread_id="$(jq -r 'select(.type == "thread.started") | .thread_id' < "$json_file" | head -1)"

# Collect agent messages only. The complete raw event stream remains available
# at raw_events_path for tooling that needs command or file-operation details.
jq -r '
  select(.type == "item.completed" and .item.type == "agent_message")
  | .item.text
' < "$json_file" 2>/dev/null > "$output_path"

# If nothing was captured, Codex produced no agent message. Write a fallback
# marker but remember to fail: a zero exit code must mean "Codex really
# responded", otherwise a downstream caller records a false completion on an
# empty/crashed run (script(1) on macOS does not reliably propagate codex's
# own exit status, so an empty output file is our ground truth for "no run").
no_response=0
if [[ ! -s "$output_path" ]]; then
  echo "(no response from codex)" > "$output_path"
  no_response=1
  echo "[ERROR] Codex produced no agent message (empty response)." >&2
  # Surface server-side failures (content-filter refusals, turn errors) that only
  # exist in the JSON stream as type=error / turn.failed. Without this the exit-3
  # is blank and undiagnosable.
  jq -r 'select(.type == "error" or .type == "turn.failed") | (.message // .error.message // empty)' \
    < "$json_file" 2>/dev/null | sort -u | sed 's/^/[codex-error] /' >&2
fi

# --- Output results ---

if [[ "${CODEX_TIMING:-}" == "1" ]]; then
  _t_done=$(_ts)
  _t_event_thread_started="$(_timing_first "event_thread_started")"
  _t_event_turn_started="$(_timing_first "event_turn_started")"
  _t_event_agent_message="$(_timing_first "event_agent_message")"
  _t_event_turn_completed="$(_timing_first "event_turn_completed")"

  echo "[timing] summary_start" >&2
  _timing_value "summary.script_start" "${_t_start:-}"
  _timing_value "summary.before_codex_exec" "${_t_before_exec:-}"
  _timing_value "summary.event_thread_started" "$_t_event_thread_started"
  _timing_value "summary.event_turn_started" "$_t_event_turn_started"
  _timing_value "summary.event_agent_message" "$_t_event_agent_message"
  _timing_value "summary.event_turn_completed" "$_t_event_turn_completed"
  _timing_value "summary.script_done" "$_t_done"
  _timing_delta "delta.script_start_to_before_codex_exec" "${_t_start:-}" "${_t_before_exec:-}"
  _timing_delta "delta.before_codex_exec_to_event_thread_started" "${_t_before_exec:-}" "$_t_event_thread_started"
  _timing_delta "delta.event_thread_started_to_event_turn_started" "$_t_event_thread_started" "$_t_event_turn_started"
  _timing_delta "delta.event_turn_started_to_event_agent_message" "$_t_event_turn_started" "$_t_event_agent_message"
  _timing_delta "delta.event_agent_message_to_event_turn_completed" "$_t_event_agent_message" "$_t_event_turn_completed"
  _timing_delta "delta.event_turn_completed_to_script_done" "$_t_event_turn_completed" "$_t_done"
  _timing_delta "delta.before_codex_exec_to_script_done" "${_t_before_exec:-}" "$_t_done"
  _timing_delta "delta.script_start_to_script_done" "${_t_start:-}" "$_t_done"
  echo "[timing] summary_end" >&2
fi

if [[ -n "$thread_id" ]]; then
  echo "session_id=$thread_id"
fi
echo "output_path=$output_path"
echo "raw_events_path=$raw_events_path"

# Signal failure (after emitting the paths above, so the caller can still
# inspect the raw event log) when Codex produced no agent message. This keeps
# the caller's exit-code check honest instead of masking an empty run as exit 0.
if [[ "${no_response:-0}" == "1" ]]; then
  exit 3
fi
