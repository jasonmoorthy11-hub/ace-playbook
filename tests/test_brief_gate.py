"""Guard 3 of the brief: the init-line gate. While stage 1 runs, `brief init-gate` reads the stream as it grows; at the FIRST complete
`system/init` line it applies the audit's rule, and on drift hooks/brief.sh stops the stage (TERM, then KILL after the grace) and goes through
the existing refusal path. Assertions are on markers and exit codes, never on tight wall-clock times: the fake claude prints its init line,
sleeps, and only then writes `reached_stage1_<n>`; a stage that was stopped at the init line never reaches it."""

import json
import os
import subprocess
import sys
import threading
import time

import pytest

from ace_playbook.compile import brief, brief_audit as ba

from . import brief_support as bs
from .test_brief_sh import World, alive, free, raw_left, start, wait_for
from .test_statusline import ROOT

ALLOW = ROOT / "hooks" / "brief_allowed_tools.txt"
SEND = "mcp__claude_ai_Gmail__send_message"
GOOD = "ToolSearch,mcp__claude_ai_Gmail__search_threads"
SLOW = "30"             # seconds the fake sleeps after its init line: the gate must end the stage long before
FAST = {"ACE_BRIEF_KILL_GRACE": "2"}


def reached(w, n=1):
    return (w.fake / f"reached_stage1_{n}").exists()


def stopped_at_init(w, p, drift):
    """The run was refused through the existing path: exit 2, tool drift line and summary, the drift row, the notifier; stage 1 never went on."""
    assert p.returncode == 2 and p.stdout == "", (p.returncode, p.stdout, p.stderr)
    assert p.stderr.splitlines()[0] == "brief: tool drift, run refused" and json.loads(p.stderr.splitlines()[1])["drift"] == drift
    assert "stage 1 failed" not in p.stderr and "timed out" not in p.stderr and len(p.stderr.splitlines()) == 2
    rows = w.ledger()
    assert len(rows) == 1 and rows[0]["stage"] == "stage1" and rows[0]["drift"] == drift and "timeout" not in rows[0] and "refused" not in rows[0]
    assert not reached(w) and not alive(int((w.fake / "pid_stage1").read_text())) and not (w.fake / "argv_stage2.json").exists()
    assert (w.tmp / "notified").read_text().splitlines() == ["-title", "ACE brief", "-message", "brief: tool drift, run refused"]
    assert raw_left(w) == [] and free(w) and not (w.dir / "brief.html").exists()


def test_a_drifted_init_line_stops_the_stage_before_it_goes_on_and_the_run_is_refused_like_any_tool_drift(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=f"{GOOD},{SEND}", ACE_FAKE_AFTER_INIT_SLEEP=SLOW, **FAST)
    stopped_at_init(w, p, [SEND])


def test_a_clean_init_line_lets_the_stage_run_to_its_end_as_before(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=GOOD, ACE_FAKE_AFTER_INIT_SLEEP="1")
    assert (p.returncode, p.stderr) == (0, "") and reached(w) and (w.dir / "brief.html").exists() and len(w.ledger()) == 2
    assert not any("drift" in r for r in w.ledger()) and raw_left(w) == [] and free(w)


@pytest.mark.parametrize("mode", ['"auto"', '"bypassPermissions"', "null", "absent", '["default"]'])
def test_a_permission_mode_other_than_default_in_the_init_line_stops_the_stage(tmp_path, mode):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=GOOD, ACE_FAKE_PERMISSION_MODE=mode, ACE_FAKE_AFTER_INIT_SLEEP=SLOW, **FAST)
    stopped_at_init(w, p, ["permission_mode"])


def test_a_stage_that_ignores_term_is_killed_after_the_grace_and_the_run_is_still_refused(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=f"{GOOD},{SEND}", ACE_FAKE_AFTER_INIT_SLEEP=SLOW, ACE_FAKE_IGNORE_TERM="1", ACE_BRIEF_KILL_GRACE="1")
    stopped_at_init(w, p, [SEND])


