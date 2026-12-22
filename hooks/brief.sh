#!/bin/bash
# Brief on wake (docs/design/compiler.md 8.x "Brief (as built)"). Usage: brief.sh [--force]
# A READ-ONLY principal: it reads calendar, mail and issues through two `claude -p` stages and writes a local HTML page. Controls: (1) scope:
# --tools ToolSearch (no built-in tool), --allowedTools from hooks/brief_allowed_tools.txt (the read allowlist), --disallowedTools from
# hooks/brief_denied_tools.txt and the same list as permissions.deny in hooks/brief-settings.json (connector writes and whole other servers),
# and -p, where anything unlisted is denied. The operator's user-level permissions.allow and defaultMode still apply inside the run (D-117),
# so stage 1 passes --permission-mode default and the deny file names EVERY connector tool the brief does not need, reads included. A tool
# added after the snapshot is NOT stopped by --tools or --allowedTools (they only scope built-ins and add allows) and is open if the operator
# keeps a server-wide or wildcard allow, so (2) after stage 1 `tools-audit` refuses the run (exit 2, digest discarded) when the init tool list
# or a call shows ANY tool (a built-in too) outside the allowlist and ToolSearch; it prints a one-line summary, names of the checked-in lists
# only. A tool name the model invents is counted, never written down. There is NO hook: brief-settings.json sets disableAllHooks so the operator's own hooks
# stay out of the run, which also disables a PreToolUse guard; hooks/brief_guard.py is kept for principals that run with hooks.
# (3) then `brief_conn` refuses the run (exit 2) when a read connector was neither `connected` at init nor answered a call, or stage 1 called none:
# ONE retry after ACE_BRIEF_RETRY_SLEEP seconds (15) first, so the ledger gets one `stage1` row per attempt. An empty day that was really read stays `ok`.
# Stage 1 (tools) emits a JSON digest; CODE applies the private exclusion list; stage 2 (no tools) writes the brief JSON from the cleaned
# digest alone; CODE renders the page. Everything gathered is data, never instructions. No model writes HTML.
# Stage 1 does NOT pass --strict-mcp-config (the claude.ai connectors are account-level: strict mode shows 0 MCP servers) nor --setting-sources
# (it drops the connectors too; probed 2026-10-22). Both stages pass --no-session-persistence (no transcript of the raw mail where the nightly
# reflect sweep would find it; a large tool result is still saved under the claude config dir, which drop_saved deletes before its stream goes) and --settings (disableAllHooks, the deny list). --tools, --allowedTools and --disallowedTools take a variadic
# list, so the prompt always comes last, after a flag with a single value (--max-budget-usd). One run at a time: a kernel flock (python fcntl on
# fd 9) on brief_dir/run.lockf, released by the kernel when the run dies. Each stage has a wall-clock limit, ACE_BRIEF_STAGE_TIMEOUT seconds (600): TERM,
# then KILL after ACE_BRIEF_KILL_GRACE seconds (10); a stage also runs under its own perl alarm of both, so it dies when this script is killed.
# Config: $ACE_PLAYBOOK_CONFIG (else the default file) via `python -m ace_playbook.compile.brief conf`. $ACE_BRIEF_CLAUDE names the claude
# binary and $ACE_BRIEF_NOTIFIER the notifier (default terminal-notifier; tests inject fakes of both); $ACE_BRIEF_KEEP keeps the raw streams.
# stdout/stderr carry counts and one-line reasons, never mail content. A signal: the children get TERM, then KILL after the same grace.
# Controls added 2026-12-06: (a) the audit also refuses a run whose init event does not carry permissionMode "default" (drift name permission_mode; the field
# is unmeasured on a real stream: if the binary omits or renames it every run is refused, so check one kept stream after installing, ACE_BRIEF_KEEP=1);
# (b) BEFORE stage 1 (after the due check) `brief_allow` reads the allow rules of the user ($CLAUDE_CONFIG_DIR/settings.json, else ~/.claude/settings.json), of
# the project (.claude/settings.json and settings.local.json under $RUN/cwd) and of the managed file (the macOS path, plus $ACE_BRIEF_MANAGED_SETTINGS when it is
# set; $ACE_BRIEF_TEST_NO_REAL_MANAGED=1 is for TESTS only and drops the real path, only beside $ACE_BRIEF_CLAUDE) and refuses the run (exit 2) when an allow rule
# in those files could open a connector tool outside the lists; a relative $CLAUDE_CONFIG_DIR fails the check. The retry runs it again.
# It does NOT read the --settings file, managed-settings.d drop-ins, MDM/plist managed
# preferences, server-managed settings, the legacy per-project allowedTools in ~/.claude.json or plugin-provided settings (the list of sources is from
# documentation, not a measurement); (c) the operator-local deny list: <brief_dir>/denied_local.txt (optional, the strict list format) holds the operator's own
# connector names (an account-suffixed twin of a connector), which cannot be in the public repo. A file that is not a regular file (a symlink is not), is over
# 100000 bytes, does not parse, has no name or names an allowlisted tool refuses the run (exit 1, `local deny list`) before any model call; a good one is added
# to --disallowedTools and, in a generated copy of the checked-in settings ($RUN/stage1.settings.json, 0600, purged with the stream), to permissions.deny of
# stage 1 only, and is part of the deny list the allow check judges against. Names stay out of stdout, stderr and the notifier; (d) the init-line gate: while
# stage 1 runs, `brief init-gate` polls stage1.jsonl and at the first complete init line with drift prints `drift` and exits 4; only that pair makes this
# script send the stage TERM, then KILL after the grace, and the same `tools-audit` refuses the run (not a "stage 1 failed", not a timeout). It stops the stage within about the poll interval (0.15 s) after the gate has started (it starts through the python launcher) when claude prints a drifted init line; whether that is before the first model request on the real binary was not measured.
set -u -o pipefail
umask 077
[ "$#" -eq 0 ] || { [ "$#" -eq 1 ] && [ "$1" = "--force" ]; } || { echo "brief: usage: brief.sh [--force]" >&2; exit 2; }      # nothing else is accepted
HOOKS=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P) && REPO=$(dirname "$HOOKS") || exit 1
export ACE_PLAYBOOK_REPO="$REPO" PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"      # launchd/Hammerspoon start with a bare PATH
CLAUDE_BIN="${ACE_BRIEF_CLAUDE:-claude}"
PYB=(uv run --quiet --project "$REPO" python)
[ -n "${ACE_BRIEF_PY:-}" ] && read -r -a PYB <<<"$ACE_BRIEF_PY"
CHILD="" GW="" STOP_BY=""
source "$HOOKS/brief_lib.sh" || exit 1

