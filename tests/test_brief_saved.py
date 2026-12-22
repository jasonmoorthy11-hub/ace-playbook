"""The saved tool results of the brief's model calls (`compile/brief_saved.py`, the verb `brief saved-results`) and their deletion by
hooks/brief.sh before a stage stream goes. Every config dir is under tmp_path: no test reads or writes the real home folder."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ace_playbook.compile import brief

from .test_brief_sh import IGNORE_ALRM, SCRIPT, World, after_step, alive, free, raw_left, slow_py, start, wait_for
from .test_brief_local import RETRY

SID = "0f8b6a2e-1c3d-4e5f-8a9b-0c1d2e3f4a5b"
OTHER = "11111111-2222-3333-4444-555555555555"
LINE = "brief: saved results could not be deleted\n"
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")


# ------------------------------------------------------------------ the verb
@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """A claude config dir under tmp_path, found through HOME as `~/.claude`."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    base = tmp_path / "home" / ".claude"
    (base / "projects").mkdir(parents=True)
    return base


def plant(base, sid=SID, project="-tmp-run-cwd", name="a.txt"):
    path = base / "projects" / project / sid / "tool-results" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("SAVED")
    return path


def init(sid=SID):
    return {"type": "system", "subtype": "init", "session_id": sid, "tools": []}


def stream(tmp_path, *events):
    path = tmp_path / "stage1.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events or [init()]))
    return path


def verb(capsys, path, *flags):
    code = brief.main(["saved-results", str(path), *flags])
    out = capsys.readouterr()
    assert out.err == "" and out.out.count("\n") == 1
    return code, out.out


def counts(files, deleted):
    return f'{{"files": {files}, "deleted": {deleted}}}\n'


def test_without_delete_the_files_are_counted_and_stay(tmp_path, cfg, capsys):
    files = [plant(cfg), plant(cfg, name="b.txt"), plant(cfg, project="-elsewhere")]
    assert verb(capsys, stream(tmp_path)) == (0, counts(3, 0)) and all(f.exists() for f in files)


def test_delete_removes_the_files_and_the_empty_folders_and_nothing_of_another_session(tmp_path, cfg, capsys):
    mine = [plant(cfg), plant(cfg, name="b.txt"), plant(cfg, project="-elsewhere")]
    others = [plant(cfg, sid=OTHER), plant(cfg, sid=OTHER, project="-another-project")]
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(3, 3))
    assert not any(f.parent.parent.exists() for f in mine) and all(f.read_text() == "SAVED" for f in others)
    assert (cfg / "projects" / "-tmp-run-cwd").is_dir() and (cfg / "projects" / "-elsewhere").is_dir()


def test_only_what_lies_directly_in_tool_results_is_deleted_and_a_subfolder_left_there_is_exit_1(tmp_path, cfg, capsys):
    mine = plant(cfg)
    nested = mine.parent / "sub" / "deep.txt"
    nested.parent.mkdir()
    nested.write_text("KEPT")
    beside = mine.parent.parent / "beside.txt"
    beside.write_text("KEPT")
    target = tmp_path / "target.txt"
    target.write_text("KEPT")
    (mine.parent / "link").symlink_to(target)
    assert verb(capsys, stream(tmp_path)) == (0, counts(2, 0))                            # counting says nothing about what is left
    assert verb(capsys, stream(tmp_path), "--delete") == (1, counts(2, 2))                # the file and the link, not the link's target
    assert not mine.exists() and not (mine.parent / "link").is_symlink()
    assert [p.read_text() for p in (nested, beside, target)] == ["KEPT"] * 3
    nested.unlink()
    nested.parent.rmdir()
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(0, 0))                # the file beside `tool-results` is no failure
    assert beside.read_text() == "KEPT" and not mine.parent.exists()


def test_a_tool_results_folder_that_goes_during_the_deletion_is_not_a_failure(tmp_path, cfg, capsys, monkeypatch):
    mine = plant(cfg)
    real = os.unlink

    def takes_the_folder_too(name, *, dir_fd):
        real(name, dir_fd=dir_fd)
        mine.parent.rmdir()

    monkeypatch.setattr(os, "unlink", takes_the_folder_too)
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(1, 1)) and not mine.parent.exists()


@pytest.mark.parametrize("level", ["tool-results", "id", "project"])
def test_a_symlinked_folder_on_the_way_is_not_followed(tmp_path, cfg, capsys, level):
    outside = plant(tmp_path / "outside")
    real = {"tool-results": outside.parent, "id": outside.parent.parent, "project": outside.parent.parent.parent}[level]
    link = cfg / "projects" / {"tool-results": f"-p/{SID}/tool-results", "id": f"-p/{SID}", "project": "-p"}[level]
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(0, 0)) and outside.read_text() == "SAVED" and link.is_symlink()


