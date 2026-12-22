# Helpers of hooks/brief.sh, sourced by it (functions only; docs/design/compiler.md 8.x "Brief (as built)"). The caller sets PYB (the python
# command), HOOKS, RUN (brief_dir/run), CHILD (the pid of the tracked background step, "" when none) and LOCALNAMES before it calls these.
fail() {   # $1 the reason (stderr, and a `refusal` ledger row, best effort and only a reason of the fixed set), $2 any: a stage timeout, which has its row
  echo "brief: $1" >&2; [ -n "${2:-}" ] || py refusal "$1" > /dev/null 2>&1 || true; exit 1      # py = run_bg: a TERM stops it at once
}
b() { "${PYB[@]}" -m ace_playbook.compile.brief "$@"; }      # only for `conf`, before the lock and the traps exist
run_bg() {   # every long step runs in the background and is waited for: a foreground child would defer a signal's trap until it ended
  "$@" &
  CHILD=$!; wait "$CHILD"; local rc=$?; CHILD=""; return "$rc"
}
py() { run_bg "${PYB[@]}" -m ace_playbook.compile.brief "$@"; }
conn() { run_bg "${PYB[@]}" -m ace_playbook.compile.brief_conn "$@"; }      # the connectors check: exit 0 ready, 2 not ready, 1 could not check
allow_check() { run_bg "${PYB[@]}" -m ace_playbook.compile.brief_allow --allow "$HOOKS/brief_allowed_tools.txt" --deny "$HOOKS/brief_denied_tools.txt" --cwd "$RUN/cwd" ${LOCALNAMES:+--local-names "$LOCALNAMES"}; }      # 0 ok, 4 refused, else could not check
conn_check() { conn "$RUN/stage1.jsonl" --allow "$HOOKS/brief_allowed_tools.txt" > "$RUN/res_conn.json"; }
ledger_stage() {   # $1 stage name, $2 its stream: one ledger row when the stream holds a result
  py extract "$2" --what rate_limit > "$RUN/rl_first.json" 2>/dev/null
  py extract "$2" --what rate_limit --last > "$RUN/rl_last.json" 2>/dev/null
  py extract "$2" --what result > "$RUN/res_$1.json" 2>/dev/null || return 0
  py ledger "$RUN/rl_first.json" "$RUN/rl_last.json" "$1" "$RUN/res_$1.json" || echo "brief: ledger row failed for $1" >&2
}
names() {   # $1 a list file -> `a,b,c`. A line is blank, a full-line `#` comment or ONE name of [A-Za-z0-9_][A-Za-z0-9_.-]*; a BOM, a leading `-`, a
  # `#` after a name, a space inside, a NUL anywhere or any other byte fails (rc 1), exactly as hooks/brief_guard.py reads the file.
  # LC_ALL=C: only ASCII blanks are blanks.
  iconv -f UTF-8 -t UTF-8 "$1" > /dev/null 2>&1 || return 1
  LC_ALL=C tr -d '\000' < "$1" | cmp -s - "$1" || return 1      # grep and awk stop at a NUL byte: refuse it
  if LC_ALL=C grep -a -q -v -E '^[[:space:]]*(#.*)?$|^[[:space:]]*[A-Za-z0-9_][A-Za-z0-9_.-]*[[:space:]]*$' "$1"; then return 1; fi
  LC_ALL=C grep -a -v -E '^[[:space:]]*(#|$)' "$1" | LC_ALL=C tr -d ' \t\r\013\014' | paste -sd, -
}
take_lock() {   # $1 brief_dir. One run at a time: a kernel flock(2) (taken with python's stdlib fcntl on the inherited fd 9: the lockf(1) and
  # flock(1) commands are each platform-specific, the syscall is not) lives on the open file description, so it is held by every process that
  # inherits fd 9 and released by the kernel when the last one dies, a SIGKILL included: no stale lock and no takeover; a live run is always
  # respected (exit 0). Only "somebody holds it" (EWOULDBLOCK) is that quiet exit; any other error of the lock step fails the run.
  mkdir -p -m 700 "$1" || fail "cannot create the brief directory"
  exec 9>> "$1/run.lockf" || fail "cannot open the lock file"
  "${ACE_PYTHON:-python3}" -I -c 'import fcntl,sys
try: fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError: sys.exit(75)' 2> /dev/null; local rc=$?      # stderr off: a failure is ONE line, `brief: lock`, never a traceback
  [ "$rc" -eq 0 ] && return 0
  [ "$rc" -eq 75 ] && exit 0
  fail "lock"
}
limits() {   # sets STAGE_T (the wall-clock limit of a stage) and GRACE (the wait between TERM and KILL), integers >= 1 in seconds, RETRY_S (the wait
  # before the one stage-1 retry, an integer >= 0, 15 by default) and ALARM
  # (a prefix that makes a stage die on its own alarm even when this script is gone: the lock fd 9 is inherited by the stage)
  STAGE_T="${ACE_BRIEF_STAGE_TIMEOUT:-600}" GRACE="${ACE_BRIEF_KILL_GRACE:-10}"
  [[ "$STAGE_T" =~ ^[0-9]{1,6}$ ]] && STAGE_T=$((10#$STAGE_T)) && [ "$STAGE_T" -ge 1 ] || STAGE_T=600
  [[ "$GRACE" =~ ^[0-9]{1,6}$ ]] && GRACE=$((10#$GRACE)) && [ "$GRACE" -ge 1 ] || GRACE=10
  RETRY_S="${ACE_BRIEF_RETRY_SLEEP:-15}"; [[ "$RETRY_S" =~ ^[0-9]{1,6}$ ]] && RETRY_S=$((10#$RETRY_S)) || RETRY_S=15
  ALARM=(/usr/bin/perl -e '$SIG{ALRM} = "DEFAULT"; alarm shift; exec @ARGV' "$((STAGE_T + GRACE))")      # a launcher may have left SIGALRM ignored
}
watch() {   # $1 pid, $2 seconds, $3 grace: TERM the pid when the time is up (and leave $RUN/timed_out), KILL it when it outlives the grace
  local i
  for ((i = 0; i < $2; i++)); do kill -0 "$1" 2> /dev/null || return 0; sleep 1; done
  kill -TERM "$1" 2> /dev/null || return 0
  : > "$RUN/timed_out"
  for ((i = 0; i < $3; i++)); do kill -0 "$1" 2> /dev/null || return 0; sleep 1; done
  kill -KILL "$1" 2> /dev/null
}
gate_stage() {   # $1 the stage 1 pid. Runs in the background (a subshell): the python init-gate reads $RUN/stage1.jsonl as it grows and, at the first complete
  # init line that is drift (the audit's rule: a tool outside the allowlist, or a permissionMode that is not default), prints `drift` and exits 4. ONLY
  # that pair makes THIS shell leave $RUN/stage1.gate, send the stage TERM and KILL after the grace (any other exit, 2 included, kills nothing). The TERM trap
  # comes first: a TERM to this subshell stops the python gate, so nothing outlives a signal. fd 9 is closed for the python: it never holds the run lock.
  local g="" i
  trap 'if [ -n "$g" ]; then kill "$g" 2> /dev/null; wait "$g" 2> /dev/null; fi; exit 0' TERM
  "${PYB[@]}" -m ace_playbook.compile.brief init-gate "$RUN/stage1.jsonl" --allow "$HOOKS/brief_allowed_tools.txt" --pid "$1" \
    --limit "$((STAGE_T + GRACE))" > "$RUN/stage1.gateout" 2> /dev/null 9>&- &
  g=$!
  wait "$g"; [ "$?" -eq 4 ] && [ "$(cat "$RUN/stage1.gateout" 2> /dev/null)" = drift ] || return 0
  echo drift > "$RUN/stage1.gate"
  kill -TERM "$1" 2> /dev/null || return 0
  for ((i = 0; i < GRACE; i++)); do kill -0 "$1" 2> /dev/null || return 0; sleep 1; done
  kill -KILL "$1" 2> /dev/null
}
wait_stage() {   # $1 stage name: wait for the background step in CHILD under the wall-clock watchdog; rc 124 and a ledger row on a timeout
  local rc wd
  rm -f "$RUN/timed_out"
  watch "$CHILD" "$STAGE_T" "$GRACE" 9>&- & wd=$!       # fd 9 closed: a lingering sleep must not hold the run lock
  wait "$CHILD" 2> /dev/null; rc=$?                    # bash reports a KILL or an alarm of the child on stderr: the exit code says it
  kill "$wd" 2> /dev/null; wait "$wd" 2> /dev/null
  CHILD=""
  [ -e "$RUN/timed_out" ] || return "$rc"
  rm -f "$RUN/timed_out"; py timeout-mark "$1" || true; return 124
}
drop_saved() {   # BEFORE a stage stream is deleted: delete the tool results claude saved for its sessions (under its config dir, outside $RUN). One
  local s left bad=0 end="${STOP_BY:-$((SECONDS + ${GRACE:-10}))}"      # alarm budget for both streams (GRACE; after a signal what is left of it, >= 1 s); 1 = not all done
  for s in "$RUN"/stage1.jsonl "$RUN"/stage2.jsonl; do
    [ -f "$s" ] && [ -s "$s" ] || continue      # nothing to read: python is not started
    left=$((end - SECONDS)); [ "$left" -ge 1 ] || left=1
    /usr/bin/perl -e '$SIG{ALRM} = "DEFAULT"; alarm shift; exec @ARGV' "$left" "${PYB[@]}" -m ace_playbook.compile.brief saved-results "$s" --delete > /dev/null 2>&1 9>&- &
    CHILD=$!; wait "$CHILD" 2> /dev/null || bad=1; CHILD=""
  done
  return "$bad"      # the caller says so AFTER it has removed the streams
}
notify() {   # $1 message, $2 optional page to open. $ACE_BRIEF_NOTIFIER names the notifier
  # (tests inject a fake; empty means unset, and the default terminal-notifier comes from the PATH)
  local n="${ACE_BRIEF_NOTIFIER:-terminal-notifier}"
  command -v "$n" > /dev/null 2>&1 || return 0
  "$n" -title "ACE brief" -message "$1" ${2:+-open "$2"} > /dev/null 2>&1 9>&- || true
}
