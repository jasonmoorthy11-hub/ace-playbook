"""The operator-local deny list `<brief_dir>/denied_local.txt`: names of connector servers or tools that are the operator's own (an account-suffixed
twin of a connector) and so cannot be in the public repo. Stage 1 gets the union in `--disallowedTools` AND in a generated settings file
(`run/stage1.settings.json`); the allow check judges against the union; a file that cannot be trusted refuses the run before any model call.
The names below are fakes."""

import json
import os
import stat

import pytest

from ace_playbook.compile import brief, brief_allow as bal, brief_audit as ba

from . import brief_support as bs
from .test_brief_conn import calls_of, pending
from .test_brief_sh import World, after_step, alive, free, raw_left, start, wait_for
from .test_statusline import ROOT

ALLOW = ROOT / "hooks" / "brief_allowed_tools.txt"
DENY = ROOT / "hooks" / "brief_denied_tools.txt"
SETTINGS = ROOT / "hooks" / "brief-settings.json"
TWIN = "mcp__claude_ai_Google_Drive_FAKEACCT"           # fake: no digit, so the scrub scan stays quiet
LOCAL_TOOL = "mcp__plugin_fake_local_server__a_tool"


def names_of(path):
    return [ln for ln in path.read_text().split("\n") if ln and not ln.startswith("#")]


# ------------------------------------------------------------------ read_local_deny: what can be trusted
def local(tmp_path, body, name="denied_local.txt"):
    path = tmp_path / name
    path.write_bytes(body if isinstance(body, bytes) else body.encode())
    return path


def test_a_good_file_gives_its_names_in_order_without_repeats(tmp_path):
    f = local(tmp_path, f"# mine\n\n{TWIN}\n{LOCAL_TOOL}\n{TWIN}\n  \n")
    assert bal.read_local_deny(f, ba.allowed_names(ALLOW)) == [TWIN, LOCAL_TOOL]


@pytest.mark.parametrize("what", ["symlink", "directory", "fifo", "oversized", "malformed_comment", "malformed_space", "malformed_nul", "bom", "empty",
                                  "only_comments", "allowlisted_tool", "allowlisted_server", "toolsearch"])
def test_a_file_that_cannot_be_trusted_is_refused(tmp_path, what):
    allowed = ba.allowed_names(ALLOW)
    real = local(tmp_path, f"{TWIN}\n", "real.txt")
    f = tmp_path / "denied_local.txt"
    if what == "symlink":
        f.symlink_to(real)
    elif what == "directory":
        f.mkdir()
    elif what == "fifo":
        os.mkfifo(f)
    elif what == "oversized":
        f.write_text(f"{TWIN}\n# " + "x" * 100_000 + "\n")
    else:
        f.write_bytes({"malformed_comment": f"{TWIN} # note\n".encode(), "malformed_space": b"mcp__a b\n", "malformed_nul": f"{TWIN}\n\0".encode(),
                       "bom": b"\xef\xbb\xbf" + TWIN.encode() + b"\n", "empty": b"", "only_comments": b"# a\n\n",
                       "allowlisted_tool": f"{TWIN}\nmcp__claude_ai_Gmail__search_threads\n".encode(),
                       "allowlisted_server": b"mcp__claude_ai_Gmail\n", "toolsearch": b"ToolSearch\n"}[what])
    with pytest.raises((ValueError, OSError)):
        bal.read_local_deny(f, allowed)


def test_a_file_at_the_size_limit_is_read(tmp_path):
    f = local(tmp_path, b"#" + b"x" * (100_000 - len(TWIN) - 3) + b"\n" + TWIN.encode() + b"\n")
    assert f.stat().st_size == 100_000 and bal.read_local_deny(f, ba.allowed_names(ALLOW)) == [TWIN]


@pytest.mark.parametrize("name", ["Bash", "claude_ai_Gmail", "mcp_x__a_tool", "MCP__x", "mcp__", "mcp____a_tool", "mcp__x__"])
def test_a_name_that_is_not_an_mcp_server_or_a_tool_of_one_refuses_the_whole_file(tmp_path, name):
    with pytest.raises(ValueError):
        bal.read_local_deny(local(tmp_path, f"{TWIN}\n{name}\n"), ba.allowed_names(ALLOW))


def test_a_server_name_and_a_tool_name_with_a_double_underscore_of_its_own_are_accepted(tmp_path):
    names = [TWIN, LOCAL_TOOL, "mcp__x__a__b"]
    assert bal.read_local_deny(local(tmp_path, "\n".join(names) + "\n"), ba.allowed_names(ALLOW)) == names