def test_a_session_id_outside_an_init_event_is_ignored(tmp_path, cfg, capsys):
    mine, forged = plant(cfg), plant(cfg, sid=OTHER)
    block = {"type": "tool_result", "tool_use_id": "t", "session_id": OTHER, "content": json.dumps(init(OTHER))}
    events = [init(),
              {"type": "assistant", "session_id": OTHER, "message": {"content": [{"type": "text", "text": json.dumps(init(OTHER))}]}},
              {"type": "user", "session_id": OTHER, "subtype": "init", "message": {"content": [block]}},
              {"type": "system", "subtype": "status", "session_id": OTHER}, {"type": "result", "subtype": "init", "session_id": OTHER}]
    assert verb(capsys, stream(tmp_path, *events), "--delete") == (0, counts(1, 1)) and forged.exists() and not mine.exists()


@pytest.mark.parametrize("sid", ["../x", SID.upper(), SID + "\n", SID[:-1], f"{SID}/..", "..", "", 7, None, [SID]])
def test_an_id_that_is_not_a_full_lower_case_uuid_is_ignored(tmp_path, cfg, capsys, sid):
    victim = cfg / "projects" / "x" / "tool-results" / "a.txt"          # where `../x` leads from a project folder
    victim.parent.mkdir(parents=True)
    victim.write_text("KEPT")
    (cfg / "projects" / "-p").mkdir()
    for name in (SID.upper(), SID + "\n", SID[:-1]):                    # a folder of that very name, so only the check protects it
        plant(cfg, sid=name)
    assert verb(capsys, stream(tmp_path, init(sid)), "--delete") == (0, counts(0, 0)) and victim.read_text() == "KEPT"


@pytest.mark.parametrize("what", ["missing", "empty", "no-init", "fifo"])
def test_a_stream_that_names_no_session_gives_zero_and_exit_0_even_with_an_unusable_config_dir(tmp_path, cfg, capsys, monkeypatch, what):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "relative/dir")
    path = tmp_path / "s.jsonl"
    if what == "fifo":
        os.mkfifo(path)
    elif what != "missing":
        path.write_text("" if what == "empty" else json.dumps({"type": "result", "session_id": SID}) + "\n")
    assert verb(capsys, path, "--delete") == (0, counts(0, 0))


def test_claude_config_dir_replaces_the_home_folder(tmp_path, cfg, capsys, monkeypatch):
    home, named = plant(cfg), plant(tmp_path / "named")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "named"))
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(1, 1)) and home.exists() and not named.exists()


@pytest.mark.parametrize("flags", [[], ["--delete"]])
def test_a_relative_claude_config_dir_is_exit_1_and_nothing_is_touched(tmp_path, cfg, capsys, monkeypatch, flags):
    mine = plant(cfg)
    monkeypatch.chdir(tmp_path / "home")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", ".claude")
    assert verb(capsys, stream(tmp_path), *flags) == (1, counts(0, 0)) and mine.exists()


def test_a_projects_entry_that_is_a_file_is_unusable_and_a_missing_one_is_nothing_found(tmp_path, cfg, capsys):
    (cfg / "projects").rmdir()
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(0, 0))
    (cfg / "projects").write_text("x")
    assert verb(capsys, stream(tmp_path), "--delete") == (1, counts(0, 0))


@NOT_ROOT
@pytest.mark.parametrize("mode, found", [(0o500, 1), (0o000, 0)])
def test_a_file_that_cannot_be_deleted_is_exit_1_and_the_others_are_still_deleted(tmp_path, cfg, capsys, mode, found):
    stuck, free_one = plant(cfg), plant(cfg, project="-elsewhere")
    stuck.parent.chmod(mode)
    try:
        assert verb(capsys, stream(tmp_path), "--delete") == (1, counts(found + 1, 1)) and not free_one.exists()
        if mode == 0o500:
            assert verb(capsys, stream(tmp_path)) == (0, counts(1, 0))              # counting alone succeeds
    finally:
        stuck.parent.chmod(0o700)
    assert stuck.exists()


