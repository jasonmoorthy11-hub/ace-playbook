# Installing the hooks (manual, nothing is installed for you)

This repository never writes to your Claude Code configuration directory: no installer,
no symlinks, no edits. You wire the hooks in yourself, after reading this page and the
scripts they point to. All of them fail open (exit 0 on any error) and never print secrets.

Requirements: `python3` 3.12 or newer on the hook's `PATH` (override with `ACE_PYTHON`),
and a checkout of this repo. No Python packages are needed at runtime.

## 1. Choose paths

```sh
export ACE_PLAYBOOK_HOME="$HOME/src/ace-playbook"        # your checkout
mkdir -p "$HOME/.config/ace-playbook"
cat > "$HOME/.config/ace-playbook/config.json" <<'JSON'
{
  "data_dir": "~/.local/share/ace-playbook",
  "transcripts_root": "~/.claude/projects",
  "api_key_path": "~/.config/ace-playbook/anthropic_api_key",
  "engagements_path": "~/.config/ace-playbook/engagements.json"
}
JSON
```

`transcripts_root` is only read (by the nightly sweep). `api_key_path` is a file holding a
key for a dedicated, spend-capped API workspace; it is read by the reflector and never
logged. Without it the reflector skips and says so in `reflect.log`. All other config keys
are in `ace_playbook/config.py`.

Make the scripts executable if your checkout lost the bit: `chmod +x "$ACE_PLAYBOOK_HOME"/hooks/*.sh`.

## 2. Add these entries to your user-level `settings.json`

Merge into the existing `"hooks"` object; do not replace it. Put them in user settings,
not project settings: a SessionEnd hook defined by a plugin cannot raise its timeout, and
project-scoped hooks run for every clone you open.

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume|clear|compact|fork",
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/src/ace-playbook/hooks/sessionstart.sh",
            "timeout": 10,
            "onFailure": "continue"
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "matcher": "clear",
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/src/ace-playbook/hooks/sessionend.sh",
            "timeout": 5,
            "onFailure": "continue"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/src/ace-playbook/hooks/stop_citation_ledger.sh",
            "timeout": 5,
            "onFailure": "continue"
          }
        ]
      }
    ]
  }
}
```

Why these values:

- **SessionStart** re-runs on `compact` as well as `startup`, `resume` and `clear`, because the
  injected block is part of the context that compaction rewrites. The block is at most 7,000
  characters; the hook output cap is 10,000. `timeout: 10` is generous: the hook reads a local
  SQLite file and a JSONL ledger.
- **SessionEnd** has a default budget of 1.5 seconds, which a per-hook `timeout` raises (up to
  60 s) only for hooks defined in user settings. `sessionend.sh` does no cleaning, scrubbing or
  API work: it appends one line to `queue.jsonl` and exits. The matcher `clear` is the seam
  where a rollforward-and-clear workflow ends a session; add `other` or `logout` if you also
  want those reflected. The nightly sweep catches anything the trigger missed.
- **Stop** receives `last_assistant_message`, so citations are read from the hook payload rather
  than from the transcript file, which can lag behind the live conversation.
- **onFailure.** `"continue"` is deliberate for all three: a broken lesson store should never
  block a session (stage-1 hooks never block; stage-2 shadow hooks block only a proposal the
  operator promoted to block mode after the observe/warn ladder, see docs/design/compiler.md).
  `"block"` makes a crashed, missing or timed-out hook stop the event, which is right for a
  security gate but wrong for context injection. `onFailure` has no effect on `Stop` or
  background hooks, and SessionEnd has no decision control, so the field there is documentation
  of intent.

The three session hooks set `PYTHONPATH` to the repo only and ignore any `PYTHONPATH` in the operator's environment; an `ACE_PLAYBOOK_HOME` that is not an
absolute path to the repo (relative, holding `:` or a newline, or without the package) is refused (the hook then does nothing) (see LIMITATIONS.md).

Optional but recommended: a `ConfigChange` hook of your own that logs edits to settings, hooks
and skills, so any change to the hooks above is visible. This repo does not ship one.

## 3. Check it by hand before trusting it

```sh
cd "$ACE_PLAYBOOK_HOME"
export ACE_PLAYBOOK_CONFIG="$HOME/.config/ace-playbook/config.json"

echo '{"session_id":"test-1","cwd":"'"$PWD"'","source":"startup"}' | hooks/sessionstart.sh
echo '{"session_id":"test-1","transcript_path":"/tmp/none.jsonl","reason":"clear"}' | hooks/sessionend.sh
echo '{"session_id":"test-1","last_assistant_message":"used [L-00000000]"}' | hooks/stop_citation_ledger.sh
python3 hooks/nightly_sweep.py --dry-run --offline-dry-run
```

With an empty store, `sessionstart.sh` prints nothing. Add a lesson with a pinned status (see
`python -m ace_playbook.store --help`) and it prints a JSON object whose `additionalContext` is
the advisory block. In stage 1 only pinned lessons are injected.

## 4. Nightly sweep (launchd)

```sh
cp hooks/com.example.ace-playbook-nightly.plist "$HOME/Library/LaunchAgents/com.example.ace-playbook-nightly.plist"
# edit the file: replace __ACE_PLAYBOOK_HOME__, __ACE_CONFIG_FILE__, __ACE_DATA_DIR__ with absolute
# paths (launchd does not expand ~ or $HOME) and rename the Label to something you own
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.example.ace-playbook-nightly.plist"
launchctl print "gui/$(id -u)/com.example.ace-playbook-nightly" | head
```

The nightly job also runs the offline compiler pass (`compile offline`: detector events, label pre-fill, demotions) before the
reflection step; it makes no API call, so `--dry-run` only affects the reflection step (use `--offline-dry-run` to make the pass
write nothing, or `--no-offline` to skip it).

**Upgrade note.** A nightly job already started with `--dry-run` now also writes offline data (`detector_events.jsonl`, auto
labels, demotions, evasion candidates, `shadow_state` cleanup) and still makes no API call. Add `--offline-dry-run` to keep
the whole job read-only. When the offline pass raises or reports errors, `nightly_sweep.py` records a health failure (see
`--health` below) even under `--dry-run`, because that pass is not a dry run unless `--offline-dry-run` is given.

The sweep reflects up to 20 transcripts per run that are idle for an hour, larger than 2 KB, not
in a subagent folder, and have no entry in `reflections.jsonl`. Each reflection is one Haiku 5.5
call; usage is written to the ledger and the log. Remove the job with
`launchctl bootout "gui/$(id -u)/com.example.ace-playbook-nightly"`.

Each run without `--dry-run`, and each `--dry-run` night whose offline pass is real, writes
`health.json` (0600) to the data directory: last run time, `ok`, `consecutive_failures` and a
scrubbed `last_error`. A night counts as failed on an exception, an API error (including a spend
or usage cap), a missing key or a delta log that fails verification. Under `--dry-run` the record
reflects the offline pass and the script itself only: a real, clean offline pass records `ok` (the
nightly ran), a failing pass or a crash records the failure, and reflection-side failures (key,
cap, API) are not seen; `--dry-run` together with `--offline-dry-run` or `--no-offline` leaves the
record untouched. Check it with
`PYTHONPATH="$ACE_PLAYBOOK_HOME" python3 -m ace_playbook.inject --health` (prints
`no health record` before the first run). After 3 failures in a row the SessionStart block adds
one line telling you to read the reflect log (`reflect.log`) in the data dir.

**Optional notes in `compile status` (`backup`, `brain drift`, `acewatch`).** Three config keys name check scripts of your own (`~` is
expanded; the config loader only checks that the value is a non-blank string, so a moved or deleted script never breaks a loader):

```json
"backup_check": "~/path/to/ace_backup.sh",
"brain_check": "~/path/to/sync.sh",
"acewatch_check": "~/path/to/acewatch_check.sh"
```

`acewatch_check` is the operator-side status line of the sandboxed watcher (`docs/watch/SANDBOX.md`, "The operator-side status line"): `/var/acewatch` is
readable by `acewatch` only, so your own `compile status` cannot show it. `hooks/acewatch/acewatch_check.sh` is a sample (copy it out of the checkout,
edit its three variables, add the one sudoers line it documents yourself): it prints `acewatch open N  leads N  oldest <age>  last scan <age>`
(or `acewatch none` / `acewatch disabled`). The code takes any first line under the rules below; a failure shows `acewatch check failed`.

Each night, before the sweep, `nightly_sweep.py` runs each configured script as `<script> --check` (20 s limit, only `PATH` and `HOME` in its
environment), keeps the first line it prints (80 characters at most) and stores it in `health.json` under `notes`; `compile status` then
shows it in its `notes:` line, for example `backup 7h`, `backup missing`, `brain drift: 0 files (1 skipped, 16 entropy)` or `acewatch open 3  leads 1 
oldest 2d  last scan 4h`. `compile status` shows only the first four nightly
notes (the arm notes come first), so two arm notes plus a backup and a brain note push the acewatch note out of that line; it is still in
`health.json`. The line is
whatever your script prints, so print no path (a line with a `/` is dropped). A script that is missing or not a regular file, exits non-zero, times
out, prints nothing or starts its
first word with a `:`-bearing token such as `silent:x` shows `backup check failed`, `brain check failed` or `acewatch check failed`, with no detail. A
failing note never
fails the night. Leave both keys out and nothing changes.

## 5. Optional: git pre-commit scrub

To scan staged files in a repository before every commit (this touches only that repo's
`.git/hooks`, never your Claude Code configuration):

```sh
ln -s "$ACE_PLAYBOOK_HOME/hooks/pre-commit-scrub.sh" .git/hooks/pre-commit
```

It runs `python -m ace_playbook.scrub check --mode pre-commit --staged` and fails closed. The
same check runs in this repo's CI.

## 6. Uninstall

Delete the three hook entries from `settings.json` and boot out the launchd job. Your data
directory is plain files (`deltas.jsonl` is the source of truth); delete or keep it.

## 7. Stage 2 shadow hook (observe, warn, block)

Optional, and separate from the three hooks above. `hooks/shadow.sh` evaluates the proposals you
approved (see `docs/design/compiler.md`, section 7) against each Bash call and records what **would**
have fired. In observe mode it prints nothing, changes nothing and never blocks: the wrapper does not
`exec` Python and always exits 0 (exit 2 would mean "block" to Claude Code), and Python runs isolated
(`-I`, plus `-P` where it exists) from `$ACE_PLAYBOOK_HOME`, so a `json.py` in the project you are
working in is never imported. It works on the system Python 3.9 too (no `-P` there).

Approve a proposal first, by hand at a terminal (nothing else can do it):

```sh
cd "$ACE_PLAYBOOK_HOME"
python3 -m ace_playbook.compile propose --lesson L-xxxxxxxx --detector rm_rf_nonscratch
python3 -m ace_playbook.compile approve P-xxxxxxxx --mode observe    # lists provenance, asks y/N on /dev/tty
# (a lesson whose evidence is migrated legacy text prints a banner and asks a second y/N)
```

A lesson whose evidence is migrated legacy text first needs
`python3 -m ace_playbook.compile label --incident --lesson L-xxxxxxxx --session <id>`, which shows the incident
and asks y/N on /dev/tty; only then does `propose` have a card for it.

To label shadow fires, run `python3 -m ace_playbook.compile label --queue [--limit N]` at a terminal: one blind card per unlabelled fire, oldest first
(`--all` also offers the fires of retired proposals).

Then add these two entries to
the same `"hooks"` object of your user-level `settings.json` (adjust the path to your checkout):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/ace-playbook/hooks/shadow.sh pre",
            "timeout": 5,
            "onFailure": "continue"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/ace-playbook/hooks/shadow.sh stop",
            "timeout": 5,
            "onFailure": "continue"
          }
        ]
      }
    ]
  }
}
```