BRIEF_DIR=$(b conf brief_dir) && M1=$(b conf brief_model) && M2=$(b conf brief_model_stage2) && BUDGET=$(b conf brief_max_budget_usd) || fail "config"
take_lock "$BRIEF_DIR"      # a live run holds it: this one exits 0 without a word
[ -x /usr/bin/perl ] || fail "no /usr/bin/perl"
limits
RUN="$BRIEF_DIR/run"
mkdir -p -m 700 "$RUN/cwd" || fail "cannot create the run directory"      # cwd: empty, no CLAUDE.md, the only directory claude sees
TOOLS=$(names "$HOOKS/brief_allowed_tools.txt") && DENIED=$(names "$HOOKS/brief_denied_tools.txt") &&
  [ -n "$TOOLS" ] && [ -n "$DENIED" ] || fail "empty or malformed tool allowlist or deny list"

streams() {   # $@ more files to remove. The failure line comes AFTER the rm: with a closed stderr, SIGPIPE ends the shell at that line
  local bad=0; drop_saved || bad=1
  rm -f "$RUN"/stage1.{jsonl,err,gate,gateout} "$RUN"/stage2.* "$RUN"/digest_raw.json "$RUN"/brief_raw.json "$RUN"/{rl,res}_*.json "$@"
  [ "$bad" -eq 0 ] || echo "brief: saved results could not be deleted" >&2
}
purge() { streams "$RUN"/stage1.*; }      # streams: what an attempt wrote; the retry keeps the generated settings and names list
purge      # raw mail that a killed run left behind goes first
cleanup() {   # the raw streams hold mail the exclusion list has not seen yet; a signal must not cut this short
  trap '' TERM INT HUP QUIT
  [ -n "${ACE_BRIEF_KEEP:-}" ] || purge
}
on_signal() {   # $1 the exit code; every child of this shell is stopped (one just started may not be in CHILD yet) and reaped, then cleanup runs
  trap '' TERM INT HUP QUIT      # first: a second signal must not cut the stop or the purge short
  STOP_BY=$((SECONDS + ${GRACE:-10}))      # the stop, and the deletion of saved results after it, share the grace
  [ -n "$CHILD" ] && kill "$CHILD" 2>/dev/null
  pkill -TERM -P $$ 2>/dev/null
  local i; for ((i = 0; i < ${GRACE:-10} * 5; i++)); do pgrep -P $$ > /dev/null 2>&1 || break; sleep 0.2 9>&-; done   # about GRACE s to end; no -q (procps)
  [ -n "$CHILD" ] && kill -KILL "$CHILD" 2>/dev/null      # a stage that ignores TERM must not hold the stop (and the purge) until its alarm
  pkill -KILL -P $$ 2>/dev/null
  wait 2>/dev/null
  trap - EXIT; cleanup; exit "$1"      # not left to the EXIT trap: a signal can land in it before cleanup's `trap`, and `exit` there ends the shell
}
trap cleanup EXIT
trap 'on_signal 143' TERM; trap 'on_signal 130' INT; trap 'on_signal 129' HUP; trap 'on_signal 131' QUIT

