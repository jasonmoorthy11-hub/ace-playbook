"""Guard 2 of the brief: a static check of the operator's `permissions.allow` rules (`compile/brief_allow.py`), run by hooks/brief.sh after the
`due` check and before any model call. Every path is injected: no test reads the real home or the real managed settings file."""

import json
import os
from pathlib import Path

import pytest

from ace_playbook.compile import brief_allow as bal, brief_audit as ba

from .test_brief_conn import calls_of, pending
from .test_brief_sh import World, after_step, raw_left
from .test_statusline import ROOT

ALLOW = ROOT / "hooks" / "brief_allowed_tools.txt"
DENY = ROOT / "hooks" / "brief_denied_tools.txt"
READ = "mcp__claude_ai_Gmail__search_threads"           # on the allowlist
WRITE = "mcp__claude_ai_Gmail__send_message"            # denied by name
SLACK = "mcp__claude_ai_Slack"                          # denied as a whole server
NEW = "mcp__claude_ai_Gmail__a_tool_added_later"        # on neither list


def sets():
    return ba.allowed_names(ALLOW), ba.allowed_names(DENY)


# ------------------------------------------------------------------ the rule, entry by entry
FINE = [READ, WRITE, SLACK, f"{SLACK}__*", f"{SLACK}__post_message", "mcp__claude_ai_Slack__anything_at_all", f"{READ}(query: x)",
        "Bash", "Bash(npm test)", "Bash(rm *)", "Read(~/notes/**)", "WebFetch(domain:example.com)", "Edit", "Read*", "Bash*", "", "(*)", "  Read  ",
        "mcp__claude_ai_Google_Drive", "mcp__plugin_vercel_vercel__deploy", "mcp__easel__chart", "mcp__claude-artifacts", "mcp__claude_ai_Google_Slides__*",
        "Bash(rm -rf *)", "Bash(mcp__*)", "Read(~/x?)", "Edit(**/*.py)", "WebFetch(domain:mcp.example.test)", "Read(x),mcp__y(z)", " Bash(ls) \u200b", "Read*", "Grep*", "Write*",
        "mcp__claude_ai_Slack(a(b)", "Bash(git log:*)", "Read(~/x/**)", "WebFetch(domain:example.test)", f"\u00a0{READ}", f"\ufeff{WRITE}\n", f"\n\t{SLACK}\u2003", f"\u200b{SLACK}__*\u200b", "Bash\u00a0"]
REFUSED = [
    "mcp__claude_ai_Gmail", "mcp__claude_ai_Gmail__*", "mcp__claude_ai_Gmail*",                 # server-wide on a server the brief reads: never fine
    "mcp__claude_ai_Google_Calendar", "mcp__claude_ai_Linear", "mcp__claude_ai_Linear__*", "mcp__claude_ai_Linear*",
    NEW, "mcp__claude_ai_Linear__get_something_new", "mcp__brand_new_server", "mcp__brand_new_server__tool", "mcp__brand_new_server__*",
    "mcp__", "mcp__*", "mcp*", "m*", "*", "mc*", "**", "mcp__claude_ai_*", "mcp__claude_ai_Gmail__get_*", "mcp__claude_ai_Gmail__*_thread",
    "mcp__*__send_message", "mcp__x*y", f"{NEW}(anything)", "mcp__claude_ai_Gmail(*)", " mcp__claude_ai_Gmail ", "mcp__claude_ai_Google*",
    "mcp__claude_ai_Gmail__", "mcp__claude_ai_Gmail__*(x)",
    # an entry that holds `(` must end with `)`
    "Bash(ls),mcp__claude_ai_Gmail", "mcp__claude_ai_Slack__x(a),mcp__claude_ai_Gmail", "Bash(x) mcp__*", "Bash(", f"{READ}(x) {NEW}",
    f"{SLACK}*", "mcp__claude_ai_Google_Drive*", "mcp__claude_ai_Google_Drive_FAKEACCT", "mcp__claude_ai_Google_Drive_FAKEACCT__*",   # I1: `S*` also matches a twin
    "\ufeffmcp__claude_ai_Gmail", "\u00a0mcp__*", "mcp__*\n", "\u200bmcp__claude_ai_Gmail", "\u2003*\u2003", f"\ufeff{NEW}", f"\n{NEW}\n",   # I2
    "MCP__*", "Mcp__*", "mCP__claude_ai_Gmail", "MCP__claude_ai_Slack", "MCP__claude_ai_Slack__*", "MC*", "M*", "McP*", "mcpx", "Mcp",
    "?cp__*", "[m]cp__*", "m?p__*", "mcp__?", "mcp__{a,b}", "mcp__claude_ai_Slack__{a,b}", "mcp__claude_ai_Slack__t]", "Read?", "Bash[x]", "{mcp__*}",
    "mcp__claude_ai_Slack__x,mcp__claude_ai_Gmail", "mcp__claude_ai_Slack__x mcp__claude_ai_Gmail", "mcp__claude_ai_Slack__x|mcp__claude_ai_Gmail",
    "\uff4d\uff43\uff50__*", "\uff0a", "mcp__claude_ai_Slack__\uff0a",
    # a base that is not an `mcp__` name is accepted only as a plain name with at most one trailing `*`
    "Read,mcp__*", "Bash|mcp__*", ".*", "\\mcp__*", "Read mcp__*", "Read**", "Bash)|mcp__*", "^mcp__.*$", "Bash:*", "_Bash", "1Bash",
    "\u00admcp__*", "\u2064mcp__*", "\u202emcp__claude_ai_Gmail", "\u3164mcp__*", "\x00mcp__*", "mc\u00adp__*", "m\u200bcp__*", "Ba\u200bsh", "B\u0430sh",
]