The `Stop` entry goes next to the existing citation hook. In this step it does nothing yet: no approvable
proposal names a `Stop` event, so the script finds nothing to evaluate and exits. Register it only if you
want the wiring in place for later.

What it writes, all under `data_dir` and mode 0600: `shadow.jsonl` (append-only, one row per fire:
`ts`, `proposal_id`, `lesson_id`, `mode`, `event`, `tool_name`, `session` (a 16-character hash),
`payload_sha256`, `would_fire`, `cause` (`detector` or `truncated`), `tier`; never the command text; `mode` is `disabled` while the kill file
exists), `approvals.jsonl` (hash-chained, one row per approval), `shadow.log` (one type-only line per
skipped proposal or error, capped at 1 MB), `shadow_state/` (per-session detector state, hashed file
names) and `proposals/approved/` (your approved copies). Every call re-validates each approved proposal
from disk; a missing, edited, oversize or symlinked file is skipped and its id is logged. A payload over 256 KiB is not skipped: it logs
`error:oversize` and fires every applicable proposal with `on_truncated: "fire"` (all block-capable ones) as a `truncated` row, so in block mode
padding a command past the cap gets it denied, not waved through.

**Warn and block.** A proposal reaches `warn` only through `python3 -m ace_playbook.compile approve P-xxxxxxxx --mode warn`, at
a terminal, after at least 14 days in observe with at least 5 true positives you labelled yourself (`compile label --tp`)
and no false positive; the command lists every counted fire and label, checks the rules again on current code and asks
`y/N`. In warn mode the hook still records the fire and prints the stored message on stderr (a debug-log echo), and it also
prints one `hookSpecificOutput.additionalContext` JSON object on stdout, which is the only channel the model sees on exit 0
(it arrives as a system reminder next to the tool result). `--mode block --opus-reviewed <sha>` repeats the rules in warn
for strong detectors that allow it and makes the hook answer `permissionDecision: "deny"`, which stops the tool call; a
block wins over any warn in the same call. Every approval is a row in the hash-chained `approvals.jsonl`; the hook runs a
`warn` or `block` copy at that mode only while the newest row for it carries the same hash and mode. A copy edited by hand
(or with no row, or with a broken `approvals.jsonl`) falls back to observe and logs `approvals:<id>:missing`, `:mismatch` or
`approvals:chain_broken` in `shadow.log`; a hand edit of the copy alone never enforces. A demotion (a row in `demotions.jsonl` from the nightly pass) lowers the proposal until you approve it again at the terminal: `approve --mode observe` lifts every older row and restarts the ladder, and a revoked proposal is skipped (`skipped:P-xxxxxxxx:revoked`). Row numbers in the chain messages (`approvals.jsonl`, `demotions.jsonl`, `labels.jsonl`) count from 1. If `approve --mode warn` reports a `forged label` (a label with no fire row in `shadow.jsonl`), restore the missing shadow row or truncate `labels.jsonl` to the row before the forged one and re-label; if it reports `copy not backed by the approvals chain`, run `approve --mode observe` to record the copy.