def by_hand(tmp_path, path):
    """The verb as a process of its own, `--delete` on the stream `path`, with the test's home folder."""
    return subprocess.run(["uv", "run", "--quiet", "python", "-m", "ace_playbook.compile.brief", "saved-results", str(path), "--delete"],
                          capture_output=True, text=True, cwd=SCRIPT.parent.parent, timeout=60,
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")})


def test_the_verb_prints_no_name_and_no_path(tmp_path, cfg):
    plant(cfg, name="secret-name.txt")
    p = by_hand(tmp_path, stream(tmp_path))
    assert (p.returncode, p.stdout, p.stderr) == (0, counts(1, 1), "")


@NOT_ROOT
def test_a_stream_that_cannot_be_read_is_exit_1_with_no_path_and_no_traceback(tmp_path, cfg, capsys):
    mine, path = plant(cfg), stream(tmp_path)
    path.chmod(0o000)
    try:
        assert verb(capsys, path, "--delete") == (1, counts(0, 0))          # `verb` also asserts an empty stderr
        p = by_hand(tmp_path, path)
        assert (p.returncode, p.stdout, p.stderr) == (1, counts(0, 0), "")
    finally:
        path.chmod(0o600)
    assert mine.exists()


@pytest.mark.parametrize("text", ["{not json", "[]", None], ids=["not-json", "not-an-object", "named-but-missing"])
def test_a_broken_config_file_does_not_keep_the_saved_results_on_disk(tmp_path, cfg, capsys, monkeypatch, text):
    conf = tmp_path / "broken.json"
    if text is not None:
        conf.write_text(text)
    monkeypatch.setenv("ACE_PLAYBOOK_CONFIG", str(conf))
    mine = plant(cfg)
    assert verb(capsys, stream(tmp_path), "--delete") == (0, counts(1, 1)) and not mine.exists()


# ------------------------------------------------------------------ hooks/brief.sh
def saved(w, stage="stage1", nth=None):
    """The path the fake claude wrote a result to; it must lie under the test's own home."""
    n = (1 if stage == "stage1" else 0) if nth is None else nth
    path = Path(wait_for(w.fake / f"saved_{stage}_{n}"))
    assert path.is_relative_to(w.tmp.resolve()) or path.is_relative_to(w.tmp)
    return path


def gone(path):
    return not path.parent.parent.exists() and path.parent.parent.parent.is_dir()      # the id folder went, the project folder stays


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_a_normal_run_deletes_the_saved_results_of_both_stages(w):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1,stage2")
    assert (p.returncode, p.stderr) == (0, "") and gone(saved(w)) and gone(saved(w, "stage2"))


def test_the_config_dir_of_the_run_is_the_one_searched(w):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1", CLAUDE_CONFIG_DIR=str(w.tmp / "claude-config"))
    assert (p.returncode, p.stderr) == (0, "") and saved(w).is_relative_to((w.tmp / "claude-config").resolve()) and gone(saved(w))


def test_a_refused_run_deletes_the_saved_result(w):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1", ACE_FAKE_INIT_TOOLS="ToolSearch,Bash")
    assert p.returncode == 2 and LINE not in p.stderr and gone(saved(w)) and raw_left(w) == []


def test_the_retry_deletes_the_first_attempts_saved_result_before_its_stream_goes(w):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1", **RETRY)
    assert (p.returncode, p.stderr) == (0, "") and saved(w, nth=1) != saved(w, nth=2)
    assert gone(saved(w, nth=1)) and gone(saved(w, nth=2))


def test_with_keep_the_retry_still_deletes_the_first_attempts_saved_result(w):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1", ACE_BRIEF_KEEP="1", **RETRY)
    one, two = saved(w, nth=1), saved(w, nth=2)
    assert (p.returncode, p.stderr) == (0, "") and gone(one) and two.exists()          # the kept stream names the second attempt only


# SIGQUIT back to its default: a test run started in the background ignores it, and a shell cannot trap what was ignored when it started
QUIT_DEFAULT = [sys.executable, "-c", "import os, signal, sys; signal.signal(signal.SIGQUIT, signal.SIG_DFL); os.execv(sys.argv[1], sys.argv[1:])"]


def start_quittable(w, **env):
    """`start` in a process group of its own, with SIGQUIT at its default, as under a terminal."""
    return subprocess.Popen([*QUIT_DEFAULT, str(SCRIPT), "--force"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=w.tmp,
                            start_new_session=True, env={**w.env, **env})


def test_a_quit_from_the_terminal_stops_claude_and_deletes_the_stream_and_the_saved_result(w):
    proc = start_quittable(w, ACE_FAKE_SAVED_RESULT="stage1", ACE_FAKE_AFTER_INIT_SLEEP="30")
    path = saved(w)
    wait_for(w.dir / "run" / "stage1.jsonl")
    claude = int((w.fake / "pid_stage1").read_text())
    os.kill(claude, signal.SIGQUIT)
    time.sleep(0.3)
    assert alive(claude) and path.exists()             # the stage is a background job: QUIT does not reach it, the TERM of the stop does
    os.killpg(proc.pid, signal.SIGQUIT)                # Ctrl-\
    out, err = proc.communicate(timeout=60)
    time.sleep(0.3)
    assert (proc.returncode, err) == (131, "") and not alive(claude) and gone(path) and raw_left(w) == [] and free(w)


def test_a_quit_while_a_term_is_stopping_the_run_changes_nothing(w):
    proc = start_quittable(w, ACE_FAKE_SAVED_RESULT="stage1", ACE_FAKE_AFTER_INIT_SLEEP="30", ACE_FAKE_IGNORE_TERM="1", ACE_BRIEF_KILL_GRACE="3")
    path = saved(w)
    wait_for(w.dir / "run" / "stage1.jsonl")
    proc.send_signal(signal.SIGTERM)
    time.sleep(1)                                      # the handler is waiting out the grace
    proc.send_signal(signal.SIGQUIT)
    proc.communicate(timeout=60)
    assert proc.returncode == 143 and gone(path) and raw_left(w) == [] and free(w)


def test_a_quit_during_the_cleanup_of_a_finished_run_does_not_cut_it_short(w):
    proc = start_quittable(w, ACE_FAKE_SAVED_RESULT="stage1", ACE_BRIEF_PY=after_step(w, "saved-results", f'touch "{w.tmp}/deleting"; sleep 2'))
    for _ in range(300):
        if (w.tmp / "deleting").exists():
            break
        time.sleep(0.1)
    assert (w.tmp / "deleting").exists() and "stage1.jsonl" in raw_left(w)          # the cleanup is at its deletion, the streams still there
    proc.send_signal(signal.SIGQUIT)
    out, err = proc.communicate(timeout=60)
    assert (proc.returncode, err) == (0, "") and gone(saved(w)) and raw_left(w) == [] and free(w)


def test_a_result_saved_after_the_signal_arrived_is_deleted_too(w):
    proc = start(w, ACE_FAKE_SAVED_RESULT="stage1", ACE_FAKE_SAVED_ON_TERM="1", ACE_FAKE_AFTER_INIT_SLEEP="4")
    wait_for(w.dir / "run" / "stage1.jsonl")
    assert not (w.fake / "saved_stage1_1").exists()                                  # nothing is saved yet
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=60)
    assert (proc.returncode, err) == (143, "") and (w.fake / "reached_stage1_1").exists()          # the fake saved, and went on
    assert gone(saved(w)) and raw_left(w) == [] and free(w)


def test_a_term_deletes_the_saved_result(w):
    proc = start(w, ACE_FAKE_SAVED_RESULT="stage1", ACE_FAKE_AFTER_INIT_SLEEP="30")
    path = saved(w)
    wait_for(w.dir / "run" / "stage1.jsonl")
    assert path.exists()
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=60)
    assert (proc.returncode, err) == (143, "") and gone(path) and raw_left(w) == [] and free(w)