@pytest.mark.parametrize("entry", FINE)
def test_an_allow_entry_that_cannot_open_a_tool_outside_the_lists_is_fine(entry):
    assert bal.refused(entry, *sets()) is False, entry


@pytest.mark.parametrize("entry", REFUSED)
def test_an_allow_entry_that_could_open_a_tool_outside_the_lists_is_refused(entry):
    assert bal.refused(entry, *sets()) is True, entry


def test_a_server_wide_allow_on_a_server_the_brief_reads_is_always_refused_whatever_per_tool_denies_exist():
    allowed, denied = sets()
    for server in ("Gmail", "Google_Calendar", "Linear"):
        assert f"mcp__claude_ai_{server}" not in denied                      # the deny file never holds the whole server
        for form in (f"mcp__claude_ai_{server}", f"mcp__claude_ai_{server}__*", f"mcp__claude_ai_{server}*"):
            assert bal.refused(form, allowed, denied) is True, form
    assert bal.refused(SLACK, allowed, denied | {"mcp__claude_ai_Slack__send"}) is False
    assert bal.refused("mcp__claude_ai_Gmail", allowed, denied | {WRITE}) is True       # a per-tool deny does not cover a server-wide allow


def test_the_judged_part_is_the_text_before_the_first_open_parenthesis_and_a_plain_non_mcp_entry_is_ignored():
    allowed, denied = sets()
    for fine in ("Bash(rm *)", "Read(~/x/**)", "WebFetch(domain:example.test)", "Bash(mcp__* --flag)", "Edit(*)", "Read*", "Grep*"):
        assert bal.refused(fine, allowed, denied) is False, fine
    for bad in ("mcp__claude_ai_Gmail(x)", "mcp__claude_ai_Gmail__*(x(y)", "*(x)", "MCP__*(x)", f"{NEW}(a)(b)"):
        assert bal.refused(bad, allowed, denied) is True, bad


def test_a_local_deny_name_covers_a_server_wide_allow_of_that_server_and_its_exact_tools_but_never_the_prefix_form(tmp_path):
    allowed, denied = sets()
    twin = "mcp__claude_ai_Google_Drive_FAKEACCT"
    assert bal.refused(twin, allowed, denied) is True and bal.refused(f"{twin}__*", allowed, denied) is True
    both = denied | {twin}
    assert bal.refused(twin, allowed, both) is False and bal.refused(f"{twin}__*", allowed, both) is False
    assert bal.refused(f"{twin}__read_file_content", allowed, both) is False
    assert bal.refused(f"{twin}*", allowed, both) is True and bal.refused("mcp__claude_ai_Google_Drive_OTHER", allowed, both) is True


def test_check_takes_the_local_names_and_never_shows_them(tmp_path):
    twin = "mcp__claude_ai_Google_Drive_FAKEACCT"
    f = settings(tmp_path, "a.json", {"permissions": {"allow": [twin, f"{twin}__*"]}})
    assert bal.check([f], ALLOW, DENY)["ok"] is False
    r = bal.check([f], ALLOW, DENY, local=[twin])
    assert r["ok"] is True and twin not in json.dumps(r)
    g = settings(tmp_path, "b.json", {"permissions": {"allow": ["mcp__claude_ai_Gmail"]}})
    assert "FAKEACCT" not in json.dumps(bal.check([g], ALLOW, DENY, local=[twin, "mcp__claude_ai_Gmail__x"]))        # a refusal never prints a local-derived name