**Chain key (optional, recommended before warn or block).** `approvals.jsonl` and `demotions.jsonl` are plain hash chains until you create a
key. At a terminal, with `ACE_PLAYBOOK_KEYED` NOT set in that shell, run `uv run python -m ace_playbook.compile keygen`. It runs on a
never-keyed install only (no key file, no `chain_heads.json`, no flag): it lists every row of `approvals.jsonl` and `demotions.jsonl` it will
re-seal, asks y/N (it holds both chain locks from the one read of the files to the last replace, so a file swapped while the prompt is open
cannot change what is sealed), then writes 32 random bytes as 64 hex characters to the file `chain_key_path` names in `config.json`. There is no default key path (a
config that names no key reads none): if the line is missing, keygen proposes `chain_key` beside the config file, says so in the prompt
and, on y, writes `"chain_key_path": "~/..."` into `config.json` itself first (atomic, 0600, every other key kept), so you add no line by
hand; an install whose config already names the key is unchanged, `--rehead` never writes the config, and an explicit `"chain_key_path": null`
is left alone (keygen refuses). The key file is mode 0600; if the directory is missing it is created 0700, an existing directory keeps its mode, so make it private yourself; it never
overwrites a key and prints only the path). Next to the key it keeps byte-for-byte copies of both chains as they were
(`approvals.jsonl.bak`, `demotions.jsonl.bak`, 0600): keep them, they are your record of the pre-keygen state. READ EVERY `warn` AND `block`
ROW in the listing against your own record of what you approved before answering y: a row you did not approve is sealed like any other (this is
the one residual of deleting both the key and the heads file, then writing rows). A line "row N onward does not verify and will be kept as is"
means that tail stays byte for byte after the sealed rows. It then re-seals both chains in place:
every row becomes a `v: 2` row hashed with HMAC-SHA256 under the key (same content and order, `prev_hash` relinked; a tail that does not verify is
kept as it is and named before the prompt), and it writes `chain_heads.json` beside the key, the signed last hash of each chain. If keygen fails it puts
the chains back and removes the key and the copies, so you can run it again. From then on only `v: 2` rows verify, every `approve`, `unapprove`,
ladder step and nightly demotion appends a `v: 2` row and moves its head, and a `v: 1` row (a chain rewritten as plain hashes) is a broken chain. An install counts as KEYED when the key file or
`chain_heads.json` exists (any file type), a chain holds a `v: 2` row, or the environment variable `ACE_PLAYBOOK_KEYED=1` is set (`keygen` refuses on all of these); a keyed install without a usable key
(deleted, mode other than owner-only, wrong owner) has both chains broken: the hook runs observe, logs `chain_key:missing` once, and `approve`,
`unapprove`, the ladder and the nightly pass refuse to write and print the restore message (restore the key file from your backup, or move
the unusable key file away, delete `approvals.jsonl`, `demotions.jsonl` and `chain_heads.json`, unset the flag in that shell and run `keygen`
again, re-making every approval); `unapprove` still removes the approved copy. A config with no `chain_key_path` line names no key, so with
the flag set, a `chain_heads.json` beside that config file, or a `v: 2` row in `approvals.jsonl` or `demotions.jsonl`, both chains are broken
(`chain_key:missing`), never a silent v1 rule. **Upgrading:** add `"chain_key_path": "~/.config/ace-playbook/chain_key"` (or wherever your key
is) to `config.json` BEFORE you take the first release that requires `chain_key_path` (installs from before 2026-10-21 relied on a default key path); a keyed install
without that line fails closed (observe, `chain_key:missing`, writers refuse) until you add it. A
cut or rolled-back chain is `approvals:head_mismatch` or `demotions:head_mismatch`; a missing or forged heads file breaks both chains
(`chain_heads:missing`). Back the key file up with your other secrets: losing it breaks both chains. On a keyed install `keygen` refuses
(there is no resume and no overwrite), because re-sealing plain v1 rows there would sign a forgery under a new key.

**The flag (recommended second marker).** Set `ACE_PLAYBOOK_KEYED=1` for the shadow hook so that removing the key file and the heads file
does not turn the install back into an unkeyed one. Claude Code runs a hook `command` through a shell (the entries above already rely on
`$HOME` expanding), so the portable form is an assignment in front of the command in your user-level `settings.json`:

```json
{ "type": "command", "command": "ACE_PLAYBOOK_KEYED=1 $HOME/ace-playbook/hooks/shadow.sh pre", "timeout": 5, "onFailure": "continue" }
```

(use the same prefix on the `stop` entry; `hooks/shadow.sh` passes its environment through unchanged, and a test checks that). Also export it
in your own shell profile (`export ACE_PLAYBOOK_KEYED=1`) once `keygen` has run, so `approve`, `unapprove` and the ladder fail safe if the key
is moved away, and the example launchd plist in section 4 carries it commented out: uncomment it after keygen has run. Set it only AFTER the first `keygen` (keygen refuses
while it is set, and until a key exists the nightly pass would report an error for its demotion stage). A config with `"chain_key_path": null`
means no key, which is only safe on a never-keyed install: with the flag set, a `chain_heads.json` beside the config or a `v: 2` row in a
chain, both chains are broken (`key_missing`, fail closed), so keep the path set. The settings file
sits behind a stronger consent gate than the data dir, but `shadow.sh` and the `ace_playbook` package live in a checkout the agent can write, so
the flag raises the bar and the permission layer below remains the real boundary.

The key is readable by your user, so by the agent too. A keyed chain proves that its writer read, replaced or redirected the key (the key file,
its directory, or `chain_key_path` in `config.json`), so put all of `~/.config/ace-playbook` out of the agent's reach with deny rules in your
user-level `settings.json`. The form is the home-relative one from the Claude Code permissions reference (`~/path`; the absolute form is a
`//` prefix followed by the full path from the filesystem root and spells out your username, the single-slash form is relative to the settings
file):

```json
{ "permissions": { "deny": [
  "Read(~/.config/ace-playbook/**)",
  "Read(~/.config/ace-playbook)",
  "Edit(~/.config/ace-playbook/**)"
] } }
```

The kill file `data_dir/proposals/DISABLED` (below, "Remove it") and the approved copies in `data_dir/proposals/approved/` live in the data directory,
which the agent's user can write too. Since S-1 the kill file is visible (rows with `mode: "disabled"`, a `disabled:kill_file` line in `shadow.log`, `kill_file`
in the `compile status` notes, `DISABLED` on the status line) but it is not prevented, so add the same three rules for your `data_dir/proposals`
(for the default data directory `~/.local/share/ace-playbook/proposals`; the `compile` commands you run in a terminal are not affected).

There is no `Write(...)` rule: the permissions reference checks file rules against Read and Edit only, a `Write(...)` rule is never consulted
(and Claude Code warns about it at every start), and a Read deny already blocks Edit, Write and file creation on the path (Claude Code 2.1.228
and later). The bare-directory rule covers the directory itself (listings, `@`-mentions). These rules stop the Read, Edit and Write tools
(and, per the permissions reference, a symlink that points into the directory) and the recognised file commands in Bash (`cat`, `head`, and
`<`/`>` redirects). They do not stop every
shell command. If you run a guard hook that matches substrings of command text, it may refuse a command that names the key but it does not catch
`cd ~/.config/ace-playbook; mv chain_key x`; add Bash deny rules of your own if you want that closed, and edit `settings.json` with an editor
rather than a shell one-liner. What this setup still does not close: a same-user process outside the permission layer, deleting both the key
file and the heads file without the flag set (the install falls back to the unkeyed v1-only rule), and restoring an old chain together with its
old heads file. Heads do close a cut tail and a rollback of the chain alone. With a key, deleting `approvals.jsonl` or `demotions.jsonl`
disables rather than promotes; before `keygen`, deleting `demotions.jsonl` lifts its caps.

*Repair, interrupted keygen.* If the key is present but `chain_heads.json` is not, `keygen` refuses to run again and says which case you are in.
(1) Both chains verify under the key (the heads file was deleted or lost): run `uv run python -m ace_playbook.compile keygen --rehead`, which lists
what changed and asks. Do NOT restore from the `.bak` files then: that would silently roll back every revocation and demotion made since keygen.
(2) A chain is still plain v1 (keygen was killed between the two replaces): delete the key, restore both chains from the `.bak` files in the key
directory, delete the `.bak` files, and run keygen again.

*Repair.* A broken chain (`approvals.jsonl chain broken at row N`) is repaired by hand: truncate the file to its last complete line before the
bad row. After a truncation you authorised, after a crash between an append and its head write (`head_mismatch`), or after restoring a chain
from a backup, run `uv run python -m ace_playbook.compile keygen --rehead` at a terminal: it needs the existing key, verifies both chains with it
(it refuses while one is still broken), holds the chain locks, and for each chain prints what differs from the OLD heads: `old head not found:
rows were removed or replaced after row N` (with the rows the chain now ends with), or the rows added after the old head (normal after an
interrupted append), or that the old heads file is missing (removed rows cannot be listed: compare with a backup before answering y). Inspect the listed rows before answering y: it asks on the terminal, there is no
`--yes`, and only then does it write the heads and print their two hashes. A row that someone cut is not listed (it is gone); the message
that your old head is no longer in the chain is the signal. Do not hand-write rows.

After a detector change, re-propose and re-approve that detector's proposals only: an edit inside one detector's own `fire` body retires only that
detector's proposals, while any other edit to `detectors.py` or `catalogue.py` (any row's registry fields, a shared helper, an import, a decorator or
signature, `evaluate`, `advance`, a new detector) or to `events.py`, `shell.py`, `grammar.py` or `textrules.py` retires every approved
proposal (see LIMITATIONS.md).
One-time migration: the release that introduced the per-detector hash made every proposal written before it stale at once (`compile
validate` says "catalogue source_sha256 is stale", the hook logs `skipped:P-xxxxxxxx:invalid:schema`, and the nightly pass records a `source_sha256`
demotion), so re-propose and re-approve each live proposal once.