def test_the_start_of_the_next_run_deletes_the_saved_result_a_killed_run_left(w):
    proc = subprocess.Popen([str(SCRIPT), "--force"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=w.tmp, start_new_session=True,
                            env={**w.env, "ACE_FAKE_SAVED_RESULT": "stage1", "ACE_FAKE_AFTER_INIT_SLEEP": "30"})
    path = saved(w)
    wait_for(w.dir / "run" / "stage1.jsonl")
    os.killpg(proc.pid, signal.SIGKILL)
    proc.communicate(timeout=30)
    assert path.exists() and "stage1.jsonl" in raw_left(w)
    p = w.run("--force")
    assert (p.returncode, p.stderr) == (0, "") and gone(path)


def test_keep_keeps_the_saved_result_until_the_next_run_starts(w):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1,stage2", ACE_BRIEF_KEEP="1")
    one, two = saved(w), saved(w, "stage2")
    assert (p.returncode, p.stderr) == (0, "") and one.exists() and two.exists()
    p = w.run("--force")
    assert (p.returncode, p.stderr) == (0, "") and gone(one) and gone(two)


@NOT_ROOT
@pytest.mark.parametrize("env, code, last", [({}, 0, ""), ({"ACE_FAKE_INIT_TOOLS": "ToolSearch,Bash"}, 2, None),
                                             ({"ACE_FAKE_FAIL": "stage1"}, 1, "brief: stage 1 failed (exit 1)\n")])
def test_a_failed_deletion_prints_one_line_still_deletes_the_rest_and_keeps_the_exit_code(w, env, code, last):
    p = w.run("--force", ACE_FAKE_SAVED_RESULT="stage1", ACE_FAKE_SAVED_LOCKED="1", **env)
    path = saved(w)
    try:
        assert p.returncode == code and p.stderr.count(LINE) == 1 and str(w.tmp) not in p.stderr and path.exists() and raw_left(w) == []
        if last is not None:
            assert p.stderr == last + LINE
    finally:
        path.parent.chmod(0o700)


@NOT_ROOT
def test_a_closed_stderr_does_not_keep_the_streams_of_a_run_whose_deletion_failed(w):
    """The failure line comes after the rm: writing it to a pipe that nobody reads kills the shell (SIGPIPE)."""
    read, write = os.pipe()
    os.close(read)
    try:
        p = subprocess.run([str(SCRIPT), "--force"], stdout=subprocess.DEVNULL, stderr=write, cwd=w.tmp, timeout=120,
                           env={**w.env, "ACE_FAKE_SAVED_RESULT": "stage1", "ACE_FAKE_SAVED_LOCKED": "1"})
    finally:
        os.close(write)
    path = saved(w)
    try:
        assert p.returncode == -signal.SIGPIPE and path.exists() and raw_left(w) == [] and free(w)      # the line was tried, after the rm
    finally:
        path.parent.chmod(0o700)


@pytest.mark.parametrize("env, limit", [({}, 7), ({"ACE_FAKE_IGNORE_TERM": "1"}, 7.5)], ids=["stage-ends", "stage-ignores-term"])
def test_a_deletion_that_hangs_after_a_term_is_cut_and_shares_the_grace_with_the_stop(w, env, limit):
    """Grace 5 s. A stage that ignores TERM uses all of it, and the deletion then gets 1 s, not another 5."""
    proc = start(w, ACE_BRIEF_PY=slow_py(w, "saved-results"), ACE_FAKE_AFTER_INIT_SLEEP="30", ACE_BRIEF_KILL_GRACE="5", **env)
    wait_for(w.dir / "run" / "stage1.jsonl")
    began = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 143 and err.endswith(LINE) and time.monotonic() - began < limit and raw_left(w) == [] and free(w)
    assert env or err == LINE          # a KILLed stage also gets bash's own job report first, as before this deletion existed


def test_a_deletion_does_not_hold_the_run_lock_when_the_script_is_killed(w):
    proc = subprocess.Popen([str(SCRIPT), "--force"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=w.tmp,
                            env={**w.env, "ACE_BRIEF_PY": slow_py(w, "saved-results"), "ACE_BRIEF_KILL_GRACE": "60"})
    pid = int(wait_for(w.tmp / "pystep.pid"))          # the deletion at the end of a run; its alarm is 60 s away
    try:
        assert not free(w)                             # the script holds the lock
        proc.kill()
        proc.wait(timeout=30)
        assert alive(pid) and free(w)                  # the deletion goes on, and the next run is not turned away
    finally:
        os.kill(pid, signal.SIGKILL)


def test_a_launcher_that_left_sigalrm_ignored_does_not_stop_a_hanging_deletion_from_being_cut(w):
    """An ignored signal survives exec, so the deletion's perl resets SIGALRM before it sets the alarm."""
    proc = subprocess.Popen([*IGNORE_ALRM, str(SCRIPT), "--force"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=w.tmp,
                            env={**w.env, "ACE_BRIEF_PY": slow_py(w, "saved-results"), "ACE_BRIEF_KILL_GRACE": "3"})
    wait_for(w.tmp / "pystep.pid")
    try:
        out, err = proc.communicate(timeout=25)          # a grace of 3 s cuts both deletions; uncut, each python sleeps 30 s
    finally:
        proc.kill()                                      # nothing to do for a run that ended
    assert (proc.returncode, err) == (0, LINE) and raw_left(w) == [] and free(w)


def test_python_is_not_started_for_a_missing_or_empty_stream(w):
    wrap = after_step(w, "saved-results", f'echo called >> "{w.tmp}/calls"')
    proc = start(w, ACE_BRIEF_PY=wrap, ACE_FAKE_SLEEP="30")          # the stage is stopped before it has printed anything
    wait_for(w.fake / "pid_stage1")
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=30)
    assert proc.returncode == 143 and not (w.tmp / "calls").exists()
    assert w.run("--force", ACE_BRIEF_PY=wrap).returncode == 0
    assert (w.tmp / "calls").read_text() == "called\ncalled\n"          # the two streams of the run, at cleanup; none at its start