# ------------------------------------------------------------------ the verb: the generated settings file
def verb(tmp_path, monkeypatch, capsys, body, base=SETTINGS):
    monkeypatch.setenv("ACE_PLAYBOOK_CONFIG", str(bs.config(tmp_path)))
    src, out, lst = local(tmp_path, body), tmp_path / "gen.json", tmp_path / "gen.list"
    code = brief.main(["local-deny", str(src), "--allow", str(ALLOW), "--deny", str(DENY), "--base", str(base), "--out", str(out), "--out-list", str(lst)])
    cap = capsys.readouterr()
    return code, cap.out, cap.err, out, lst


def test_the_generated_settings_are_the_checked_in_file_plus_the_local_names_and_nothing_else(tmp_path, monkeypatch, capsys):
    code, out, err, gen, lst = verb(tmp_path, monkeypatch, capsys, f"{TWIN}\n{LOCAL_TOOL}\nmcp__claude_ai_Slack\n")
    base, made = json.loads(SETTINGS.read_text()), json.loads(gen.read_text())
    assert code == 0 and err == "" and stat.S_IMODE(os.stat(gen).st_mode) == 0o600 and stat.S_IMODE(os.stat(lst).st_mode) == 0o600
    assert made["permissions"]["deny"] == base["permissions"]["deny"] + [TWIN, LOCAL_TOOL]            # the name the repo already denies is not repeated
    assert {k: v for k, v in made.items() if k != "permissions"} == {k: v for k, v in base.items() if k != "permissions"}
    assert {k: v for k, v in made["permissions"].items() if k != "deny"} == {k: v for k, v in base["permissions"].items() if k != "deny"}
    assert lst.read_text() == f"{TWIN},{LOCAL_TOOL}\n"
    assert json.loads(out) == {"local": 3, "added": 2} and TWIN not in out + err and LOCAL_TOOL not in out + err         # counts only


def test_a_local_file_that_is_all_repeats_adds_nothing_and_still_writes_both_files(tmp_path, monkeypatch, capsys):
    code, out, err, gen, lst = verb(tmp_path, monkeypatch, capsys, "mcp__claude_ai_Slack\n")
    assert code == 0 and json.loads(gen.read_text()) == json.loads(SETTINGS.read_text()) and lst.read_text() == "\n"


def test_the_verb_refuses_what_read_local_deny_refuses_and_prints_no_name(tmp_path, monkeypatch, capsys):
    code, out, err, gen, lst = verb(tmp_path, monkeypatch, capsys, "mcp__claude_ai_Gmail__search_threads\n")
    assert code == 1 and out == "" and err.startswith("brief: ") and "Gmail" not in err and not gen.exists() and not lst.exists()


# ------------------------------------------------------------------ hooks/brief.sh
def put_local(w, body, kind="file"):
    w.dir.mkdir(parents=True, exist_ok=True)
    path = w.dir / "denied_local.txt"
    if kind == "file":
        path.write_text(body)
    elif kind == "symlink":
        (w.tmp / "target.txt").write_text(body)
        path.symlink_to(w.tmp / "target.txt")
    elif kind == "dangling":
        path.symlink_to(w.tmp / "nowhere.txt")
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    return path


def flag(argv, name):
    return argv[argv.index(name) + 1]


def repo_denied():
    return ",".join(names_of(DENY))


def test_without_a_local_file_stage_one_gets_the_checked_in_settings_and_list_exactly_as_before(tmp_path):
    w = World(tmp_path)
    assert w.run("--force").returncode == 0
    one, two = w.seen("argv_stage1.json"), w.seen("argv_stage2.json")
    assert flag(one, "--settings") == str(SETTINGS) and flag(two, "--settings") == str(SETTINGS) and flag(one, "--disallowedTools") == repo_denied()
    assert json.loads((w.fake / "settings_stage1.json").read_text()) == json.loads(SETTINGS.read_text())


