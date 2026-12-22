"""The brief's static check of the operator's allow rules (docs/design/compiler.md 8.x "Brief (as built)"). Not on the hook path; stdlib only.

Stage 1 runs with the operator's own Claude Code settings (D-117), so a `permissions.allow` entry of those files can open a connector tool
the brief's lists do not name. hooks/brief.sh calls this module after the `due` check and BEFORE any model call: `check` reads the settings
files that apply to the run and `refused` judges every entry against the checked-in lists (hooks/brief_allowed_tools.txt, the allowlist, and
hooks/brief_denied_tools.txt, the deny list). The files: `$CLAUDE_CONFIG_DIR/settings.json` when that variable is set (else
`~/.claude/settings.json`), `.claude/settings.json` and `.claude/settings.local.json` under the run cwd, and the macOS managed file
(`/Library/Application Support/ClaudeCode/managed-settings.json`, plus the path in `$ACE_BRIEF_MANAGED_SETTINGS` when set; `--user`, `--managed`
and `--cwd` override each place). `$ACE_BRIEF_TEST_NO_REAL_MANAGED` drops the macOS path for tests, and only beside `$ACE_BRIEF_CLAUDE`. A
relative `$CLAUDE_CONFIG_DIR` is exit 1: claude runs in another directory and would read another file. A missing file is fine. A file that exists but is not a regular file, is over 1,000,000 bytes, is not a JSON
object, or whose `permissions` (an object) or `permissions.allow` (a list of strings) has another type, is refused: the check cannot say what
it allows. No model call, no network.

The rule, per allow entry. An entry that holds `(` must end with `)` once outer Unicode white space and zero-width characters (U+FEFF, U+200B...)
are removed, else it is refused (`Bash(ls),mcp__S`). Then the entry is cut at its first `(` and those outer characters are removed.
A base with `?`, `[`, `]`, `{` or `}` (also after NFKC folding) is refused. An `mcp__` name in its exact lower case: an exact tool `mcp__S__T` is fine when
it is on the allowlist, or the deny list holds that exact name or the whole server `mcp__S`; a server-wide `mcp__S` or `mcp__S__*` is fine ONLY when the
deny list holds `mcp__S` (a per-tool deny does not cover a tool added later, so a server-wide allow on Gmail, Google Calendar or Linear is always refused;
`mcp__S*` is never accepted: as a glob it also matches every server whose name starts with S, an account-suffixed twin included); any other `*` pattern
under `mcp__` is refused, and so is an `mcp__` base with any character a tool name cannot have (`mcp__S__x,mcp__T`). Any other base is ignored ONLY when it is empty or a plain name (an ASCII letter, then ASCII letters, digits or `_`, with at
most one trailing `*`: `Bash(rm *)`, `Read*`, `WebFetch(domain:...)`) that cannot match an MCP tool: its NFKC-casefolded form does not start with `mcp`
and it has no `*` after a literal start that `mcp__` begins with (`m*`). Everything else is refused (`MCP__*`, `*`, `.*`, `Read,mcp__*`, a backslash or
an invisible character inside or before the name). The deny list is the checked-in file plus the operator-local names (`read_local_deny`). Places not read: the `--settings` file itself (hooks/brief-settings.json, checked in), `managed-settings.d/` drop-in files, MDM or plist managed preferences, server-managed (remote) settings, the legacy per-project `allowedTools` in `~/.claude.json`, and settings that a plugin provides.
The list of places Claude Code may take allow rules from is from its documentation and from notes, not from a measurement on this machine.

Output: one JSON line of counts; a refused name is listed only when it is a name of the checked-in lists (or the server of one), any other
operator name is counted in `other`, never printed. Exit 0 ok, 4 refused (2 is what argparse and `uv` use for their own errors), 1 could not check
(a list file that cannot be read).
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

from . import brief_audit as ba

LIMIT = 1_000_000                  # bytes of a settings file
REFUSED_EXIT = 4                    # hooks/brief.sh reads only this code as a refused rule; any other is "could not check"
LOCAL_LIMIT = 100_000              # bytes of the operator-local deny list
MANAGED = "/Library/Application Support/ClaudeCode/managed-settings.json"
SERVER_ALL = re.compile(r"mcp__([^*]+?)__\*")      # `mcp__S__*`, the only server-wide pattern that is accepted (`mcp__S*` also matches a twin `mcp__S_2`)
INVISIBLE = "\ufeff\u200b\u200c\u200d\u2060\u180e"      # not white space to str.isspace, but never part of a rule
PLAIN = re.compile(r"[A-Za-z][A-Za-z0-9_]*\*?")      # the only form of a base that is not an `mcp__` name (the empty base aside)
LOCAL_NAME = re.compile(r"mcp__(?:(?!__).)+(?:__.+)?")      # `mcp__<server>` or `mcp__<server>__<tool>`: a server with no `__`, never empty


def _strip(text: str) -> str:
    """Outer Unicode white space and zero-width characters removed."""
    i, j = 0, len(text)
    while i < j and (text[i].isspace() or text[i] in INVISIBLE):
        i += 1
    while j > i and (text[j - 1].isspace() or text[j - 1] in INVISIBLE):
        j -= 1
    return text[i:j]


def _base(entry: str) -> str:
    """The rule: the text before the first `(`, outer blanks and zero-width characters removed."""
    return _strip(entry.split("(", 1)[0])


def _norm(base: str) -> str:
    return unicodedata.normalize("NFKC", base)


def could_match(base: str) -> bool:
    """True for a rule that is an `mcp__` name, looks like one in another case or width, or has a `*` whose literal start `mcp__` begins with."""
    folded = _norm(base).casefold()
    star = folded.find("*")
    return folded.startswith("mcp") or (star >= 0 and "mcp__".startswith(folded[:star]))


def refused(entry: str, allowed: set, denied: set) -> bool:
    """True when the allow entry could permit an MCP tool that is neither on the allowlist nor covered by the deny list (see the module doc)."""
    if "(" in entry and not _strip(entry).endswith(")"):
        return True                                                # `Bash(ls),mcp__x`: something follows the rule that was judged
    base = _base(entry)
    norm = _norm(base)
    if any(c in norm for c in "?[]{}"):
        return True                                                # a glob class or a wildcard the check does not model
    if not base.startswith("mcp__"):
        # `Read*`, `Bash` and the empty base are not MCP rules; `MCP__*`, `mcpx`, `m*`, `*`, `Read,mcp__*`, `.*`: refused
        return bool(base) and (not PLAIN.fullmatch(base) or could_match(base))
    if "*" in norm:
        m = SERVER_ALL.fullmatch(base)
        return not (m and "__" not in m.group(1) and "mcp__" + m.group(1) in denied)
    if not ba.NAME.fullmatch(base):
        return True                                                # `mcp__S__x,mcp__T`: more than one name, or no name at all
    server, sep, _ = base[5:].partition("__")
    if sep:
        return not (base in allowed or base in denied or "mcp__" + server in denied)
    return base not in denied


def read_local_deny(path, allowed: set) -> list:
    """The names of the operator-local deny list, in order and without repeats; ValueError when the file cannot be trusted: not a regular file (a
    symlink is not), over LOCAL_LIMIT bytes, a line the strict list reader refuses, no name at all, a name that is not `mcp__<server>` or
    `mcp__<server>__<tool>` (it would deny nothing), or a name that is on the allowlist (or the whole server of an allowlisted tool): that
    would silently break the brief's own reads."""
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_size > LOCAL_LIMIT:
        raise ValueError("local deny file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise ValueError("local deny file")
        raw = fh.read(LOCAL_LIMIT + 1)
    if len(raw) > LOCAL_LIMIT:
        raise ValueError("local deny size")
    names = list(dict.fromkeys(ba.name_lines(raw)))
    if not names or any(not LOCAL_NAME.fullmatch(n) or n in allowed or any(a.startswith(n + "__") for a in allowed) for n in names):
        raise ValueError("local deny names")
    return names


def entries(path: Path):
    """The allow entries of one settings file, or None when the file is missing; ValueError when it exists but cannot be judged. OSError for a
    regular file that cannot be read."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except NotADirectoryError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > LIMIT:
        raise ValueError("file")
    with open(path, "rb") as fh:
        raw = fh.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("size")
    data = ba.jl(raw.decode("utf-8", "replace"))
    perms = data.get("permissions", {}) if isinstance(data, dict) else None
    allow = perms.get("allow", []) if isinstance(perms, dict) else None
    if not isinstance(allow, list) or not all(isinstance(x, str) for x in allow):
        raise ValueError("shape")
    return allow


def check(files: list, allow_path, deny_path, local=()) -> dict:
    """{"ok": bool, "files": N read, "entries": N, "mcp": N entries that could match an MCP tool, "refused": [names of the checked-in lists],
    "other": N refused entries that are not, "malformed": N}. OSError/ValueError when a list file cannot be read."""
    allowed, checked_in = ba.allowed_names(allow_path), ba.allowed_names(deny_path)
    denied = checked_in | set(local)                                  # the local names count as denied but are never shown
    listed = allowed | checked_in | ba.allowed_names(ba.HOOKS / "brief_connector_tools.txt")
    shown = listed | {"mcp__" + n[5:].partition("__")[0] for n in listed if n.startswith("mcp__")}
    r, names = {"files": 0, "entries": 0, "mcp": 0, "other": 0, "malformed": 0}, set()
    for f in files:
        try:
            found = entries(Path(f))
        except ValueError:
            r["files"] += 1
            r["malformed"] += 1
            continue
        if found is None:
            continue
        r["files"] += 1
        r["entries"] += len(found)
        for e in found:
            base = _base(e)
            r["mcp"] += could_match(base)
            if refused(e, allowed, denied):
                if base in shown:
                    names.add(base)
                else:
                    r["other"] += 1
    return {"ok": not (names or r["other"] or r["malformed"]), **r, "refused": sorted(names)}


def settings_files(user=None, managed=None, cwd=None) -> list:
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    if config and not os.path.isabs(config):
        raise ValueError("relative CLAUDE_CONFIG_DIR")      # claude runs from another directory: this check would read another file
    base = Path(config) if config else Path(os.path.expanduser("~")) / ".claude"
    project = Path(cwd or ".") / ".claude"
    extra = os.environ.get("ACE_BRIEF_MANAGED_SETTINGS")
    # the switch is for tests only and needs a named claude beside it: a stray variable in a real run must not hide the real file
    test = os.environ.get("ACE_BRIEF_TEST_NO_REAL_MANAGED") and os.environ.get("ACE_BRIEF_CLAUDE")
    real = [] if test else [Path(MANAGED)]
    managed_files = [Path(managed)] if managed else real + ([Path(extra)] if extra else [])
    return [Path(user) if user else base / "settings.json", project / "settings.json", project / "settings.local.json", *managed_files]


def main(argv=None) -> int:
    ap = ba.OneLineParser(prog="python -m ace_playbook.compile.brief_allow")
    ap.add_argument("--allow", required=True)
    ap.add_argument("--deny", required=True)
    for opt in ("--cwd", "--user", "--managed", "--local-names"):      # --local-names: comma-joined, already validated by `brief local-deny`
        ap.add_argument(opt)
    a = ap.parse_args(argv)
    try:
        local = a.local_names.split(",") if a.local_names else ()
        r = check(settings_files(a.user, a.managed, a.cwd), a.allow, a.deny, local)
    except (OSError, ValueError, RecursionError) as e:
        print(f"brief: {type(e).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(r))
    return 0 if r["ok"] else REFUSED_EXIT


if __name__ == "__main__":
    sys.exit(main())