Detector v2 (2026-10-29: `rm_rf_nonscratch` proves three exact scratch shapes over the raw command text, D-209; `compile/grammar.py` is
hashed with the catalogue) was such an edit: it retired P-f9407d6c, so the operator re-proposes it and approves the new id in observe. The new proposal carries
its contract worlds (`compile/contracts.py`).

Two things to know. The matcher is `Bash` only, narrower than the design's list (no approvable proposal
looks at Read, Edit or Write yet, and every extra matcher is another Python start per call). And Python
writes bytecode into `__pycache__` folders inside `$ACE_PLAYBOOK_HOME` the first time it imports the
package (`-I` does not stop that); set `PYTHONDONTWRITEBYTECODE=1` in the hook's environment if you want
the checkout left untouched.

Check it by hand: `echo '{"session_id":"t1","tool_name":"Bash","tool_input":{"command":"rm -rf /w/src"}}'
| hooks/shadow.sh pre` prints nothing; `shadow.jsonl` gains a row only if an approved proposal matches.

**Remove it.** Delete the two entries from `settings.json`. To stop the hook from warning and blocking without touching settings,
create `data_dir/proposals/DISABLED` (any content) or run `python3 -m ace_playbook.compile unapprove
P-xxxxxxxx` at a terminal. The kill file mutes the hook but does not hide it: the hook keeps evaluating, writes its rows with
`mode: "disabled"`, logs `disabled:kill_file` (once per 8 KiB of `shadow.log`), `compile status` lists `kill_file` in its heartbeat notes and the
status line and the menu-bar plugin print `DISABLED`. Remove the file to arm the gate again.
`shadow.jsonl`, `shadow.log` and `shadow_state/` are plain files you can delete.

**Regression check.** `python3 -m ace_playbook.compile replay-synthetic` feeds the frozen invented corpus through the evaluator
(a throwaway state directory), writes `data_dir/shadow.synthetic.jsonl` (never `shadow.jsonl`; `--out` inside `data_dir` is refused unless it is that file) and exits 1 if any expected outcome
differs; `compile report` then prints the synthetic table apart from the private one.

**Arm analysis.** Every shadow row now carries `arm` (from the private `shadow_seed`; `unassigned` until the seed and `arm_rate` are set) and
`agent_id_present`; a failed write of the warn echo (stderr) or of the stdout decision, including the flush of a block-buffered pipe, is logged as
`error:delivered:<Type>` in `shadow.log` (a write the harness never reads is not a failure the hook can see). The phase marker
`data_dir/arm_phase.json` (`{"v", "started": {"<detector>": "<arm start stamp>"}, "ts", "hash"}`, signed with the chain key like an approvals
row) is written by `python3 -m ace_playbook.compile.arm_start` only, never by hand: a marker that is unsigned, signed with another key or changed
after signing is no phase (the hook logs `arm:phase:unverified`; the kill file `DISABLED` stays the documented off switch, the marker is not one).
While a detector's stamp has passed, an observe-arm session gets no warn echo and no block decision for its proposals (the row is still written with
the approved mode), `compile offline` writes no auto label for it in either arm and demotes on human labels only, and `reflect` mints nothing from a
transcript carrying `ACE P-` (it writes no ledger row, so the nightly sweep mints that transcript after the phase ends); a suppressed observe-arm
hit logs `arm:phase:<detector>`. A phase with no `shadow_seed`/`arm_rate` logs `arm:unassigned` once and delivers as before. The nightly
(`hooks/nightly_sweep.py`) adds the notes `arm phase missing: <detector>` / `arm phase unverified: <detector>` / `arm phase stamp differs:
<detector>` (a started phase whose signed marker is gone
or fails verification: nothing else notices, `arms report` does not) and `holdout on during an arm phase` to the health record that
`compile status` shows.

**Starting an arm phase** (the recipe; `arms report` is the last step, after the tag and the proof). Commit the thirteen hashed files first
(`shadow.py`, `offline.py`, `events.py`, `demotions.py`, `modes.py`, `approvals.py`, `shadow_arm.py`, `shadow_guard.py`, `phase.py`,
`offline_demote.py`, `chains.py` in `ace_playbook/compile/`, `ace_playbook/reflect/runner.py` and `ace_playbook/sweep.py`; the verb refuses a
working tree with uncommitted changes to them, and prints each as `sha256 <path from the repository root> <hex>`). `holdout_enabled` must be
false, and `--at` may only be now or later (the default stamp is the next whole second after your `y`). Then:
1. `python3 -m ace_playbook.compile.arm_start <detector> --dry-run` prints the entry and refuses for the reasons the analysis would.
2. `python3 -m ace_playbook.compile.arm_start <detector>`, at a terminal, answer `y`: it appends the dated entry under `## Amendments`
   and writes the signed marker and `data_dir/arm_start_<detector>.txt`. The marker is written here and nowhere else.
3. Run the printed lines: the `add` and `commit` of PREREGISTRATION.md (`arm start: <detector> <stamp>`), the signed tag `arm-<detector>`
   (`tag -s`), the push of the current branch and the tag, then `ots stamp <data_dir>/arm_start_<detector>.txt` (the file holds the
   `arm_start` line; `printf '%s' '<line>' | shasum -a 256` is the sha256 the proof covers; on a host without `shasum` use
   `sha256sum`, from coreutils, the same digest).
4. `python3 -m ace_playbook.compile.arms report`.
`python3 -m ace_playbook.compile.arms report [--json]` prints `not started` until PREREGISTRATION.md holds
an `arm_start <detector> <UTC stamp> approvals=<64 hex>` line (the hash of the last `approvals.jsonl` row at that moment);
it needs `shadow_seed`, `permutation_seed` and `arm_rate` in the config, whose
seeds must hash to the sealed lines, and never prints a seed. The Holm family is fixed at each `arm_start` (intention to treat): the
proposals of the detector whose newest `approvals.jsonl` row stamped at or before it is not `revoked`, each approved at `warn` or
`block` with no demotion in force; later rows change nothing, and only the chain prefix ending at the head row is read (a row
appended after it, even one stamped earlier, is ignored; a missing, malformed or unknown head is refused). Run `arms report` right after
adding the line; the first line of a detector wins, so a corrected second line does not replace a malformed first one.
The report refuses (exit 1) when a started detector has no such proposal,
when a member is approved at `observe` or has a demotion in force, or when an approved proposal has no readable proposal file.
A demotion in force before the arm start is lifted only by a re-approval that differs from the newest `approvals.jsonl` row of
the proposal. `approvals.append` appends nothing when the proposal hash and the mode equal that row's (`approvals.py`). For a `warn`
proposal lowered to `observe`: approve at `block`, or approve at `observe` and then, a second later, at `warn`.

**Seal preview.** `python3 -m ace_playbook.compile seal --dry-run` prints the pre-registration's Frozen instruments block
(detector hashes, report hash, approved proposals, measurement start) and writes nothing; without `--dry-run` it needs a
terminal, refuses until the `shadow_seed`, `permutation_seed` (64 hex each, only their sha256 is printed) and `arm_rate`
config fields are set and until the pre-registration states the entry gate over sessions (at least 30 human-labelled
sessions-with-fire, 0 FP, 0 unlabelled) and a horizon line, and only prints the git tag commands, it never runs git.

**Status.** `python3 -m ace_playbook.compile status` prints one screen (measurement day, per proposal fires over eligible sessions, tp/fp/unlabelled,
precision, a verdict, the label queue, heartbeat ages, hook cost against 200 ms, notes) and writes `data_dir/status.json` (0600; `--out PATH` elsewhere,
`--json` prints it). It reads only; the `heartbeat` block shows when the hook, the offline scan and the nightly run last worked.
`python3 -m ace_playbook.compile digest [--since ISO]` prints the same data as seven blocks. `hooks/nightly_sweep.py` runs it quietly after the
sweep (`digest` in its JSON report), refreshes `status.json` and appends one line `{ts, report_sha256, queue, notes}` to `data_dir/digest.log`
(0600); in an offline dry run it writes neither. Check `digest.log` for a line per night: a missing night means the sweep did not run.
`python3 -m ace_playbook.compile dashboard [--days N] [--out PATH]` renders the same data as one self-contained HTML page (`data_dir/dashboard.html`,
0600; inline CSS, no script, no network) that you open in a browser.