def test_a_stage_without_an_init_line_is_left_alone_and_the_old_path_runs(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_NO_INIT="1", ACE_FAKE_AFTER_INIT_SLEEP="2")
    assert reached(w) and (p.returncode, p.stdout) == (1, "") and p.stderr.splitlines()[-1] == "brief: tool audit failed"      # the audit has no init to read
    assert [r.get("refused") for r in w.ledger() if "refused" in r] == ["tool audit failed"] and not any("drift" in r for r in w.ledger())


def test_a_tool_that_attaches_after_the_init_line_is_still_caught_by_the_audit_after_the_stage(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=GOOD, ACE_FAKE_CALLS=json.dumps(["Bash"]), ACE_FAKE_AFTER_INIT_SLEEP="1")
    assert p.returncode == 2 and reached(w) and p.stderr.splitlines()[0] == "brief: tool drift, run refused" and '"drift": ["Bash"]' in p.stderr


def test_the_gate_runs_again_on_the_retry_after_connectors_pending(tmp_path):
    w = World(tmp_path)
    pending = json.dumps([{"name": "claude.ai Gmail", "status": "pending"}])
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=GOOD, ACE_FAKE_INIT_TOOLS_SECOND=f"{GOOD},{SEND}", ACE_FAKE_MCP_FIRST=pending, ACE_BRIEF_RETRY_SLEEP="0", ACE_FAKE_NO_CALLS_FIRST="1",
              ACE_FAKE_AFTER_INIT_SLEEP_FIRST="1", ACE_FAKE_AFTER_INIT_SLEEP=SLOW, **FAST)
    assert (w.fake / "stage1_calls").read_text() == "2" and reached(w, 1) and not reached(w, 2)
    assert p.returncode == 2 and p.stderr.splitlines()[0] == "brief: tool drift, run refused" and json.loads(p.stderr.splitlines()[1])["drift"] == [SEND]
    assert [r["stage"] for r in w.ledger()] == ["stage1", "stage1"] and w.ledger()[1]["drift"] == [SEND] and "stage 1 failed" not in p.stderr
    assert raw_left(w) == [] and free(w) and not alive(int((w.fake / "pid_stage1").read_text()))