def test_a_local_name_goes_to_the_disallowed_flag_and_to_a_private_generated_settings_file_and_stage_two_is_unchanged(tmp_path):
    w = World(tmp_path)
    put_local(w, f"# my own account's Drive\n{TWIN}\n")
    p = w.run("--force")
    assert (p.returncode, p.stderr) == (0, "") and TWIN not in p.stdout
    one, two = w.seen("argv_stage1.json"), w.seen("argv_stage2.json")
    assert flag(one, "--disallowedTools") == repo_denied() + "," + TWIN
    assert flag(one, "--settings") == str(w.dir / "run" / "stage1.settings.json") and flag(two, "--settings") == str(SETTINGS)
    base, made = json.loads(SETTINGS.read_text()), json.loads((w.fake / "settings_stage1.json").read_text())
    assert made["permissions"]["deny"] == base["permissions"]["deny"] + [TWIN] and made["disableAllHooks"] is True
    assert {k: v for k, v in made.items() if k != "permissions"} == {k: v for k, v in base.items() if k != "permissions"}
    assert (w.fake / "settings_mode_stage1").read_text() == "0o600"
    assert flag(two, "--tools") == "" and "--disallowedTools" not in two


def test_the_generated_settings_file_is_purged_after_a_normal_run_and_a_stale_one_goes_at_the_start(tmp_path):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n")
    (w.dir / "run").mkdir(parents=True)
    (w.dir / "run" / "stage1.settings.json").write_text("STALE")
    assert w.run("--force").returncode == 0
    assert not (w.dir / "run" / "stage1.settings.json").exists() and raw_left(w) == []
    assert w.run("--force", ACE_BRIEF_KEEP="1").returncode == 0 and (w.dir / "run" / "stage1.settings.json").exists()      # kept only on request


def test_the_generated_settings_file_is_purged_after_a_term(tmp_path):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n")
    proc = start(w, ACE_FAKE_SLEEP="30")
    pid = int(wait_for(w.fake / "pid_stage1"))
    assert (w.dir / "run" / "stage1.settings.json").exists() and alive(pid)
    proc.send_signal(15)
    proc.communicate(timeout=60)
    assert proc.returncode == 143 and not (w.dir / "run" / "stage1.settings.json").exists() and raw_left(w) == [] and free(w)