def test_a_per_tool_deny_covers_the_exact_allow_but_not_a_server_wide_one():
    assert bal.refused(WRITE, {READ}, {WRITE}) is False and bal.refused("mcp__x__t", set(), {"mcp__x"}) is False
    assert bal.refused("mcp__x", set(), {"mcp__x__t"}) is True and bal.refused("mcp__x__*", set(), {"mcp__x__t"}) is True
    assert bal.refused("mcp__x__u", set(), {"mcp__x__t"}) is True
    assert bal.refused("mcp__x__u", {"mcp__x__u"}, set()) is False


# ------------------------------------------------------------------ the files
def settings(tmp_path, name, body, raw=False):
    path = tmp_path / name
    path.write_text(body if raw else json.dumps(body))
    return path


def check(tmp_path, *files):
    return bal.check([*files], ALLOW, DENY)


def test_a_clean_file_set_and_missing_files_pass_and_the_summary_has_counts_only(tmp_path):
    f = settings(tmp_path, "a.json", {"permissions": {"allow": [READ, "Bash(npm test)", SLACK, "mcp__plugin_secret_server"]}})
    r = check(tmp_path, f, tmp_path / "missing.json")
    assert r["ok"] is False and r["files"] == 1 and r["entries"] == 4 and r["mcp"] == 3        # the unknown server-wide allow is the only problem
    clean = settings(tmp_path, "b.json", {"permissions": {"allow": [READ, "Bash(npm test)", SLACK]}, "model": "x"})
    r = check(tmp_path, clean, tmp_path / "missing.json", tmp_path / "also-missing.json")
    assert r == {"ok": True, "files": 1, "entries": 3, "mcp": 2, "refused": [], "other": 0, "malformed": 0}


def test_a_refused_name_of_the_checked_in_lists_is_shown_and_any_other_name_is_only_counted(tmp_path):
    private_name = "mcp__plugin_my_private_server__tool"
    f = settings(tmp_path, "a.json", {"permissions": {"allow": ["mcp__claude_ai_Gmail", private_name, NEW]}})
    r = check(tmp_path, f)
    assert r["ok"] is False and r["refused"] == ["mcp__claude_ai_Gmail"] and r["other"] == 2
    assert "private" not in json.dumps(r) and NEW not in json.dumps(r)


@pytest.mark.parametrize("body", ["[]", '"x"', "null", "7", "not json", "{", "", '{"permissions": []}', '{"permissions": null}', '{"permissions": "allow"}',
                                  '{"permissions": {"allow": "mcp__x"}}', '{"permissions": {"allow": null}}', '{"permissions": {"allow": {"a": 1}}}',
                                  '{"permissions": {"allow": [1]}}', '{"permissions": {"allow": [null]}}', '{"permissions": {"allow": [["mcp__x"]]}}',
                                  "﻿{}", '{"a": }'])
def test_a_file_that_exists_but_is_not_a_settings_object_with_a_list_of_strings_is_refused(tmp_path, body):
    r = check(tmp_path, settings(tmp_path, "a.json", body, raw=True))
    assert r["ok"] is False and r["malformed"] == 1, body


def test_an_empty_object_a_missing_permissions_block_and_an_empty_allow_list_are_fine(tmp_path):
    for body in ({}, {"permissions": {}}, {"permissions": {"allow": []}}, {"permissions": {"deny": ["mcp__x"]}}):
        assert check(tmp_path, settings(tmp_path, "a.json", body))["ok"] is True, body


def test_a_file_over_1000000_bytes_is_refused_and_one_at_the_limit_is_read(tmp_path):
    pad = lambda n: json.dumps({"x": "a" * (n - 9)})      # noqa: E731
    assert len(pad(1_000_000)) == 1_000_000 and check(tmp_path, settings(tmp_path, "ok.json", pad(1_000_000), raw=True))["ok"] is True
    r = check(tmp_path, settings(tmp_path, "big.json", pad(1_000_001), raw=True))
    assert r["ok"] is False and r["malformed"] == 1


def test_a_directory_or_a_fifo_in_place_of_a_settings_file_is_refused_not_read(tmp_path):
    (tmp_path / "dir.json").mkdir()
    assert check(tmp_path, tmp_path / "dir.json")["malformed"] == 1
    os.mkfifo(tmp_path / "fifo.json")                                      # reading it would block for ever
    assert check(tmp_path, tmp_path / "fifo.json")["malformed"] == 1


