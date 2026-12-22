#!/usr/bin/env python3
"""A FAKE `claude -p` for the brief.sh tests. Stage 2 is the call that passes `--tools ""`; stage 1 is any other call.

Reads $ACE_FAKE_DIR: digest.json (the stage 1 answer), brief.json (the stage 2 answer); writes argv_<stage>.json, env_<stage>.json and
stdin_stage2.txt there so the test can see what the script passed. $ACE_FAKE_FAIL = stage1 | stage2 makes that stage exit 1 with an error
result; $ACE_FAKE_SLEEP sleeps first (and pid_<stage> records the pid; $ACE_FAKE_SLEEP_ONLY limits it to one stage); $ACE_FAKE_INIT_TOOLS
(comma separated) is the `tools` list of the init event; $ACE_FAKE_CALLS (a JSON list of names) adds a stage 1 tool_use block for each name;
$ACE_FAKE_IGNORE_TERM ignores SIGTERM; $ACE_FAKE_FENCE wraps the answer in a ```json fence. The stage 1 init event lists the three read
connectors as connected; $ACE_FAKE_MCP (a JSON list) replaces that `mcp_servers` list on every stage 1 call and $ACE_FAKE_MCP_FIRST on the FIRST
stage 1 call only; $ACE_FAKE_NO_CALLS drops the default Gmail tool_use block (on every stage 1 call; $ACE_FAKE_NO_CALLS_FIRST on the first
only); $ACE_FAKE_FAIL_SECOND = stage1 makes the second stage 1 call fail. `stage1_calls` in $ACE_FAKE_DIR counts the stage 1 calls.
$ACE_FAKE_CALLS_RESULT = error (any other value: ok) adds, after each $ACE_FAKE_CALLS block (ids c0, c1, ...),
a tool_result event for it (`is_error` true for error; without
the knob a $ACE_FAKE_CALLS block has no result); $ACE_FAKE_DEFAULT_ERROR makes the result of the default Gmail call `is_error: true`.
The init event carries `permissionMode` "default"; $ACE_FAKE_PERMISSION_MODE (JSON text, e.g. `"auto"` or `null`; the word `absent` leaves the
field out) replaces it on every call. $ACE_FAKE_NO_INIT prints no init event at all. $ACE_FAKE_INIT_TOOLS_SECOND replaces the init `tools` of
the SECOND stage 1 call. $ACE_FAKE_AFTER_INIT_SLEEP (seconds; stage 1 only) prints the init line, flushes, sleeps, and only then writes the
marker `reached_stage1_<n>` (n = the stage 1 call number; $ACE_FAKE_AFTER_INIT_SLEEP_FIRST replaces the seconds of the first call) in $ACE_FAKE_DIR and prints the rest of the stream: a test that expects the run
to be stopped at the init line asserts the marker is missing. A copy of the file given as `--settings` is kept as `settings_<stage>.json` (and its mode as
`settings_mode_<stage>`; the n-th stage 1 call's copy also as `settings_stage1_<n>.json`). A `--settings` file that does not exist is exit 1 before
anything is answered, as the real binary is believed to do (not measured). Every call's init event has a `session_id` of its own.
$ACE_FAKE_SAVED_RESULT (stage names, comma separated) makes a call of those stages save a fake tool result, before it prints anything, as
<config dir>/projects/<cwd with `-` for every other character>/<session id>/tool-results/fake-result.txt (0600; the config dir is
$CLAUDE_CONFIG_DIR, else $HOME/.claude), and write that path to `saved_<stage>_<n>` in $ACE_FAKE_DIR (n = the stage 1 call number, 0 for stage
2); $ACE_FAKE_SAVED_LOCKED makes that `tool-results` folder 0500, so the file cannot be deleted. $ACE_FAKE_SAVED_ON_TERM saves it not at the
start but 0.5 s after a SIGTERM, which this call then survives: it goes on with what it was doing (with $ACE_FAKE_AFTER_INIT_SLEEP, the rest of that sleep
and of the stream). Synthetic data only.
"""

import json
import os
import re
import signal
import sys
import time
import uuid
from pathlib import Path

argv = sys.argv[1:]
if os.environ.get("ACE_FAKE_IGNORE_TERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
stage = "stage2" if "--tools" in argv and argv[argv.index("--tools") + 1] == "" else "stage1"
root = Path(os.environ["ACE_FAKE_DIR"])
(root / f"argv_{stage}.json").write_text(json.dumps(argv))
(root / f"pid_{stage}").write_text(str(os.getpid()))
if "--settings" in argv:      # what the stage was given, kept for the test (the run purges its own copy)
    given = Path(argv[argv.index("--settings") + 1])
    if not given.is_file():
        print("Error: settings file not found", file=sys.stderr)
        sys.exit(1)
    (root / f"settings_{stage}.json").write_text(given.read_text())
    (root / f"settings_mode_{stage}").write_text(oct(given.stat().st_mode & 0o777))
if os.environ.get("ACE_FAKE_SLEEP_ONLY", stage) == stage:
    time.sleep(float(os.environ.get("ACE_FAKE_SLEEP", "0")))
(root / f"env_{stage}.json").write_text(json.dumps({"has_api_key": "ANTHROPIC_API_KEY" in os.environ, "has_claudecode": "CLAUDECODE" in os.environ,
                                                    "repo": os.environ.get("ACE_PLAYBOOK_REPO"), "cwd": os.getcwd()}))
nth = 0
if stage == "stage1":
    counter = root / "stage1_calls"
    nth = (int(counter.read_text()) if counter.exists() else 0) + 1
    counter.write_text(str(nth))
    if "--settings" in argv:
        (root / f"settings_stage1_{nth}.json").write_text(Path(argv[argv.index("--settings") + 1]).read_text())
stdin = sys.stdin.read() if stage == "stage2" else ""
if stage == "stage2":
    (root / "stdin_stage2.txt").write_text(stdin)
answer = (root / ("digest.json" if stage == "stage1" else "brief.json")).read_text()
if os.environ.get("ACE_FAKE_FENCE"):
    answer = "```json\n" + answer + "\n```"
window = {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.08 if stage == "stage1" else 0.09, "resetsAt": 1},
                                                  "seven_day": {"utilization": 0.01, "resetsAt": 2}}}