def test_a_user_level_server_wide_allow_of_the_local_server_passes_the_allow_check_only_with_the_local_file(tmp_path):
    w = World(tmp_path)
    (w.tmp / "home" / ".claude").mkdir(parents=True)
    (w.tmp / "home" / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": [TWIN, f"{TWIN}__*"]}}))
    p = w.run("--force")
    assert (p.returncode, p.stderr) == (2, "brief: user allow outside the brief lists, run refused\n") and not (w.fake / "argv_stage1.json").exists()
    put_local(w, f"{TWIN}\n")
    p = w.run("--force")
    assert (p.returncode, p.stderr) == (0, "") and (w.dir / "brief.html").exists()
    (w.tmp / "home" / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": [f"{TWIN}*"]}}))
    assert w.run("--force").returncode == 2                                                                       # the prefix form is never covered


@pytest.mark.parametrize("kind", ["symlink", "dangling", "directory", "fifo", "oversized", "malformed", "empty", "comments", "allowlisted", "server_of_allowlisted"])
def test_a_local_file_that_cannot_be_trusted_refuses_the_run_before_the_fake_claude_is_ever_started(tmp_path, kind):
    w = World(tmp_path)
    body = {"oversized": f"{TWIN}\n# " + "x" * 100_000 + "\n", "malformed": f"{TWIN} # no\n", "empty": "", "comments": "# a\n",
            "allowlisted": f"{TWIN}\nmcp__claude_ai_Gmail__get_thread\n", "server_of_allowlisted": "mcp__claude_ai_Linear\n"}.get(kind, f"{TWIN}\n")
    put_local(w, body, kind if kind in ("symlink", "dangling", "directory", "fifo") else "file")
    p = w.run("--force")
    assert p.returncode == 1 and p.stdout == "" and p.stderr.splitlines()[-1] == "brief: local deny list"
    assert TWIN not in p.stderr and "Gmail" not in p.stderr and "Linear" not in p.stderr
    assert not any((w.fake / n).exists() for n in ("argv_stage1.json", "argv_stage2.json", "pid_stage1", "stage1_calls"))      # the fake was never run
    assert [(r["stage"], r["refused"]) for r in w.ledger()] == [("run", "local deny list")] and raw_left(w) == [] and free(w)


def test_local_names_never_reach_the_terminal_or_the_notifier_but_the_private_ledger_may_hold_an_init_name(tmp_path):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n{LOCAL_TOOL}\n")
    p = w.run("--force", ACE_FAKE_INIT_TOOLS=f"ToolSearch,mcp__claude_ai_Gmail__search_threads,{LOCAL_TOOL}")
    assert p.returncode == 2 and p.stderr.splitlines()[0] == "brief: tool drift, run refused"
    assert json.loads(p.stderr.splitlines()[1]) == {"init": 3, "drift": ["unknown"], "unknown": 1}
    for text in (p.stdout, p.stderr, (w.tmp / "notified").read_text()):
        assert TWIN not in text and LOCAL_TOOL not in text and "FAKEACCT" not in text and "fake_local" not in text
    assert w.ledger()[-1]["drift"] == [LOCAL_TOOL]                                                                  # as an init name does today


def test_the_check_comes_after_the_due_check_so_a_bad_local_file_costs_a_quiet_wake_nothing(tmp_path):
    w = World(tmp_path)
    assert w.run("--force").returncode == 0
    put_local(w, "", "file")
    p = w.run()                                                                                                     # inside the dedupe window
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")


def test_the_two_new_reasons_are_in_the_fixed_set_and_the_script_uses_both_controls():
    assert "local deny list" in ba.REASONS
    text = (ROOT / "hooks" / "brief.sh").read_text()
    assert '--settings "$S1SET"' in text and "denied_local.txt" in text and 'fail "local deny list"' in text


# ------------------------------------------------------------------ the connectors retry, and the files the first attempt made
RETRY = {"ACE_BRIEF_RETRY_SLEEP": "0", "ACE_FAKE_MCP_FIRST": pending("claude_ai_Gmail"), "ACE_FAKE_DEFAULT_ERROR": "1"}


def test_the_connectors_retry_is_given_the_same_generated_settings_and_the_file_is_purged_afterwards(tmp_path):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n")
    p = w.run("--force", **RETRY)
    assert (p.returncode, p.stderr) == (0, "") and calls_of(w) == 2
    base, second = json.loads(SETTINGS.read_text()), json.loads((w.fake / "settings_stage1_2.json").read_text())
    assert second["permissions"]["deny"] == base["permissions"]["deny"] + [TWIN] and second["disableAllHooks"] is True
    argv = w.seen("argv_stage1.json")                                                                                 # the second call's
    assert flag(argv, "--settings") == str(w.dir / "run" / "stage1.settings.json") and flag(argv, "--disallowedTools") == repo_denied() + "," + TWIN
    assert raw_left(w) == [] and not (w.dir / "run" / "stage1.settings.json").exists()


@pytest.mark.parametrize("step, calls", [("local-deny", 0), ("ace_playbook.compile.brief_conn", 1)])
def test_a_stage_one_whose_settings_file_is_gone_is_refused_before_claude_is_started(tmp_path, step, calls):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n")
    p = w.run("--force", ACE_BRIEF_PY=after_step(w, step, f'rm -f "{w.dir}/run/stage1.settings.json"'), **RETRY)
    assert p.returncode == 1 and p.stderr == "brief: no stage 1 settings file\n" and not (w.fake / "argv_stage2.json").exists()
    assert (calls_of(w) if (w.fake / "stage1_calls").exists() else 0) == calls
    assert [r["refused"] for r in w.ledger() if "refused" in r] == ["no stage 1 settings file"] and raw_left(w) == [] and free(w)


def test_the_allow_checks_take_the_names_from_the_first_read_and_do_not_read_the_local_file_again(tmp_path):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n")
    (w.tmp / "home" / ".claude").mkdir(parents=True)
    (w.tmp / "home" / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": [f"{TWIN}__*"]}}))   # fine only with the name
    p = w.run("--force", ACE_BRIEF_PY=after_step(w, "local-deny", f'rm -f "{w.dir}/denied_local.txt"'), **RETRY)
    assert (p.returncode, p.stderr) == (0, "") and calls_of(w) == 2 and (w.dir / "brief.html").exists()


@pytest.mark.parametrize("spoil", ['rm -f "$F"', ': > "$F"'])
def test_an_extra_names_file_that_cannot_be_read_refuses_the_run_instead_of_going_on_without_the_names(tmp_path, spoil):
    w = World(tmp_path)
    put_local(w, f"{TWIN}\n")
    p = w.run("--force", ACE_BRIEF_PY=after_step(w, "local-deny", f'F="{w.dir}/run/stage1.denied"; {spoil}'))
    assert p.returncode == 1 and p.stdout == "" and p.stderr.splitlines()[-1] == "brief: local deny list"
    assert str(w.tmp) not in p.stderr and not (w.fake / "argv_stage1.json").exists()
    assert [r["refused"] for r in w.ledger()] == ["local deny list"] and free(w)