def eventually(check, seconds=15):
    """True once `check()` is true, polled for up to `seconds` (the machine may be under load)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return check()


def gate_pids(w):
    """The pids of the python init-gate processes of this world (its command line holds the world's own stream path)."""
    out = subprocess.run(["pgrep", "-f", f"init-gate {w.dir}/run/stage1.jsonl"], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


@pytest.mark.parametrize("env", [{"ACE_FAKE_SLEEP": "30"}, {"ACE_FAKE_INIT_TOOLS": f"{GOOD},{SEND}", "ACE_FAKE_AFTER_INIT_SLEEP": "30",
                                                           "ACE_FAKE_IGNORE_TERM": "1", "ACE_BRIEF_KILL_GRACE": "6"}])
def test_a_term_to_the_script_while_the_gate_is_polling_or_waiting_out_the_grace_leaves_no_child_and_purges(tmp_path, env):
    """First case: claude prints nothing yet, the gate polls for an init line. Second: the gate found drift, sent TERM, and is waiting the grace out."""
    w = World(tmp_path)
    proc = start(w, **env)
    pid = int(wait_for(w.fake / "pid_stage1"))
    if "ACE_FAKE_IGNORE_TERM" in env:
        wait_for(w.dir / "run" / "stage1.gate")                              # the drift marker: the gate has decided and sent TERM, the stage ignores it
    else:
        for _ in range(300):                                                  # no init line yet: the python gate is up and polling
            if gate_pids(w) or not alive(pid):
                break
            time.sleep(0.1)
        assert gate_pids(w)
    assert alive(pid) and not free(w)
    gates = gate_pids(w)
    proc.send_signal(15)
    proc.communicate(timeout=60)
    assert proc.returncode == 143 and eventually(lambda: not alive(pid) and not any(alive(g) for g in gates) and gate_pids(w) == [])
    assert raw_left(w) == [] and free(w) and not (w.dir / "brief.html").exists()


def test_a_wedged_stage_with_no_init_ends_the_gate_with_the_stage_not_before(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", ACE_FAKE_SLEEP="30", ACE_BRIEF_STAGE_TIMEOUT="2", ACE_BRIEF_KILL_GRACE="1")
    assert (p.returncode, p.stderr) == (1, "brief: stage 1 timed out\n") and [(r.get("stage"), r.get("timeout")) for r in w.ledger()] == [("stage1", "stage1")]
    assert gate_pids(w) == [] and raw_left(w) == [] and free(w)


# ------------------------------------------------------------------ the python decision (`brief init-gate`), no shell
def gate(tmp_path, monkeypatch, text, pid=None, limit="30", write=None):
    monkeypatch.setenv("ACE_PLAYBOOK_CONFIG", str(bs.config(tmp_path)))
    stream = tmp_path / "s.jsonl"
    stream.write_text(text)
    if pid is None:
        done = subprocess.Popen([sys.executable, "-c", "pass"])
        done.wait()
        pid = done.pid                                                          # a process that has ended
    if write:
        threading.Timer(0.5, write, args=(stream,)).start()
    return brief.main(["init-gate", str(stream), "--allow", str(ALLOW), "--pid", str(pid), "--limit", limit])


def init(tools=("ToolSearch",), **kw):
    return json.dumps({"type": "system", "subtype": "init", "tools": list(tools), "permissionMode": "default", **kw})


def test_the_first_complete_init_line_is_judged_with_the_audits_rule(tmp_path, monkeypatch):
    assert gate(tmp_path, monkeypatch, init() + "\n") == 0
    assert gate(tmp_path, monkeypatch, init(["ToolSearch", SEND]) + "\n") == 4
    assert gate(tmp_path, monkeypatch, init(permissionMode="auto") + "\n") == 4
    assert gate(tmp_path, monkeypatch, "junk\n" + json.dumps({"type": "system", "subtype": "hook"}) + "\n" + init(["Bash"]) + "\n") == 4


def test_only_the_first_init_line_decides_and_later_lines_are_not_read(tmp_path, monkeypatch):
    assert gate(tmp_path, monkeypatch, init() + "\n" + init(["Bash"]) + "\nnot json\n") == 0               # the post-hoc audit reads the rest


def test_the_gate_uses_the_audit_and_not_a_second_copy_of_the_rule():
    import inspect
    src = inspect.getsource(brief.cmd_init_gate) + inspect.getsource(ba.first_init_line)
    assert "audit_bytes" in src and "BUILTINS" not in src and "permissionMode" not in src


def test_a_partial_last_line_is_not_parsed(tmp_path, monkeypatch):
    assert gate(tmp_path, monkeypatch, init(["Bash"])) == 3                    # no newline yet and the stage is gone: give up, never judge it
    assert gate(tmp_path, monkeypatch, init(["Bash"]), write=lambda p: p.write_text(init(["Bash"]) + "\n"), pid=live(2)) == 4


LIVE = []


def live(seconds):
    """The pid of a process that stays alive for `seconds` (killed by the autouse fixture at the end of the test)."""
    LIVE.append(subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"]))
    return LIVE[-1].pid


@pytest.fixture(autouse=True)
def _no_live_helpers_left():
    yield
    while LIVE:
        p = LIVE.pop()
        p.kill()
        p.wait()


def test_no_init_line_and_the_stage_gone_gives_up_with_exit_3_and_never_kills(tmp_path, monkeypatch):
    assert gate(tmp_path, monkeypatch, "") == 3
    assert gate(tmp_path, monkeypatch, "not json\n" + json.dumps({"type": "assistant"}) + "\n") == 3


def test_an_init_line_written_just_before_the_stage_ends_is_still_judged(tmp_path, monkeypatch):
    assert gate(tmp_path, monkeypatch, init(["Bash"]) + "\n") == 4             # the stage is already gone when the gate looks


def test_an_init_event_without_a_tools_list_cannot_be_judged_so_the_gate_does_not_kill(tmp_path, monkeypatch):
    assert gate(tmp_path, monkeypatch, json.dumps({"type": "system", "subtype": "init"}) + "\n") == 1


def test_a_missing_stream_file_is_waited_for_then_given_up(tmp_path, monkeypatch):
    monkeypatch.setenv("ACE_PLAYBOOK_CONFIG", str(bs.config(tmp_path)))
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    assert brief.main(["init-gate", str(tmp_path / "nothing.jsonl"), "--allow", str(ALLOW), "--pid", str(done.pid), "--limit", "30"]) == 3


def test_the_gate_gives_up_after_its_time_limit_and_polls_instead_of_spinning(tmp_path, monkeypatch):
    calls = []
    real = time.sleep
    monkeypatch.setattr(brief.time, "sleep", lambda s: (calls.append(s), real(min(s, 0.01)))[1])
    pid = live(5)
    assert gate(tmp_path, monkeypatch, "", pid=pid, limit="1") == 3
    assert calls and all(0.1 <= c <= 0.2 for c in calls)


def test_the_gate_ends_when_its_parent_is_gone(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(brief.os, "getppid", lambda: (asked.append(1), 100 if len(asked) == 1 else 1)[1])      # the parent changes after the first look
    began = time.monotonic()
    assert gate(tmp_path, monkeypatch, "", pid=live(25), limit="60") == 3 and time.monotonic() - began < 15      # not 25 s, not 60 s


def test_a_drift_is_exit_4_with_the_word_drift_on_stdout_and_every_other_outcome_prints_nothing(tmp_path, monkeypatch, capsys):
    assert gate(tmp_path, monkeypatch, init(["Bash"]) + "\n") == 4 and tuple(capsys.readouterr()) == ("drift\n", "")
    assert gate(tmp_path, monkeypatch, init() + "\n") == 0 and tuple(capsys.readouterr()) == ("", "")
    assert gate(tmp_path, monkeypatch, "") == 3 and tuple(capsys.readouterr()) == ("", "")
    assert gate(tmp_path, monkeypatch, json.dumps({"type": "system", "subtype": "init"}) + "\n") == 1 and capsys.readouterr().out == ""


def test_a_stream_of_2000000_bytes_with_no_init_line_gives_up_with_exit_3_before_the_limit_though_the_stage_lives(tmp_path, monkeypatch):
    junk = ("x" * 999 + "\n") * 2100
    assert len(junk) > 2_000_000
    began = time.monotonic()
    assert gate(tmp_path, monkeypatch, junk, pid=live(60), limit="40") == 3 and time.monotonic() - began < 20            # the 2 MB cap, not the 40 s limit


# ------------------------------------------------------------------ the bash side, with a shim in place of the python gate (ACE_BRIEF_PY)
def gate_shim(w, body):
    """An ACE_BRIEF_PY wrapper: for the init-gate verb it runs `body` (bash; $S is the stream path), for any other verb the real thing."""
    script = w.tmp / "gateshim"
    script.write_text('#!/bin/bash\nif [[ " $* " == *" init-gate "* ]]; then\n  for a in "$@"; do case "$a" in *stage1.jsonl) S="$a";; esac; done\n'
                      f'{body}\nfi\nexec uv run --quiet --project "{ROOT}" python "$@"\n')
    script.chmod(0o755)
    return str(script)


WAIT_INIT = 'until [ -s "$S" ] && grep -q init "$S"; do sleep 0.1; done\n'


@pytest.mark.parametrize("body", ["exit 2", "exit 4", "echo drift; exit 3", "echo drift; exit 2", "echo drift; exit 1", "echo drifting; exit 4", "echo DRIFT; exit 4", "exit 1"])
def test_a_gate_that_does_not_say_drift_with_the_drift_code_kills_nothing(tmp_path, body):
    """m1: exit 2 is what argparse, a schema error or the launcher produce; none of them may stop a clean stage."""
    w = World(tmp_path)
    p = w.run("--force", ACE_BRIEF_PY=gate_shim(w, WAIT_INIT + body), ACE_FAKE_INIT_TOOLS=GOOD, ACE_FAKE_AFTER_INIT_SLEEP="2")
    assert (p.returncode, p.stderr) == (0, "") and reached(w) and not (w.dir / "run" / "stage1.gate").exists() and (w.dir / "brief.html").exists()


def test_a_gate_that_says_drift_on_a_stream_the_audit_finds_clean_stops_the_stage_and_never_goes_on(tmp_path):
    """I5: the marker with a clean audit is `tool audit failed` (exit 1), not a run that continues."""
    w = World(tmp_path)
    p = w.run("--force", ACE_BRIEF_PY=gate_shim(w, WAIT_INIT + "echo drift; exit 4"), ACE_FAKE_INIT_TOOLS=GOOD, ACE_FAKE_AFTER_INIT_SLEEP=SLOW, **FAST)
    assert p.returncode == 1 and p.stderr.splitlines()[-1] == "brief: tool audit failed" and not reached(w) and not (w.fake / "argv_stage2.json").exists()
    assert [r.get("refused") for r in w.ledger() if "refused" in r] == ["tool audit failed"] and not (w.dir / "brief.html").exists() and free(w)
    assert not alive(int((w.fake / "pid_stage1").read_text())) and raw_left(w) == []


def test_a_term_to_the_script_stops_the_gate_process_through_the_subshells_own_trap(tmp_path):
    """I6a: the python gate would end by itself within a poll once its parent is gone; this one (a sleeping shim) would not."""
    w = World(tmp_path)
    pidfile = w.tmp / "gate.pid"
    proc = start(w, ACE_BRIEF_PY=gate_shim(w, f'echo $$ > "{pidfile}"; exec sleep 60'), ACE_FAKE_SLEEP="30")
    gate_pid = int(wait_for(pidfile))
    try:
        assert alive(gate_pid)
        proc.send_signal(15)
        proc.communicate(timeout=60)
        assert proc.returncode == 143 and eventually(lambda: not alive(gate_pid)) and raw_left(w) == [] and free(w)
    finally:
        if alive(gate_pid):
            os.kill(gate_pid, 9)


def test_the_gate_and_its_python_do_not_hold_the_run_lock(tmp_path):
    """I6b: kill the script and the stage; a gate that inherited fd 9 would keep the lock."""
    w = World(tmp_path)
    pidfile = w.tmp / "gate.pid"
    proc = start(w, ACE_BRIEF_PY=gate_shim(w, f'echo $$ > "{pidfile}"; exec sleep 60'), ACE_FAKE_SLEEP="60")
    gate_pid, stage_pid = int(wait_for(pidfile)), int(wait_for(w.fake / "pid_stage1"))
    try:
        assert not free(w)
        proc.kill()
        proc.wait(timeout=30)                                                       # not communicate(): the orphans still hold its pipes
        os.kill(stage_pid, 9)
        assert eventually(lambda: free(w)) and alive(gate_pid)                       # the lock is gone while the gate lives on
    finally:
        for pid in (gate_pid, stage_pid):
            if alive(pid):
                os.kill(pid, 9)
        proc.stdout.close()
        proc.stderr.close()


@pytest.mark.parametrize("tools", [[{"name": "Bash"}], [["mcp__x__y"]], [None, "ToolSearch"]])
def test_the_gate_stops_on_an_init_tools_entry_that_is_not_a_string(tmp_path, monkeypatch, tools):
    assert gate(tmp_path, monkeypatch, init(tools) + "\n") == 4