def test_an_unreadable_list_file_is_could_not_check_not_a_pass(tmp_path):
    with pytest.raises((OSError, ValueError)):
        bal.check([], tmp_path / "no-such-allowlist.txt", DENY)


def test_every_file_is_read_and_one_bad_entry_anywhere_refuses(tmp_path):
    a = settings(tmp_path, "a.json", {"permissions": {"allow": [READ]}})
    b = settings(tmp_path, "b.json", {"permissions": {"allow": ["*"]}})
    r = check(tmp_path, a, b)
    assert r["ok"] is False and r["files"] == 2 and r["other"] == 1


# ------------------------------------------------------------------ the verb: which files, the exit codes
def run_main(capsys, tmp_path, monkeypatch, *, user=None, project=None, managed=None, config_dir=None, home=None):
    for key in ("CLAUDE_CONFIG_DIR", "ACE_BRIEF_MANAGED_SETTINGS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ACE_BRIEF_TEST_NO_REAL_MANAGED", "1")             # a test never reads the real managed file
    monkeypatch.setenv("ACE_BRIEF_CLAUDE", "fake-claude")                 # the switch above counts only beside a named claude
    monkeypatch.setenv("HOME", str(home or tmp_path / "nohome"))
    if config_dir:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("ACE_BRIEF_MANAGED_SETTINGS", str(managed or tmp_path / "no-managed.json"))
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    for name, body in (project or {}).items():
        (cwd / ".claude").mkdir(exist_ok=True)
        (cwd / ".claude" / name).write_text(json.dumps(body))
    code = bal.main(["--allow", str(ALLOW), "--deny", str(DENY), "--cwd", str(cwd)])
    out = capsys.readouterr()
    return code, out.out, out.err


BAD = {"permissions": {"allow": ["mcp__claude_ai_Gmail"]}}


def test_the_user_file_is_read_from_home_dot_claude_when_claude_config_dir_is_unset(tmp_path, monkeypatch, capsys):
    home = tmp_path / "h"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(BAD))
    code, out, err = run_main(capsys, tmp_path, monkeypatch, home=home)
    assert (code, err) == (4, "") and json.loads(out)["refused"] == ["mcp__claude_ai_Gmail"] and json.loads(out)["files"] == 1


def test_claude_config_dir_replaces_the_home_file(tmp_path, monkeypatch, capsys):
    home, cfg = tmp_path / "h", tmp_path / "cfg"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(BAD))
    cfg.mkdir()
    (cfg / "settings.json").write_text("{}")
    assert run_main(capsys, tmp_path, monkeypatch, home=home, config_dir=cfg)[0] == 0                # the home file is not read
    (cfg / "settings.json").write_text(json.dumps(BAD))
    assert run_main(capsys, tmp_path, monkeypatch, config_dir=cfg)[0] == 4


@pytest.mark.parametrize("name", ["settings.json", "settings.local.json"])
def test_the_project_files_under_the_run_cwd_are_read(tmp_path, monkeypatch, capsys, name):
    assert run_main(capsys, tmp_path, monkeypatch, project={name: BAD})[0] == 4


def test_the_managed_file_is_read_from_the_injected_path(tmp_path, monkeypatch, capsys):
    managed = tmp_path / "managed.json"
    managed.write_text(json.dumps(BAD))
    assert run_main(capsys, tmp_path, monkeypatch, managed=managed)[0] == 4
    managed.write_text("[]")
    assert run_main(capsys, tmp_path, monkeypatch, managed=managed)[0] == 4
    assert run_main(capsys, tmp_path, monkeypatch)[0] == 0                                         # nothing exists: fine