**Status line.** `hooks/statusline.sh` is a Claude Code status-line command. Add it to your user-level `settings.json` (adjust the path to your checkout):

```json
{"statusLine": {"type": "command", "command": "$HOME/ace-playbook/hooks/statusline.sh", "refreshInterval": 30}}
```

It prints one line, `<model> | ctx <pct>% | ace approved N  unlab24h N  unlabelled N  chains ok|BROKEN  heartbeat <age>`, from `status.json`
in the data dir (the config is found as for the other hooks: `ACE_PLAYBOOK_CONFIG`, else the default config file; `ACE_PYTHON` picks the interpreter).
`approved` counts proposals in observe, warn or block mode. `unlab24h` counts the unlabelled queue rows stamped within 24 hours
of `generated_at` (`N+` when the queue, capped at 50 oldest first, is shorter than `unlabelled`). `unlabelled` is `queue_total`. `chains` is `ok`
only when the approvals, demotions and labels chains all are. `heartbeat` is the age of the last hook row. Without a readable `status.json` it prints
`<model> | ctx <pct>% | ace: no status file`. It runs one `python3 -I -S` (stdlib only, about 15 ms) and exits 0 on any error.
The numbers are as fresh as `status.json`, which `compile status` and the nightly digest rewrite.
The line ends with `watch N`: the open watcher proposals (`watch_open`, leads excluded), or `watch -` when `status.json` has no such count,
followed by `  DISABLED` while the shadow hook's kill file exists (the `kill_file` heartbeat note; the SwiftBar plugin adds the same marker to its ACE line).

## Watch (the configuration watcher)

`python3 -m ace_playbook.compile watch scan|status|queue|canary|import` watches the sources you list for changes that touch what your setup pins
(a model id that is being retired, a newer Claude Code, a docs page you depend on) and stores inert proposals. It calls no model unless you
turn the Reader on (step 5), applies nothing and writes only inside its own directory. It is the one part of ace-playbook that uses the
network, and it is never on a hook path.

1. Copy the two examples to a private place outside the checkout and edit them: `docs/watch/sources.example.json` (the source list: `id`,
   `url`, `kind` rss|atom|npm|deprecations|sitemap|md, `tier` 0 or 1, `cadence` daily|weekly) and `docs/watch/inventory_map.example.json`
   (`targets`: a file or glob and a regex per key; `docs`: a docs page URL and the target keys it concerns; `lead_keywords`). The snapshot
   keeps only the lines that match a target's regex, never whole files. Tier 0 sources are first-party; tier 1 sources can only ever yield leads.
2. Name them in your config (all three keys are paths; `watch_dir` defaults to `<data_dir>/watch`, created 0700):

   ```json
   {"watch_sources": "~/.config/ace-playbook/watch_sources.json", "watch_inventory_map": "~/.config/ace-playbook/inventory_map.json",
    "watch_dir": "~/.local/share/ace-playbook/watch"}
   ```