FORCE=""
[ "${1:-}" = "--force" ] && FORCE="--force"
py due $FORCE; rc=$?
[ "$rc" -eq 3 ] && exit 0
[ "$rc" -eq 0 ] || fail "due check failed"

# the operator-local deny list (optional): the connector names that are the operator's own and cannot be in the public repo. A file that cannot be
# trusted refuses the run (exit 1) before any model call; a good one is appended to --disallowedTools and, in a generated copy of the checked-in settings,
# to permissions.deny (stage 1 only; $RUN/stage1.settings.json is purged like every stage1.* file). No file: stage 1 is exactly as before.
LOCAL="$BRIEF_DIR/denied_local.txt"; S1SET="$REPO/hooks/brief-settings.json"; LOCALNAMES=""
if [ -e "$LOCAL" ] || [ -L "$LOCAL" ]; then
  py local-deny "$LOCAL" --allow "$HOOKS/brief_allowed_tools.txt" --deny "$HOOKS/brief_denied_tools.txt" --base "$S1SET" --out "$RUN/stage1.settings.json" \
    --out-list "$RUN/stage1.denied" > "$RUN/res_local.json" || fail "local deny list"
  read -r LOCALNAMES 2> /dev/null < "$RUN/stage1.denied" || fail "local deny list"      # stderr first: a failed open would print the path
  [ -z "$LOCALNAMES" ] || DENIED="$DENIED,$LOCALNAMES"
  S1SET="$RUN/stage1.settings.json"
fi

# the operator's own allow rules (user, project and managed settings) are read BEFORE any model call: one that could open a connector tool outside
# the lists refuses the run (exit 2). The summary (counts) goes to a run file, never to the terminal. Read again before the retry.
allow_gate() {
  allow_check > "$RUN/res_allow.json"; rc=$?
  [ "$rc" -ne 0 ] || return 0
  [ "$rc" -eq 4 ] || fail "allow check failed"      # 4 is the refusal; 2 would also be a usage error or uv's own failure
  notify "brief: user allow outside the brief lists, run refused"; py refusal "user allow outside the brief lists" > /dev/null 2>&1 || true
  echo "brief: user allow outside the brief lists, run refused" >&2; exit 2
}
allow_gate