def test_the_managed_variable_adds_to_the_real_path_unless_the_test_only_switch_drops_it(tmp_path, monkeypatch):
    var = tmp_path / "m.json"
    monkeypatch.delenv("ACE_BRIEF_MANAGED_SETTINGS", raising=False)
    monkeypatch.delenv("ACE_BRIEF_TEST_NO_REAL_MANAGED", raising=False)
    monkeypatch.delenv("ACE_BRIEF_CLAUDE", raising=False)
    assert bal.settings_files(cwd=tmp_path)[-1:] == [Path(bal.MANAGED)]
    monkeypatch.setenv("ACE_BRIEF_MANAGED_SETTINGS", str(var))
    assert bal.settings_files(cwd=tmp_path)[-2:] == [Path(bal.MANAGED), var]                 # the variable never replaces the real file
    monkeypatch.setenv("ACE_BRIEF_TEST_NO_REAL_MANAGED", "1")
    for named in (None, ""):                                                                # with the real claude the switch is ignored
        if named is not None:
            monkeypatch.setenv("ACE_BRIEF_CLAUDE", named)
        assert bal.settings_files(cwd=tmp_path)[-2:] == [Path(bal.MANAGED), var], named
    monkeypatch.setenv("ACE_BRIEF_CLAUDE", "fake-claude")
    assert bal.settings_files(cwd=tmp_path)[-1:] == [var] and Path(bal.MANAGED) not in bal.settings_files(cwd=tmp_path)
    monkeypatch.delenv("ACE_BRIEF_MANAGED_SETTINGS")
    assert Path(bal.MANAGED) not in bal.settings_files(cwd=tmp_path)
    assert bal.settings_files(managed=var, cwd=tmp_path)[-1:] == [var]                       # an explicit --managed is the only managed file


def test_a_list_file_that_cannot_be_read_is_exit_1_and_one_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    code = bal.main(["--allow", str(tmp_path / "nope.txt"), "--deny", str(DENY), "--cwd", str(tmp_path)])
    out = capsys.readouterr()
    assert code == 1 and out.out == "" and out.err.startswith("brief: ") and len(out.err.splitlines()) == 1 and "Traceback" not in out.err


def test_a_usage_error_is_one_line_and_exit_2(capsys):
    with pytest.raises(SystemExit) as e:
        bal.main(["--bogus"])
    err = capsys.readouterr().err
    assert e.value.code == 2
    assert err.startswith("brief: usage: ") and len(err.splitlines()) == 1


@pytest.mark.parametrize("value", ["cfg", "./cfg", "../cfg", "~/cfg"])
def test_a_relative_claude_config_dir_is_refused_because_claude_would_read_it_from_the_run_cwd(tmp_path, monkeypatch, capsys, value):
    assert run_main(capsys, tmp_path, monkeypatch, config_dir=value) == (1, "", "brief: ValueError\n")


# ------------------------------------------------------------------ hooks/brief.sh: before stage 1, a refusal row, the notifier, one stderr line
LINE = "brief: user allow outside the brief lists, run refused\n"


def put_user(w, body):
    (w.tmp / "home" / ".claude").mkdir(parents=True, exist_ok=True)
    (w.tmp / "home" / ".claude" / "settings.json").write_text(body if isinstance(body, str) else json.dumps(body))


def refused_before_stage_one(w, p):
    assert (p.returncode, p.stdout, p.stderr) == (2, "", LINE)
    assert not (w.fake / "argv_stage1.json").exists() and not (w.dir / "brief.html").exists() and not (w.dir / "brief_state.json").exists()
    assert [(r["stage"], r["refused"]) for r in w.ledger()] == [("run", "user allow outside the brief lists")]
    assert (w.tmp / "notified").read_text().splitlines() == ["-title", "ACE brief", "-message", "brief: user allow outside the brief lists, run refused"]


@pytest.mark.parametrize("entry", ["mcp__claude_ai_Gmail", "mcp__*", "*", NEW])
def test_a_user_allow_outside_the_lists_refuses_the_run_before_any_model_call(tmp_path, entry):
    w = World(tmp_path)
    put_user(w, {"permissions": {"allow": [entry, "Bash(ls)"]}})
    refused_before_stage_one(w, w.run("--force"))


def test_a_project_allow_in_the_run_cwd_refuses_the_run_before_any_model_call(tmp_path):
    w = World(tmp_path)
    (w.dir / "run" / "cwd" / ".claude").mkdir(parents=True)
    (w.dir / "run" / "cwd" / ".claude" / "settings.local.json").write_text(json.dumps(BAD))
    refused_before_stage_one(w, w.run("--force"))


def test_the_injected_managed_file_and_claude_config_dir_are_what_the_script_reads(tmp_path):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    w = World(tmp_path / "one")
    managed = tmp_path / "managed.json"
    managed.write_text(json.dumps(BAD))
    refused_before_stage_one(w, w.run("--force", ACE_BRIEF_MANAGED_SETTINGS=str(managed)))
    w2 = World(tmp_path / "two")
    cfg = tmp_path / "two" / "cfg"
    cfg.mkdir(parents=True)
    (cfg / "settings.json").write_text(json.dumps(BAD))
    put_user(w2, BAD)
    refused_before_stage_one(w2, w2.run("--force", CLAUDE_CONFIG_DIR=str(cfg)))
    (cfg / "settings.json").write_text("{}")
    assert w2.run("--force", CLAUDE_CONFIG_DIR=str(cfg)).returncode == 0                         # the home file is ignored once the variable is set