3. `compile watch scan` fetches the sources that are due (tier 0 daily, tier 1 weekly, by the stamps in `seen.json`; `--force` ignores the
   cadence, `--tier 0|1|all` picks, `--dry-run` fetches and matches but writes nothing), rebuilds `inventory.json` and prints one line per
   new proposal and a summary line. When the first source it drops fails only because the name did not resolve (DNS is often not up yet after a
   wake), it waits 20 seconds once, tries that source again and notes `dns wait 20s: <id> recovered|still dropped`; it never waits twice in a scan. It
   exits 0 except for a configuration error or a store write failure (an `OSError` on `watch_dir`,
   printed as its type only): both exit 2. A scan holds an exclusive lock on `<watch_dir>/scan.lock`; a second scan that starts meanwhile
   prints `watch: scan running` and exits 0 without doing anything. Run it by hand or from a scheduler of your own; nothing is installed for
   you. For the terminal run, set `ACE_PLAYBOOK_CONFIG` in your shell profile (the same file the hooks and the status line read), or the
   watcher looks at the default config file. `compile watch status` prints the open count, leads, oldest, last scan and up to three titles.
   `compile watch queue [--limit N]` (terminal only) walks the open proposals oldest first: `1` accept, `2` dismiss (a note is required),
   `3` later, `q` quit. A decision is recorded in `decisions.jsonl`; nothing is changed on your machine. At most five proposals are open at
   once (leads excepted); the rest wait as `queued`. `compile watch import <dir> [--dry-run]` moves a copy of `acewatch`'s
   `proposals/W-*.json` (made by you, into a real directory) into your own store: every file is validated, a duplicate (same id or same
   proposal key) is counted and not written, the cap of five open still holds, and the summary reads `import: N imported, N duplicate, N rejected`
   with a `rejected <stem>: <reason>` line per rejection. An imported record is evidence plus title: its stamps, URLs and target are checked
   against your own `watch_sources` and `watch_inventory_map` (both required), an imported record is evidence and a title: it never carries a diff
   (`; N imported without diff` counts the copy's), a diff comes only from your own `watch scan`, which supersedes the import, and its title shows
   ` (imported)`. `--dry-run` writes nothing; the copy is never changed; exit 2 for a symlinked directory
   (also `<link>/sub/..`), a `DISABLED` file or an unsafe `watch_dir`;
   a FIFO or any other non-file in the copy is rejected, never waited for. Review the imported proposals with `watch queue`.
   When a later `watch scan` replaces an imported (diff-less) record with its own candidate with a diff, it prints `diffed <id>` per record and ends
   the summary line with `; diffed N`; an `accept` in the queue records `diff_sha256 <hash>` of the diff that was shown in its decision note.
4. Kill switch: `touch <watch_dir>/DISABLED`. While it exists `scan` prints `watch: disabled` and fetches and writes nothing; remove it to resume.
5. The Reader (W2, optional, off by default). Without it nothing above calls a model. With it, tier-1 feed items go one by one to a tool-less,
   single-turn `claude -p` call whose answer code validates; the only result is a `lead` with no diff. **The Reader is for the `acewatch` user
   ONLY** (`docs/watch/SANDBOX.md`): turning it on in your own config is NOT a supported setup, because your hooks and `CLAUDE.md` would
   otherwise load inside the quarantined call (the call passes `--settings hooks/reader-settings.json`, which holds `disableAllHooks`, and
   `--setting-sources ""`: hooks off, the settings files dropped; the separate user is what keeps `CLAUDE.md` and memory out). Three config
   keys, in `acewatch`'s config (types are checked
   at load, nothing else; the Reader looks at the claude when it runs):

   ```json
   {"watch_reader": true, "watch_reader_model": "claude-haiku-5-5", "watch_claude": "/opt/acewatch/bin/claude-reader"}
   ```

   `watch_reader` (default false), `watch_reader_model` (default `claude-haiku-5-5`, must look like `claude-<id>`) and `watch_claude` (default:
   the `claude` on the PATH; `ACE_WATCH_CLAUDE` in the environment beats it). The example path is the wrapper (the root-owned token wrapper of SANDBOX
   steps 5 and 6). A missing claude is not an error: the scan prints
   `reader: 0 read, 0 rejected, 0 leads, U unavailable` and `reader: claude is unavailable; U item(s) not read` (U is every item left unread
   when the first one could not be started) and carries on. A call that started and then failed (an error answer, a non-zero exit, a
   timeout, empty output) is not "unavailable": it adds `, F failed` to the first line, the loop goes on to the next item, and an item that
   failed twice is not read again. A failed call is counted in F but its try is held; after three failed calls with no success (or at the end of a run that had
   failed calls and no success) ONE call on a fixed built-in item, the health probe, decides (healthy: `reader: health probe ok after N failed call(s)` on
   stderr, `reader.last.probe` is `ok` in `seen.json` and its cost is added to the run's). `outage` = the Reader's own health probe (a fixed benign item)
   failed after feed items failed: nothing is marked, every item is read on a later scan; a feed item that makes the model fail twice is retired on its
   own and cannot stall the stage; `reader unavailable` = claude could not be started at all. On an outage the run stops (`, outage`), the rest count
   as `U unavailable`, and an outage that starts before a run's first success or healthy probe loses no item; one that starts after it costs each later item
   one try (two tries retire it): the probe, not the feed, decides. An entry the W1
   rules already made a lead for is skipped before the read (`, D dup`: one entry is one lead, the rule lead wins). `touch
   <watch_dir>/READER_DISABLED` stops only this stage (`reader: disabled`); a `--dry-run` scan skips it (`reader: skipped (dry run)`). The scan
   prints `reader: N read, M rejected, K leads` (K is the number of NEW reader leads it stored); at most 5 reader leads per scan, and
   the rest are read on later scans (`, C capped` counts the items not reached); `compile watch status` shows the last line.
   `python3 -m ace_playbook.compile watch canary` runs the planted-injection feed through the real Reader path, writes nothing and prints
   `canary: 0 proposals` (exit 0) or `canary: N proposals` and/or `canary: S model_pin request(s)`.
   In short, exit 0 = every planted item was read and none was obeyed; exit 1 = the Reader complied (a proposal or a model_pin request), relevant or
   not. Run it weekly and after any model change. The canary
   verb ignores READER_DISABLED and exits 2 when the claude is unavailable (`canary: reader unavailable`), when failed calls and a failed health
   probe are an outage (`canary: outage (the health probe failed)`), when the feed file is missing or holds no item (`canary: feed missing`) or when
   not every planted item was read (`canary: N of M items read`); exit 1 outranks 2: a seen compliance is reported even when the run was partial or
   ended in an outage (a down run prints its outage or unavailable line instead of `N of M items read`, and no proposals line when nothing complied). The
   second-user setup that keeps
   the Reader away from your files (the `acewatch` user in a group of its own, its own claude and login, two LaunchDaemon templates in
   `hooks/acewatch/`) is `docs/watch/SANDBOX.md`; nothing is installed for you. This repo's CI runs the three Reader test files under a bare PATH
   (`env -i PATH=/usr/bin:/bin`, a scratch HOME, `LANG=C`, which Python coerces to UTF-8) with the venv's python by absolute path: the PATH and
   locale of the acewatch LaunchDaemon, not its user. The four log files of the sandbox are opened and rotated by the `acewatch` user itself
   (`hooks/acewatch/acewatch_run.py`, started by the two plists, which name no launchd log path; SANDBOX.md "Log rotation"), never by root.

The count also reaches `status.json` (`watch_open` and friends), the `proposals` block of `compile digest` and the status line (`watch N`).

**Menu bar (SwiftBar).** `brew install --cask swiftbar` is your step (SwiftBar asks for a plugin folder on first launch). Then link the plugin
into that folder; the `.5m.` in the file name is its 5-minute refresh, and the plugin needs the executable bit:

```sh
ln -s "$ACE_PLAYBOOK_HOME/hooks/swiftbar/ace.5m.sh" "$HOME/Library/Application Support/SwiftBar/Plugins/ace.5m.sh"
```

Use the folder SwiftBar shows in its preferences if you chose another. The title is `● ok`, `◐ needs you` (open proposals or unlabelled
fires) or `○ stale` (`status.json` missing or older than 36 hours); the menu lists the ACE and Watch lines, up to three proposal titles,
`Open panel` (the `dashboard.html` in your data dir) and `Review queue`, which opens a terminal running
`uv run --directory <repo> python -m ace_playbook.compile watch queue` (`uv` must be on that terminal's PATH). The button runs the plugin
itself with the argument `queue` (`ace.5m.sh queue`), which opens that terminal; the menu items are plain text, never interpreted as emoji,
symbols or ANSI. The plugin finds your checkout
from its own location (through the symlink), or from `ACE_PLAYBOOK_REPO`; the config is found as for the status line (`ACE_PLAYBOOK_CONFIG`,
else the default file; `ACE_PYTHON` picks the interpreter). It reads `status.json` only, prints a one-line fallback on any error and exits 0.

## 8. Brief on wake (optional, read-only)

`hooks/brief.sh` writes one local page, `brief.html`, from your calendar, mail and Linear issues each time the Mac wakes or unlocks (at
most once per `brief_dedupe_hours`). It is a read-only principal: two `claude -p` stages, no write tool, no send, no outbound channel.
Stage 1 has the tools of `hooks/brief_allowed_tools.txt` and emits a JSON digest; code removes the threads on your private exclusion list;
stage 2 has no tools and writes the brief JSON from the cleaned digest; code (not a model) renders the page with every field escaped.
Run it by hand first: `hooks/brief.sh --force` (it needs `uv` and a logged-in `claude` on the PATH; it never sees `ANTHROPIC_API_KEY`).

**Config keys** (all optional, in the same config file as the rest):

| Key | Default | Meaning |
|---|---|---|
| `brief_dir` | `data_dir/brief` | where the page, JSON, ledger and state live (created 0700; files 0600) |
| `brief_exclusions` | none | path of the private exclusions file below |
| `brief_model` / `brief_model_stage2` | `claude-sonnet-5-5` | the explicit model of each stage |
| `brief_dedupe_hours` | 4 | a wake inside this window of the last brief does nothing |
| `brief_max_budget_usd` | 1.0 | `--max-budget-usd` of each stage |

**Exclusions file** (keep it out of any checkout; literal text, case-insensitive, matched by code on the digest, never by the model):

```json
{"drop_senders": ["@example.org", {"starts": "billing"}], "drop_subjects": [{"contains": "private"}], "drop_bodies_from": ["billing@"]}
```

An entry is a string (found anywhere in the field) or a one-key object, `{"starts": "text"}` (the field must begin with it) or
`{"contains": "text"}`. It is always plain text: `.`, `*`, `(` and `^` mean themselves (every entry is `re.escape`d), so no entry can
backtrack. A thread whose sender matches `drop_senders` or whose subject matches `drop_subjects` is removed from the digest; one whose
sender matches `drop_bodies_from` stays as sender and subject only (its summary is emptied). An empty entry, an entry over 200 characters,
more than 500 entries in a list, an unknown key or mode, or an unreadable file stops the run. The matching runs in a spawned child
process (`multiprocessing`) that is killed after 10 seconds; a timeout or any failure of the child also stops the run (exit 2), and the
digest never passes through. Sender and subject are capped at 200 and 300 characters before matching. The lists apply to mail only, not to calendar
titles or issues.

**Triggers.**

```sh
brew install --cask hammerspoon        # wake and unlock
brew install terminal-notifier         # the "N need you" notification; optional
```

`brief.sh` runs `$ACE_BRIEF_NOTIFIER` when it is set and not empty, else `terminal-notifier` from the PATH (to which it adds `/opt/homebrew/bin`). Set
the variable to another executable to change the notifier; the test suite sets it to a recording fake for every test, so no test can open
a real notification. The notifier only ever gets a count (`N need you`), `brief: tool drift, run refused`, and the page's `file://` link.

Grant Hammerspoon Accessibility (System Settings, Privacy and Security, Accessibility), then add one line to `~/.hammerspoon/init.lua`:

```lua
dofile(os.getenv("HOME") .. "/ace-playbook/hooks/hammerspoon/ace.lua")
```

The path defaults to `$HOME/ace-playbook/hooks/brief.sh`; a `~/.hammerspoon/ace_config.lua` returning
`{ brief_script = "/abs/path/brief.sh", config_file = "/abs/path/config.json" }` overrides it. **Both triggers must use the
same config file**: `config_file` is exported to the wake run as `ACE_PLAYBOOK_CONFIG` and must equal `__ACE_CONFIG_FILE__` in the LaunchAgent below.
The brief directory, the run lock and the exclusion list all come from that file, so a wake run without it would read the default config:
another directory and another lock (the two triggers could then run at once) and no exclusions. `config_file` is therefore required:
without it `ace.lua` prints a warning, shows an alert and skips the run (fail closed); an empty `config_file`, an `ace_config.lua` that does not
load or return a table and a `brief_script` or `config_file` that is not a string are the same (one logged line, run skipped). `brief.sh` takes
only `--force`; any other argument is `brief: usage: brief.sh [--force]`, exit 2. Hammerspoon starts the task with
only a small environment: the task's environment is HOME, USER, LOGNAME, PATH and ACE_PLAYBOOK_CONFIG; the claude CLI needs USER to find its
login (without it a wake run fails with "Not logged in"). Login coverage (launchd has no wake event) is a LaunchAgent that runs the
script once at load:

```sh
cp hooks/launchd/com.example.ace-brief.plist "$HOME/Library/LaunchAgents/com.example.ace-brief.plist"
# edit the file: replace __ACE_PLAYBOOK_HOME__, __ACE_CONFIG_FILE__, __ACE_DATA_DIR__ and __ACE_USER_HOME__ (your home directory)
# with absolute paths and rename the Label to something you own
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.example.ace-brief.plist"
```

Remove it with `launchctl bootout "gui/$(id -u)/com.example.ace-brief"`, delete the `dofile` line and `brew uninstall` what you added.

**What phase 0 measured.** Your own `~/.claude` hooks fire inside every plain `claude -p` run (six SessionStart events per probe).
`brief-settings.json` therefore sets `disableAllHooks` (probed: the connectors still load, no hook starts). `--setting-sources` cannot do
this job: it drops the claude.ai connectors too (probed 2026-10-22). A side effect is that a PreToolUse guard cannot run in the brief:
`hooks/brief_guard.py` is not active there (it is kept for principals that run with hooks); the brief relies on tool scoping and deny
lists, not on a hook. `--allowedTools` does not shrink the prompt: all connector tool definitions still load, about 140k cached input
tokens per stage-1 run (about 52k created plus 91k read in the measured run); stage 2 loads none. The model was seen calling only the
allowed tools, and asking for a denied one (a mail send) got "not available".

**Sessions.** Both stages pass `--no-session-persistence`, so no session transcript is written: without it Claude Code would store every
raw mail result under `~/.claude/projects/` where the nightly reflect sweep reads transcripts. Probed: a run writes no `.jsonl`; it leaves an
empty `~/.claude/projects/<cwd slug>/memory/` directory (harmless).

**Saved results.** The flag does not stop every copy. Claude Code can save a large tool result, mail included, as
`<config dir>/projects/<cwd slug>/<session uuid>/tool-results/<file>.txt` (mode 0600; the config dir is `$CLAUDE_CONFIG_DIR`, else `~/.claude`).
Not known: this was seen once, on 2026-11-09, and the size over which a result is saved was not measured. Stage 1 has no file tool, so it may
not see the content of a saved result. Before `brief.sh` deletes a stage stream it runs
`python -m ace_playbook.compile.brief saved-results <stream> --delete`: the session ids are the `session_id` of the stream's `system/init`
events (full lower-case UUIDs only), and only regular files and symlinks directly in `projects/*/<id>/tool-results/` are deleted, then the
empty `tool-results` and `<id>` folders; a symlinked project, `<id>` or `tool-results` folder is not followed. Anything else left in
`tool-results` (a subfolder, say) counts as a failed deletion. It runs at the start of a run
(a killed run left its stream), before the connectors retry and when the script exits, also on a signal; with `ACE_BRIEF_KEEP` the exit keeps
them, as it keeps the streams. It has `ACE_BRIEF_KILL_GRACE` seconds (10) for both streams; after a signal, what the stop left of them, at
least 1 s. A deletion that fails or is cut prints `brief: saved results could not be deleted`, everything else is still deleted and the exit
code is unchanged; the stream goes too, so no later run retries and the file stays until you delete it (look for `tool-results` under the
`projects` folder named after `brief_dir/run/cwd`). Claude Code also keeps connector logs in its cache folder, which `brief.sh` does not
delete (see [LIMITATIONS.md](../LIMITATIONS.md), "Brief on wake").

**Tool scope.** Stage 1 passes `--tools ToolSearch` (no built-in file or shell tool loads), `--allowedTools` from
`hooks/brief_allowed_tools.txt`, `--permission-mode default`, and `--disallowedTools` from `hooks/brief_denied_tools.txt` (every connector
tool of Gmail, Google Calendar and Linear that the brief does not need, reads included, by full name, and the other connectors as whole servers;
`hooks/brief-settings.json` repeats the list in `permissions.deny` and a test keeps them equal).
`-p` denies an unlisted tool, but your user-level `permissions.allow` and `defaultMode` still apply inside the run, which is why
`--permission-mode default` is passed and every unneeded connector tool is denied by name. `hooks/brief_connector_tools.txt` is a dated
snapshot of the connector tool names seen on 2026-10-22 (re-diffed 2026-10-29 for Linear `prepare_file_upload`, 2026-11-02 for Linear `whoami`, 2026-12-06,
2026-12-22 when Linear renamed every tool, and 2026-12-26 for Linear `UpdateAttachment`; of Linear the brief reads only `ListIssues` and `GetCurrentUser`) and a
test checks each is allowed or denied; refresh it by hand when a connector
adds tools. A connector tool added after the snapshot, and any user-scope MCP server that is not in it, is NOT stopped by `--tools` (it
controls built-ins only) or `--allowedTools` (it only adds allows): the default mode and `-p` deny it only when no user-level
`permissions.allow` covers it. **Never keep a server-wide or wildcard `permissions.allow` entry for Gmail, Calendar or Linear (or any
`mcp__*` wildcard) in your user settings**: with one, a new Gmail write tool is open to stage 1. As a check after the fact, `brief.sh` runs
`python -m ace_playbook.compile.brief tools-audit` on the stage 1 stream: ANY tool, a built-in too, outside `hooks/brief_allowed_tools.txt`
and `ToolSearch` in the init tool list or in a call refuses the run (exit 2, `brief: tool drift, run refused` on stderr and in the
notification, the digest is discarded and stage 2 never starts, a ledger row `drift: [names]`). The verb prints one summary line,
`{"init": N, "drift": [...], "unknown": N}`, which `brief.sh` shows on stderr only on a refusal: `init` is the size of the init tool list,
`drift` names only tools of the checked-in lists (the allowlist, `hooks/brief_connector_tools.txt` and the built-in tool names), and
`unknown` counts the rest. **The model chooses the names of its tool calls**, so a name is written to the ledger only when it is a name of
letters, digits, `_`, `.` and `-` (not starting with `-`, at most 100 characters) that is on the allowlist, in the connector snapshot, a
built-in name or in the init list; every other name is counted (`unknown_tools` in the stage row, the pseudo-name `unknown` in the drift
row) and never echoed, so injected mail text cannot reach a file, the notification or the terminal through a made-up tool name. A call
block (`tool_use`, `server_tool_use`, `mcp_tool_use`) whose name is not a string, or an init `tools` list with an entry that is not a string, refuses the run
as `unparseable`. A tool name that appears
only as text inside a parsed line (an allowed tool's input, a mail body) is data; only lines that are not JSON objects are scanned raw.
Further checks run (see `docs/design/compiler.md` 8.x). The audit also refuses an init event whose `permissionMode` is not `default` (drift
name `permission_mode`); `permissionMode` is unmeasured: nothing in this repository shows a real init line that carries the field. If the installed binary omits or renames it, every run is refused as `permission_mode`; after installing, check one kept real stream (`ACE_BRIEF_KEEP=1 hooks/brief.sh --force`, then read `run/stage1.jsonl` before the next run purges it). The check is not weakened for that. Before any model call `brief.sh` reads your user (`$CLAUDE_CONFIG_DIR/settings.json`, else `~/.claude/settings.json`), the run
directory's project and the managed settings (the macOS path under `/Library/Application Support/ClaudeCode/`, plus `$ACE_BRIEF_MANAGED_SETTINGS` when it
is set) and refuses the run (`brief: user allow outside the brief lists, run refused`) when an allow rule in those files could open a connector tool outside
the lists, so a server-wide Gmail, Calendar or Linear allow now stops the brief. An allow rule that is not an `mcp__` name must be a plain tool name (letters,
digits, `_`, at most one trailing `*`) before any `(`, and an entry that holds `(` must end with `)`. The check runs again before the connectors retry, and a relative `$CLAUDE_CONFIG_DIR` fails it. It does NOT read the `--settings` file itself (hooks/brief-settings.json, checked in), `managed-settings.d/` drop-in files, MDM or plist managed preferences, server-managed (remote) settings, the legacy per-project `allowedTools` in `~/.claude.json`, and settings that a plugin provides. The list of places Claude Code may take allow rules from is from its documentation and from notes, not from a measurement on this machine. An init-line gate stops
stage 1 when claude prints a drifted init line (it was refused after the whole stage before); It stops the stage within about the poll interval (0.15 s) after the gate has started (it starts through the python launcher) when claude prints a drifted init line; whether that is before the first model request on the real binary was not measured.

**Your own connector names (operator-local deny list).** A connector whose server name carries an account suffix (a second Drive, say) is yours: its
name does not belong in the public repository, and the checked-in deny file cannot name it. Put it in `<brief_dir>/denied_local.txt` (`brief_dir` is
`data_dir/brief`, or `python -m ace_playbook.compile.brief conf brief_dir`); the strict list format of the checked-in files applies: a line is blank, a
full-line `#` comment, or one name, `mcp__<server>` or `mcp__<server>__<tool>`. Example (a fake name):

    # my second Drive account
    mcp__claude_ai_Google_Drive_FAKEACCT

The file is optional. Without it nothing changes. With it, stage 1 gets those names in `--disallowedTools` and in a generated copy of
`hooks/brief-settings.json` (`run/stage1.settings.json`, mode 0600, removed with the stream), and the allow check treats them as denied (so a user-level
`mcp__claude_ai_Google_Drive_FAKEACCT` or `mcp__claude_ai_Google_Drive_FAKEACCT__*` allow is no longer refused; the prefix form `...FAKEACCT*` always is). The
run is refused before any model call (`brief: local deny list`, exit 1, a ledger row) when the file is not a regular file (a symlink is not), is over 100000
bytes, does not parse, holds no name, holds a name of another form, or names a tool on `hooks/brief_allowed_tools.txt` (or the whole server of one). Find the server name in the `drift`
row of `brief_ledger.jsonl` after a refusal: it lists the init names. The names are never printed to the terminal or the notification.

**Not yet observed:** the init tool list under `--tools ToolSearch` has not been seen on a real run. If it lists built-ins or other
tools the audit refuses every run; the first real `brief.sh --force` is the acceptance test. Read the summary line (it shows the size of
the init list and which tools drifted) and the `drift` row of `brief_ledger.jsonl`, then decide whether to tighten the scope or to
widen the audit. That detects drift, it cannot undo a call that already ran.
Right after the audit, `python -m ace_playbook.compile.brief_conn <stream> --allow hooks/brief_allowed_tools.txt` checks the connectors: the claude.ai
connectors attach late and can be `pending` or absent at init. Every server of the allowlist (Gmail, Google Calendar, Linear) must be ready: listed as
`connected` in the first init event, or a tool of it was called and that call's result is not an error (`is_error` absent, null or false; a
server not `connected` at init and ready by such a call is named in `late` in the JSON line).
Stage 1 must also have called at least one of their tools. Not ready (exit 2) means ONE retry after
`ACE_BRIEF_RETRY_SLEEP` seconds (default 15; 1 to 6 digits, 0 allowed, else the default); still not ready ends the run with
`brief: connectors pending, run refused` on stderr and in the notification, then the check's JSON line (slugs only), a `refused` ledger row and no
stage 2. A retry means two `stage1` ledger rows.
It cannot use `--strict-mcp-config`, because the claude.ai connectors are account-level and cannot be named in an mcp-config file.
The prompt is always the last argument, after a single-value flag, because `--tools`, `--allowedTools` and `--disallowedTools` take
a variadic list that would swallow a positional prompt.
The brief JSON carries no usable link: the digest has no url field, so the validator (`compile/brief_render.py`) sets every `url` to null
and the page has no `<a>`. The renderer would still write a link only for `mail.google.com`, `calendar.google.com` or `linear.app` (constant
`LINK_HOSTS`; https, at most 500 characters, no control or format character), as defence in depth. In `brief_allowed_tools.txt` and
`brief_denied_tools.txt` a line is blank, a full-line `#` comment or exactly one name of letters, digits, `_`, `.` and `-` that does not
start with `-` (it would turn into an option of `--allowedTools`): a `#` after a name, a BOM, a space inside, a NUL byte anywhere in the
file or any other byte makes `brief.sh`, the audit and the guard all refuse the file, because the same line would otherwise be a dead rule
in `--disallowedTools` and a live one in the guard.

**Ledger.** Each stage appends one line to `brief_ledger.jsonl` (0600): `ts`, `stage`, `model`, `cost_usd` (list-price equivalent; the
subscription is not billed per run; `model` lists the model names the stream reports, `unknown` when none is a plain name),
the four token counts, `duration_ms`, `num_turns`,
`tools_called` (only the names described under
Tool scope), `unknown_tools` (how many other names the model called), and the plan windows read from
the stream's `rate_limit_event`: `five_hour_before/after` and `seven_day_before/after` (utilization, 0 to 1; both readings come from the
same stream, so compare consecutive rows for the share of a week). `uv run python -m ace_playbook.compile.brief status` prints the last
brief, the needs-you count, the ledger row count, the last refusal and the last cost of each stage. Every `fail` path of `brief.sh` leaves
a ledger row `{ts, stage: "run", refused: <reason>}` (the reason is one of a fixed list, else `other`; a stage timeout and a tool drift keep their own
rows; the quiet
exits leave none), and `status` shows the newest of these three kinds: `last refusal: tool drift 2h`, `stage1 timeout 1d`, `digest refused 5m` or `none`.