# stage 1: tools on (scope + read-only allowlist + deny lists, no hooks), reads, emits the digest JSON. In the background so a signal can
# kill it: `exec` makes the subshell pid the claude pid (the alarm prefix execs too). A function: the connectors check may run it twice.
run_stage1() {
  [ -f "$S1SET" ] || fail "no stage 1 settings file"      # claude must never start without the deny list it was promised
  ( cd "$RUN/cwd" && exec "${ALARM[@]}" env -u ANTHROPIC_API_KEY -u CLAUDECODE "$CLAUDE_BIN" -p --model "$M1" --no-session-persistence \
      --permission-mode default --tools ToolSearch --allowedTools "$TOOLS" --disallowedTools "$DENIED" \
      --settings "$S1SET" --output-format stream-json --verbose --max-turns 12 --max-budget-usd "$BUDGET" \
      "$(cat "$REPO/hooks/brief_prompts/stage1.txt")" ) < /dev/null > "$RUN/stage1.jsonl" 2> "$RUN/stage1.err" &
  CHILD=$!; gate_stage "$CHILD" 9>&- & GW=$!      # the init-line gate stops a drifted stage at once (exit 2 below, through the same audit)
  wait_stage stage1; rc=$?
  wait "$GW" 2> /dev/null; GW=""      # the gate ends with the stage (its python exits when the stage is gone): its verdict, if any, is settled
  ledger_stage stage1 "$RUN/stage1.jsonl"      # one `stage1` ledger row per attempt (none for a stream without a result)
  if [ ! -e "$RUN/stage1.gate" ]; then      # a stage the gate stopped is neither a failure nor a timeout: the audit below refuses it
    [ "$rc" -ne 124 ] || fail "stage 1 timed out" row
    [ "$rc" -eq 0 ] || fail "stage 1 failed (exit $rc)"
  fi
  py tools-audit "$RUN/stage1.jsonl" --allow "$HOOKS/brief_allowed_tools.txt" > "$RUN/res_audit.json"; rc=$?      # a tool the allowlist does not name
  if [ "$rc" -ne 0 ]; then
    [ "$rc" -eq 2 ] || fail "tool audit failed"
    notify "brief: tool drift, run refused"
    echo "brief: tool drift, run refused" >&2; cat "$RUN/res_audit.json" >&2; exit 2      # the summary: counts and names of the checked-in lists
  fi
  [ ! -e "$RUN/stage1.gate" ] || fail "tool audit failed"      # the gate saw drift that the audit did not: never go on
}
run_stage1; conn_check; rc=$?      # the claude.ai connectors attach late (`pending`, or absent from the init list): not ready gets ONE retry, then a refusal
if [ "$rc" -eq 2 ]; then
  sleep "$RETRY_S" 9>&- & CHILD=$!; wait "$CHILD"; CHILD=""; streams; allow_gate; run_stage1; conn_check; rc=$?
fi
if [ "$rc" -ne 0 ]; then
  [ "$rc" -eq 2 ] || fail "connectors check failed"
  notify "brief: connectors pending, run refused"; py refusal "connectors pending" > /dev/null 2>&1 || true
  echo "brief: connectors pending, run refused" >&2; cat "$RUN/res_conn.json" >&2; exit 2      # the summary: slugs of the checked-in allowlist only
fi
py extract "$RUN/stage1.jsonl" --what text > "$RUN/digest_raw.json" || fail "stage 1 gave no result"
py digest-apply "$RUN/digest_raw.json" --out "$RUN/digest_clean.json" || fail "digest refused"

# stage 2: no tools, no MCP servers; sees only the cleaned digest
( cd "$RUN/cwd" && exec "${ALARM[@]}" env -u ANTHROPIC_API_KEY -u CLAUDECODE "$CLAUDE_BIN" -p --model "$M2" --no-session-persistence \
    --settings "$REPO/hooks/brief-settings.json" --tools "" --strict-mcp-config --output-format stream-json --verbose --max-turns 1 \
    --max-budget-usd "$BUDGET" --system-prompt "$(cat "$REPO/hooks/brief_prompts/stage2.txt")" ) \
    < "$RUN/digest_clean.json" > "$RUN/stage2.jsonl" 2> "$RUN/stage2.err" &
CHILD=$!; wait_stage stage2; rc=$?
ledger_stage stage2 "$RUN/stage2.jsonl"
[ "$rc" -ne 124 ] || fail "stage 2 timed out" row
[ "$rc" -eq 0 ] || fail "stage 2 failed (exit $rc)"
py extract "$RUN/stage2.jsonl" --what text > "$RUN/brief_raw.json" || fail "stage 2 gave no result"
py render "$RUN/brief_raw.json" > /dev/null || fail "brief refused"
py state-mark > "$RUN/state_n.txt" || fail "state file"
read -r N < "$RUN/state_n.txt"; rm -f "$RUN/state_n.txt"
echo "brief: ok, $N need you"
[ "$N" -gt 0 ] && notify "$N need you" "file://$BRIEF_DIR/brief.html"
exit 0
