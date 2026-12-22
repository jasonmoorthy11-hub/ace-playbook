"""Guard 1 of the brief: `audit` refuses a run that was not in the default permission mode (the init event's `permissionMode`)."""

import json

import pytest

from ace_playbook.compile import brief, brief_audit as ba

from . import brief_support as bs
from .test_statusline import ROOT

ALLOW = ROOT / "hooks" / "brief_allowed_tools.txt"
INIT = ["ToolSearch", "mcp__claude_ai_Gmail__search_threads"]


def audit(tmp_path, text):
    path = tmp_path / "s.jsonl"
    path.write_text(text)
    return ba.audit(path, ALLOW)


def init_line(**kw):
    return json.dumps({"type": "system", "subtype": "init", "tools": INIT, **kw}) + "\n"


def test_the_default_permission_mode_passes_the_audit(tmp_path):
    r = audit(tmp_path, bs.stream(init_tools=INIT, junk=False))
    assert r["drift"] == [] and r["summary"] == {"init": 2, "drift": [], "unknown": 0}


@pytest.mark.parametrize("value", ["auto", "bypassPermissions", "acceptEdits", "plan", "Default", "default ", "", None, ["default"], {"mode": "default"}, 0, False])
def test_any_other_permission_mode_is_drift_named_permission_mode_in_the_ledger_and_the_summary_lists(tmp_path, value):
    r = audit(tmp_path, bs.stream(init_tools=INIT, junk=False, permission_mode=value))
    assert r["drift"] == ["permission_mode"] and r["summary"]["drift"] == ["permission_mode"], value


def test_a_missing_permission_mode_is_drift(tmp_path):
    r = audit(tmp_path, bs.stream(init_tools=INIT, junk=False, permission_mode=bs.ABSENT))
    assert r["drift"] == ["permission_mode"] and r["summary"]["drift"] == ["permission_mode"]


def test_two_init_events_where_only_the_second_is_wrong_are_refused(tmp_path):
    r = audit(tmp_path, init_line(permissionMode="default") + init_line(permissionMode="bypassPermissions"))
    assert r["drift"] == ["permission_mode"] and r["summary"]["drift"] == ["permission_mode"]
    assert audit(tmp_path, init_line(permissionMode="default") + init_line(permissionMode="default"))["drift"] == []
    assert audit(tmp_path, init_line(permissionMode="auto") + init_line(permissionMode="default"))["drift"] == ["permission_mode"]


def test_the_mode_drift_sorts_with_the_other_names_and_the_pseudo_names(tmp_path):
    r = audit(tmp_path, bs.stream(tools=("Write",), init_tools=INIT + ["Bash"], junk=True, permission_mode="auto"))
    assert r["drift"] == ["Bash", "Write", "permission_mode", "unparseable"]
    assert r["summary"]["drift"] == ["Bash", "Write", "permission_mode", "unparseable"]


def test_the_verb_exits_2_writes_the_ledger_row_and_prints_the_pseudo_name(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ACE_PLAYBOOK_CONFIG", str(bs.config(tmp_path)))
    path = tmp_path / "s.jsonl"
    path.write_text(bs.stream(init_tools=INIT, junk=False, permission_mode="bypassPermissions"))
    assert brief.main(["tools-audit", str(path), "--allow", str(ALLOW)]) == 2
    assert json.loads(capsys.readouterr().out) == {"init": 2, "drift": ["permission_mode"], "unknown": 0}
    [row] = [json.loads(ln) for ln in (tmp_path / "brief" / "brief_ledger.jsonl").read_text().splitlines()]
    assert row["stage"] == "stage1" and row["drift"] == ["permission_mode"]


def test_the_pseudo_names_survive_the_cut_of_the_ledger_row_to_50_names(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ACE_PLAYBOOK_CONFIG", str(bs.config(tmp_path)))
    snapshot = [ln for ln in (ROOT / "hooks" / "brief_connector_tools.txt").read_text().splitlines() if ln.startswith("mcp__")]
    sixty = [n for n in snapshot if n not in ba.allowed_names(ALLOW)][:60]
    assert len(sixty) == 60
    path = tmp_path / "s.jsonl"
    path.write_text(bs.stream(init_tools=["ToolSearch", *sixty], tools=(), junk=True, permission_mode="auto"))
    assert brief.main(["tools-audit", str(path), "--allow", str(ALLOW)]) == 2
    capsys.readouterr()
    [row] = [json.loads(ln) for ln in (tmp_path / "brief" / "brief_ledger.jsonl").read_text().splitlines()]
    assert len(row["drift"]) == 50 and "permission_mode" in row["drift"] and "unparseable" in row["drift"] and row["drift"] == sorted(row["drift"])