def test_a_malformed_user_settings_file_refuses_the_run_the_same_way(tmp_path):
    w = World(tmp_path)
    put_user(w, "not json")
    refused_before_stage_one(w, w.run("--force"))


def test_the_check_comes_after_the_due_check_and_a_clean_allow_list_changes_nothing(tmp_path):
    w = World(tmp_path)
    put_user(w, {"permissions": {"allow": [READ, "Bash(ls)", SLACK]}})
    assert w.run("--force").returncode == 0 and len(w.ledger()) == 2
    put_user(w, BAD)
    p = w.run()                                                                                  # inside the dedupe window: due says no, so no check
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "") and len(w.ledger()) == 2


@pytest.mark.parametrize("code", [1, 2, 3])                                  # 2: argparse's usage error and uv's own failure, not a refused rule
def test_a_check_that_cannot_run_fails_the_run_as_could_not_check(tmp_path, code):
    w = World(tmp_path)
    broken = tmp_path / "py-without-the-module"
    broken.write_text('#!/bin/bash\nif [[ " $* " == *" ace_playbook.compile.brief_allow "* ]]; then exit ' + str(code) + '; fi\nexec uv run --quiet --project "'
                      + str(ROOT) + '" python "$@"\n')
    broken.chmod(0o755)
    p = w.run("--force", ACE_BRIEF_PY=str(broken))
    assert p.returncode == 1 and p.stderr == "brief: allow check failed\n" and not (w.fake / "argv_stage1.json").exists()
    assert [r["refused"] for r in w.ledger()] == ["allow check failed"]


def test_the_two_new_reasons_are_in_the_fixed_set():
    assert {"user allow outside the brief lists", "allow check failed"} <= set(ba.REASONS)


def test_every_document_says_what_the_allow_check_does_not_read_and_that_the_mode_field_and_the_gate_timing_are_unmeasured():
    texts = {name: (ROOT / name).read_text() for name in ("LIMITATIONS.md", "hooks/INSTALL.md", "docs/design/compiler.md", "hooks/brief.sh", "hooks/brief_denied_tools.txt")}
    for name, text in texts.items():
        for source in ("managed-settings.d", "MDM", "server-managed", "allowedTools", "plugin"):
            assert source in text, (name, source)
        assert "within about the poll interval" in text, name
    for name in ("LIMITATIONS.md", "hooks/INSTALL.md", "docs/design/compiler.md"):
        assert "`permissionMode` is unmeasured" in texts[name] and "ACE_BRIEF_KEEP=1" in texts[name] and "not from a measurement" in texts[name], name
    assert "inherit fd 9" in texts["LIMITATIONS.md"] and "FAKEACCT" in texts["hooks/INSTALL.md"]


def test_a_relative_claude_config_dir_stops_the_script_before_any_model_call(tmp_path):
    w = World(tmp_path)
    p = w.run("--force", CLAUDE_CONFIG_DIR="cfg")
    assert p.returncode == 1 and p.stderr.splitlines()[-1] == "brief: allow check failed" and not (w.fake / "argv_stage1.json").exists()


def test_the_allow_check_runs_again_before_the_retry_and_a_rule_added_meanwhile_refuses_the_run(tmp_path):
    w = World(tmp_path)
    (w.tmp / "home" / ".claude").mkdir(parents=True)
    (w.tmp / "later.json").write_text(json.dumps(BAD))
    user_file = w.tmp / "home" / ".claude" / "settings.json"
    add_rule = after_step(w, "ace_playbook.compile.brief_conn", f'cp "{w.tmp}/later.json" "{user_file}"')
    p = w.run("--force", ACE_BRIEF_PY=add_rule, ACE_BRIEF_RETRY_SLEEP="0", ACE_FAKE_MCP_FIRST=pending("claude_ai_Gmail"), ACE_FAKE_DEFAULT_ERROR="1")
    assert (p.returncode, p.stdout, p.stderr) == (2, "", LINE) and calls_of(w) == 1
    assert [(r["stage"], r.get("refused")) for r in w.ledger()] == [("stage1", None), ("run", "user allow outside the brief lists")]
    assert raw_left(w) == [] and not (w.dir / "brief.html").exists()