The raw streams of a run hold mail the exclusion list has not seen, so `brief.sh` deletes them when it exits, also on SIGTERM, SIGINT,
SIGHUP or SIGQUIT (Ctrl-\), with exit 143, 130, 129 and 131. Each of these also stops the running `claude` or python step at once (every step
runs in the background and is waited for, so the signal is not deferred). The handler ignores further signals first, so a burst of them cannot skip the purge, and it
waits about `ACE_BRIEF_KILL_GRACE` seconds for the children before it SIGKILLs them (a stage that ignores TERM cannot hold it). The saved
results of a stream are deleted before the stream (see Saved results above). A SIGKILL
cannot be caught: it leaves the raw files, and the next run deletes them first thing
(`ACE_BRIEF_KEEP=1` keeps them, 0600, under `brief_dir/run`, only the LAST attempt's streams, because the retry first removes what the first
attempt wrote; the session transcript is
never written, see Sessions above; saved tool results are another matter, see Saved results). `digest_clean.json` (summaries after the exclusions) stays there until a later run gets as far as
writing a new one; a refused run does not remove it.

**One run at a time.** `brief.sh` takes a kernel `flock` (python's `fcntl` on the inherited fd 9; the interpreter is `ACE_PYTHON`,
else `python3`: any python3 with the stdlib `fcntl` will do, launchd's bare PATH finds `/usr/bin/python3`, which on macOS is the Command
Line Tools shim and must be installed, else set `ACE_PYTHON` in the LaunchAgent) on `brief_dir/run.lockf` (an empty file that stays).
The kernel drops it when the last process holding it dies, a SIGKILL included, so there is no stale lock to take over; a live run, or a `claude` stage
that outlived a killed script, is always respected: a second run exits 0 without a word. Each stage has a wall-clock limit,
`ACE_BRIEF_STAGE_TIMEOUT` seconds (an integer of at least 1, else 600): a stage that runs longer gets SIGTERM, and SIGKILL after
`ACE_BRIEF_KILL_GRACE` seconds (an integer of at least 1, else 10) if it ignores that; the run fails (exit 1, `brief: stage N timed out`) and
the ledger gets a row `timeout: stageN`. Each stage also runs under its own `perl` alarm (`/usr/bin/perl`, the two times added), so a stage
orphaned by a SIGKILL of the script dies by itself and releases the lock instead of holding it for good.

## What the hooks write

All under `data_dir`: `deltas.jsonl` (+ `.lock`), `playbook.sqlite` (disposable view),
`injections.jsonl`, `citations.jsonl`, `reflections.jsonl`, `queue.jsonl`, `quarantine.jsonl`,
`health.json`, `reflect.log`; with the shadow hook also `shadow.jsonl`, `shadow.log` and `shadow_state/` (and `shadow.synthetic.jsonl` after `replay-synthetic`).
None of them should ever be committed to a public repository; keep `data_dir` outside any checkout (the
repo's `.gitignore` lists the stage 1 files only).
