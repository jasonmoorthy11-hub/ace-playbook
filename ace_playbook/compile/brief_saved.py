"""The tool results Claude Code saves to disk during the brief's model calls (docs/design/compiler.md 8.x "Brief (as built)"). Stdlib only.

`--no-session-persistence` does not stop them: a large connector result was seen saved as `<claude config dir>/projects/<folder of the run
cwd>/<session id>/tool-results/<file>.txt`, outside the run directory. hooks/brief.sh deletes them with `brief saved-results <stream> --delete`
before it deletes the stream that names the sessions. No model call, no network; no name or path is ever printed.

The session ids are the `session_id` of the stream's `system`/`init` events and of nothing else (a model writes the other events), and only a
full lower-case UUID counts. For each id only `<config dir>/projects/*/<id>/tool-results/` is looked at, and only the regular files and symlinks
directly in it are found or deleted; after a deletion, anything still in that folder (a subfolder, say) is a failure. The project, id and
`tool-results` levels are opened relative to their parent with O_NOFOLLOW, so a symlink there is not followed; the config dir and `projects` are
the operator's own and may be symlinks.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat

from . import brief_audit as ba

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
NO_FOLDER = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)      # nothing there, or a file or a symlink where a folder would be


def session_ids(stream) -> list:
    """The session ids of a stream file; none for a stream that is missing, is not a regular file (a read could block) or has no init event."""
    try:
        if not stat.S_ISREG(os.stat(stream).st_mode):
            return []
    except FileNotFoundError:
        return []
    found = (e.get("session_id") for e in ba.events(stream) if e.get("type") == "system" and e.get("subtype") == "init")
    return sorted({s for s in found if isinstance(s, str) and UUID.fullmatch(s)})


def config_dir() -> str:
    """$CLAUDE_CONFIG_DIR when set and not empty, else ~/.claude; ValueError when it is not absolute (claude runs in another directory)."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    if not os.path.isabs(base):
        raise ValueError("relative config dir")
    return base


def _session(projects: int, project: str, sid: str, delete: bool):
    """(found, deleted, failed) of `<project>/<sid>/tool-results` below the open `projects` directory."""
    fds, found, deleted, failed = [projects], 0, 0, False
    try:
        for name in (project, sid, "tool-results"):
            try:
                fds.append(os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
            except OSError as e:
                if e.errno in NO_FOLDER:
                    return 0, 0, False
                raise
        for name in os.listdir(fds[-1]):
            try:
                mode = os.stat(name, dir_fd=fds[-1], follow_symlinks=False).st_mode
                if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                    continue
                found += 1
                if delete:
                    os.unlink(name, dir_fd=fds[-1])
                    deleted += 1
            except FileNotFoundError:
                pass                                        # gone on its own: nothing is left of it
            except OSError:
                failed = True
        if delete:
            failed = failed or bool(os.listdir(fds[-1]))    # a subfolder, a pipe or a late file: not all of it is gone
            for name, parent in (("tool-results", fds[-2]), (sid, fds[-3])):
                try:
                    os.rmdir(name, dir_fd=parent)           # only an empty folder goes
                except OSError:
                    break
        return found, deleted, failed
    except OSError:
        return found, deleted, True                         # a folder that cannot be opened or listed: what it holds is not known
    finally:
        for fd in fds[1:]:
            os.close(fd)


def sweep(ids: list, base: str, delete: bool):
    """(found, deleted, failed) over every project folder under `<base>/projects`; OSError when that folder cannot be listed."""
    try:
        projects = os.open(os.path.join(base, "projects"), os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return 0, 0, False
    try:
        rows = [_session(projects, project, sid, delete) for project in os.listdir(projects) for sid in ids]
    finally:
        os.close(projects)
    return sum(r[0] for r in rows), sum(r[1] for r in rows), any(r[2] for r in rows)


def run(stream, delete: bool) -> int:
    """The verb: prints `{"files": N, "deleted": N}`; 1 when a found file could not be deleted, a `tool-results` folder is not empty after
    a deletion, or the stream, the config dir or a folder cannot be read; else 0."""
    found, deleted, failed = 0, 0, False
    try:
        ids = session_ids(stream)
        if ids:
            found, deleted, failed = sweep(ids, config_dir(), delete)
    except (OSError, ValueError):          # the message of an OSError holds a path: it is not printed
        failed = True
    print(json.dumps({"files": found, "deleted": deleted}))
    return 1 if failed else 0