failing = os.environ.get("ACE_FAKE_FAIL") == stage or (os.environ.get("ACE_FAKE_FAIL_SECOND") == stage and nth == 2)
CONNECTED = [{"name": n, "status": "connected", "source": "claude.ai"} for n in ("claude.ai Gmail", "claude.ai Google Calendar", "claude.ai Linear")]
override = os.environ.get("ACE_FAKE_MCP_FIRST" if nth == 1 and "ACE_FAKE_MCP_FIRST" in os.environ else "ACE_FAKE_MCP")
servers = CONNECTED if override is None else json.loads(override)
mode_text = os.environ.get("ACE_FAKE_PERMISSION_MODE", '"default"')
init_tools = os.environ.get("ACE_FAKE_INIT_TOOLS_SECOND") if nth == 2 and "ACE_FAKE_INIT_TOOLS_SECOND" in os.environ else os.environ.get("ACE_FAKE_INIT_TOOLS", "")
session = str(uuid.uuid4())


def save_result():
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path(os.environ["HOME"]) / ".claude")
    folder = base / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()) / session / "tool-results"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = folder / "fake-result.txt"
    saved.write_text("FAKE-SAVED-RESULT")
    saved.chmod(0o600)
    (root / f"saved_{stage}_{nth}").write_text(str(saved))
    if os.environ.get("ACE_FAKE_SAVED_LOCKED"):
        folder.chmod(0o500)


def on_term(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)      # brief.sh may send it twice (by pid and by parent)
    time.sleep(0.5)
    save_result()


if stage in os.environ.get("ACE_FAKE_SAVED_RESULT", "").split(","):
    if os.environ.get("ACE_FAKE_SAVED_ON_TERM"):
        signal.signal(signal.SIGTERM, on_term)
    else:
        save_result()
init = {"type": "system", "subtype": "init", "session_id": session, "model": argv[argv.index("--model") + 1], "mcp_servers": servers if stage == "stage1" else [],
        "tools": [t for t in init_tools.split(",") if t], **({} if mode_text == "absent" else {"permissionMode": json.loads(mode_text)})}
events = [] if os.environ.get("ACE_FAKE_NO_INIT") else [init]
if stage == "stage1":
    if not (os.environ.get("ACE_FAKE_NO_CALLS") or (nth == 1 and os.environ.get("ACE_FAKE_NO_CALLS_FIRST"))):
        events += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "mcp__claude_ai_Gmail__search_threads",
                                                                  "input": {}}]}},
                   {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "FAKE-MAIL-BODY-IN-THE-STREAM",
                                                                   **({"is_error": True} if os.environ.get("ACE_FAKE_DEFAULT_ERROR") else {})}]}}]
    verdict = os.environ.get("ACE_FAKE_CALLS_RESULT")
    for i, n in enumerate(json.loads(os.environ.get("ACE_FAKE_CALLS", "[]"))):
        events.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"c{i}", "name": n, "input": {}}]}})
        if verdict:
            events.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"c{i}", "content": "FAKE-BODY",
                                                                    "is_error": verdict == "error"}]}})
events += [{"type": "rate_limit_event", "rate_limit_info": window},
           {"type": "result", "subtype": "error_during_execution" if failing else "success", "is_error": failing, "result": "" if failing else answer,
            "total_cost_usd": 0.2424 if stage == "stage1" else 0.012, "duration_ms": 1000, "num_turns": 3 if stage == "stage1" else 1,
            "usage": {"input_tokens": 5, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 200, "output_tokens": 50},
            "modelUsage": {argv[argv.index("--model") + 1]: {"costUSD": 0.01}}}]
after_key = "ACE_FAKE_AFTER_INIT_SLEEP_FIRST" if nth == 1 and "ACE_FAKE_AFTER_INIT_SLEEP_FIRST" in os.environ else "ACE_FAKE_AFTER_INIT_SLEEP"
after = float(os.environ.get(after_key, "0")) if stage == "stage1" else 0
if after and events and events[0] is init:
    print(json.dumps(init), flush=True)
    events = events[1:]
    time.sleep(after)
    (root / f"reached_stage1_{nth}").write_text("1")
elif after:
    time.sleep(after)
    (root / f"reached_stage1_{nth}").write_text("1")
print("\n".join(json.dumps(e) for e in events))
sys.exit(1 if failing else 0)
