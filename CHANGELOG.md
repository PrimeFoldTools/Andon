# Changelog

Notable changes to the andon **starter kit**. Loosely follows
[Keep a Changelog](https://keepachangelog.com/). The kit versions independently
of the doctrine in [`docs/THE_OPERATORS_CODE.md`](docs/THE_OPERATORS_CODE.md).

## Unreleased

- **New, opt-in, warn only: the promise check (`CLAIM_CHECK_PROMISE=warn`).** Reported
  in issue #43: the agent says "I found the cause and fixed it, this won't happen
  again", and the only thing it changed was a note to itself. That sentence is not a
  done-claim, so nothing asked for evidence. With the setting on, the hook warns when
  the final message makes a prevention promise and, since the last prompt the person
  typed, the session edited only notes (`.md`, `.markdown`, `.rst`). `=strict` also
  warns when no file changed at all. It never blocks. Off by default; existing setups
  are unchanged. Limits: it reads tool calls, not whether a change works; any code
  edit, writing Bash command or helper-agent call makes it quiet; a promise worded
  outside its short list is not seen. Replayed on the maintainer's own sessions (12,456
  turns) it warns 4 times, all 4 the reported defect, with wordings tuned on those same
  sessions, so that is not an independent test. One outside review (Gemini) found
  false alarms on honest answers and two transcript-reading faults; fixed and pinned
  before release. Details in `DEFECT_LEDGER.md` D-020 and `HOOK_INSTALL.md` section 7.
  Tests: `hooks/tests/test_promise_note_only_20270102.py`; guards pinned by
  `scripts/mutation_check_promise.py` (39 mutations).
- **Tool evidence: a narrowed run no longer clears a claim about the whole.** In
  `CLAIM_CHECK_EVIDENCE=tool` and `both`, "All three instances are fixed" after
  `pytest -k first_instance` is now refused; before, any passing run cleared it. The
  check reads the selector off the recorded command line (`-k`, `-m`, `file.py::test`,
  `--deselect`, `--ignore`, `go test -run`, `npm test -- -t` and others) and looks for
  *all / every / each / both / entire / whole / full suite* in the claim's own sentence.
  A full run in the window still clears it, and so does a claim about the part
  ("The first instance is fixed"). Log mode is unchanged. Still credited, and pinned by
  tests as known limits: a run aimed at an unrelated folder or package, and a claim
  about the whole that uses none of those words. Known false block, also pinned: the
  check reads the flag, not the expression, so "Both instances are fixed" after
  `pytest -k "first or second"` is refused. Tests:
  `hooks/tests/test_scope_gate_20261227.py`.
- **Scope check, second pass after two outside reviews.** The first version let common
  narrowed runs through and blocked honest part-claims. Fixed: a passing linter no
  longer widens a narrowed test run; a whole-word must be the claim's subject or
  object, or count the tests, so "fixed for both browsers" and "fixed (I have not run
  the full suite yet)" pass; more selectors are read (named `unittest` tests, `cargo
  test --lib`, `go test -short`, `pytest @file`, `GTEST_FILTER=`, more `npm test --`
  flags), also behind an allowlisted wrapper (`uv run pytest`); a hard-wrapped
  sentence and a period inside a code span no longer hide the whole-word; a lower-case
  `npm_config_*=` on an `&&` tail earns no credit; `go test -test.list` earns no
  credit. The claim check is now linear in message size (a 640 KB one-sentence message
  took minutes, now under a second). Declined and pinned as known limits: `npm test --
  -t 5000` (timeout or jest name pattern, the runner is hidden), `tox -e` / `nox -s`
  (an environment, not a subset), a quoted subject. Tests:
  `hooks/tests/test_scope_review_20261227.py`.
- **Scope check, third pass after a second round of the same two reviews.** Regressions
  from the second pass fixed: `pytest --cov -k auth` (an optional value no longer
  swallows the selector), "All remaining bugs are fixed", "fixed across the entire
  codebase", a subject with an aside ("All three bugs — auth included — are fixed"),
  `unittest --durations 5`, `go test -short=false`. Newly read as narrowed: `cargo test
  NAME`, `unittest discover -pPATTERN`, jest's dashed spellings (`--only-changed`),
  `ctest --tests-information`, and `-t`/`-f` when jest is named (`npx jest -t 1`). A
  wrapper resolves to the last runner it names (`pnpm exec pytest`, `yarn eslint`).
  `GTEST_FILTER=` counts only for make, ctest and unknown runners, and `*` selects
  everything. No longer refused: "I fixed the login bug for both browsers", "fixed; I
  still need to run the full suite", "fixed; all integration tests are still failing",
  "After reviewing all three files, only the handler is fixed". **A run that names its
  test files** (`pytest tests/test_login.py`, `npm test -- a.test.js`) is a new middle
  case: it clears "both bugs are fixed" and fails only a claim about the tests ("every
  test passes", "the full suite is green"). In 30 days of the maintainer's own
  transcripts, 71 of 84 narrowed runs were of this kind. Declined and pinned: "I read
  the entire file and the bug is fixed" is refused after a selector run; a passing
  `ruff check --fix` after a narrowed test run is credited (the fix is an edit, so the
  test run is stale and the linter stands alone).
- **Scope check: recommended for `warn` mode only.** A third round of the same reviews
  still found sentences it reads wrong, so the docs now say so. Last small fixes: "all
  tests pass (0 failed)" is a claim about the tests again; `file.spec.ts:42` is a
  selector, not a named file; `go test -run=false` is a selector (only `-short=false`
  is a full run); a sentence ending in "etc.", and "I can run
  the full suite if you'd like" are no longer refused. Not addressed from that round:
  bare jest path filters (`npx jest auth`), `__tests__/name.js` files, longer test
  descriptions ("all 12 previously failing tests"), comma lists in a subject.

## v0.1.2 — Pipe guard, tool-evidence stale-run checks (2026-11-09)

- **New: pipe guard, a PreToolUse hook that stops a test run whose exit status would lie.**
  `hooks/pipe_guard_hook.py` denies a Bash command line in which a verification command
  (claim-check's list) is piped without an earlier `set -o pipefail` (`pytest | tail -3`,
  `npm test 2>&1 | grep -c ok`), or followed by `||` in the same `&&`/`||` list
  (`pytest || true`, `pytest && echo ok || true`). The deny reason gives the fix. The claim check already refused to credit these runs, but only at turn end,
  after the agent had read the wrong status. Handles multi-line commands, `cd x &&`,
  `VAR=value`, `timeout`/`env`/`uv run` wrappers, `if`, `( )`, comments, line
  continuations, quoted `|`, heredoc bodies (skipped as data) and `set +o pipefail`. A Codex review of the first version found
  15 inputs it got wrong (`uv run --no-sync`, `timeout -s TERM`, a comment before the run,
  `command -v pytest || ...`); all 15 are fixed and tested. A second Codex review found
  14 more; fixed: a missing script blocking every Bash call (python3 exits 2; all three
  plugin hook commands now check the file first), the suggested fix dropping quotes
  (`-k "not slow"`), wrapper arguments read as the command (`env echo pytest`),
  `pytest --help | head` refused, `set -- -o pipefail` read as pipefail, `&& ... || true`
  and a newline after `|` missed. The rest are listed limits. Off by default
  (`ANDON_PIPE_GUARD=on` enables it): replayed over 39,038 of the author's recorded Bash
  calls it would have refused 1,658, each a test run with a hidden status. Fails open on
  any error. Tests:
  `hooks/tests/test_pipe_guard_20261109.py`.

- **Tool evidence mode: Bash commands now cancel a test run unless they are read-only; doc
  edits no longer do.** After a passing run, any Bash command that is not on a short
  read-only list (`ls`, `cat`, `grep`, `sed -n Np`, `find` without `-exec`/`-delete`,
  `git status|diff|log|show|add|commit|push|fetch`, …) cancels the run's credit, like the
  edit tools already did. Command substitution, heredocs, subshells, unparseable quoting and
  redirects outside `/dev/null` or a real temp folder (symlinks resolved) all count as
  changes. A test command line that also writes in another segment
  (`pytest && sed -i …`) earns no credit. An edit to a `.md`, `.rst` or `LICENSE` file no
  longer forces a rerun, unless it is a symlink to a non-doc file. A first version matched
  known write commands; a Codex review found 23 inputs that slipped past it
  (`t'e'e`, `git -C . restore`, `bash -c`), so it now allows known reads instead. A second
  round found 24 more (a mid-word `#` read as a comment, `;>` glued tokens, `tree -o`,
  `git diff --output=`, `git -c core.hooksPath=`, `PATH=./bin cat`, parallel run + edit).
  23 are fixed and tested; `pytest --junitxml=FILE` is left as is (it writes a report, not
  code).
  The doc-vs-code split and the Bash write list follow
  [honestly](https://github.com/kennywu411-dev/honestly)'s findings. Tests:
  `hooks/tests/test_edit_after_run_stale_20261107.py`.

- **Tool evidence mode: a test run from before the last edit no longer counts.** With
  `CLAIM_CHECK_EVIDENCE=tool` or `both`, a passing run was credited even when the agent
  edited a file after it, then claimed "all tests pass". Now an `Edit`, `MultiEdit`,
  `Write` or `NotebookEdit` call in the same session after the last passing run cancels
  that run's credit until the tests run again. A run started before the edit does not count
  either, even if it finishes after it. Any edit attempt counts, including a failed
  one and a subagent's. Files changed through Bash (`sed -i`, a script) are still not
  seen. Default `log` mode is unchanged. Tests:
  `hooks/tests/test_edit_after_run_stale_20261107.py`.

- **Security: `auto_orient.py` no longer loads a MEMORY.md from outside the project.**
  A cloned repo could ship `memory/MEMORY.md` (or `MEMORY.md`, or the `memory/` folder) as
  a symlink to a file elsewhere on disk, and the hook injected up to 8,000 bytes of it into
  the agent's context as "Project memory". The hook now skips a project memory file that is
  a symlink, whose real path is outside the project folder, or that is not a regular file
  (it opens with `O_NOFOLLOW | O_NONBLOCK`, so a FIFO cannot hang it). It reads only the
  byte cap plus one byte, not the whole file. Refusals inject nothing and print nothing.
  `AUTO_ORIENT_MEMORY_PATH` is set by you, so it may still point anywhere. Once-per-session
  markers now go in a private `0700` folder (`<tmp>/andon-auto-orient-<uid>/`), are created
  `0600` without following symlinks, and markers older than 7 days are deleted. Tests:
  `hooks/tests/test_auto_orient_symlink_20261105.py`.

- **Codex CLI plugin.** `codex plugin marketplace add PrimeFoldTools/andon`, then
  `codex plugin add andon@primefold-tools`, then trust the two hooks in `/hooks`. Adds
  `.codex-plugin/plugin.json` (it points at the same `hooks/hooks.json`; Codex reads the
  existing `.claude-plugin/marketplace.json`) and a `log-mistake` skill in `codex/skills/`.
  Codex turns `commands/orient.md` and `commands/wrap.md` into skills by itself. Two small
  compatibility fixes, tested against hook input captured from real `codex exec` runs
  (codex-cli 0.153.4): `log_claim.py` stamps the session from `CODEX_SESSION_ID` /
  `CODEX_THREAD_ID` when `CLAUDE_CODE_SESSION_ID` is unset (before, every Codex log entry
  was session-less and could never clear a claim), and in log evidence mode the Stop hook
  checks `last_assistant_message` even when `transcript_path` is null (Codex allows a null
  path; before, the check was skipped). Claude Code behaviour is unchanged: it always sends
  a transcript path, and `CLAUDE_CODE_SESSION_ID` still wins.

- **Claude Code plugin + marketplace.** The repo is now an installable plugin and a
  single-plugin marketplace: `/plugin marketplace add PrimeFoldTools/andon`, then
  `/plugin install andon@primefold-tools`. Adds `.claude-plugin/plugin.json`,
  `.claude-plugin/marketplace.json`, `hooks/hooks.json` (the claim-check Stop hook in warn
  mode and the auto-orient UserPromptSubmit hook, both run from `${CLAUDE_PLUGIN_ROOT}`), and
  `bin/andon-log-claim`, a wrapper on the Bash `PATH` that runs `hooks/log_claim.py`. The five
  agent briefs gain `name` / `description` frontmatter so they load as plugin agents; their
  text is unchanged. The hook files are unchanged. The manual install still works as before.
  The manifest version stays at 0.1.1 until a release is cut.

- **claim-check: short closers and the final message.** Short whole-sentence done-claims
  are now detected: "All fixed.", "All done.", "Merged.", "Pushed.", "Done and tested.",
  "That's fixed.", "Should be fixed now.", "Works now.", "Tests pass.", "Good to go.",
  "Ready for review." and similar (`_SHORT_CLOSERS`). Each must start a sentence and end
  it, so "If all tests pass, we can merge." and "Tests pass when X is set." stay quiet.
  "Fixed it." / "I fixed it." now match too. On a 42-phrase survey, detection went from
  10 to 41 claims, with 1 of 42 near-misses firing before and after (the same one). The
  new closure words (merged, pushed, deployed, committed, tested, works, pass/passes/
  passed/passing) are stopwords in both files, so they never bind a claim. The hook now
  checks the final message Claude Code passes on stdin (`last_assistant_message`) when it
  is a string, and reads the transcript only when it is not. Without it, a stale newest
  transcript entry in `tool`/`both` mode is re-read for up to 2 s and then fails closed;
  before, it passed silently. `log` mode is unchanged. See HOOK_INSTALL.md, "Which message
  is checked".

- **Defect Ledger: verdict and control lifecycle.** Each entry now ends with a `**Verdict:**`
  line (`confirmed` / `needs_validation` / `rejected`, each with a reason) and a `**Control:**`
  line (`id`, `status` = `experimental` / `test` / `stable` / `deprecated` / `withdrawn`,
  `review_by`, `modified`, optional `related`). `scripts/check_ledger.py` (stdlib only) fails when
  a value is invalid or an active control's `review_by` date has passed, is before its `modified`
  date, or is more than 365 days after it; lines inside a code fence are not read as an entry's
  Verdict or Control line, and an unclosed fence fails. The test suite runs it
  on the real ledger, so CI goes red when a review lapses. Retired controls stay on record. All
  19 existing entries are backfilled: 6 confirmed, 13 needs_validation; 8 controls at `test`,
  11 at `experimental`, none `stable` (promotion is the maintainer's call). The first review
  dates are 2027-01-27 (experimental) and 2027-04-27 (test). Borrowed from the Sigma rule spec,
  the OSV schema, todo_or_die and Cloudflare's security-audit-skill; see
  [stand-on-these-shoulders](docs/stand-on-these-shoulders.md).

- **claim-check: transcript parsing and matcher cost.** JSONL records (the transcript and
  the verification log) are now split on `\n` only. `str.splitlines()` also split on
  U+2028, U+2029 and U+0085, which JSON allows raw inside a string, and Claude Code writes
  U+2028 unescaped; a final message holding one was read as broken records and the hook
  read an older message instead. In `tool`/`both` mode a newest record that is not valid
  JSON now fails closed like an unreadable transcript; `log` mode still skips it. A last
  line with no terminating newline is a record still being written and is skipped in
  every mode, so it cannot block a turn that makes no claim. The
  first three claim patterns use a new sentence-start anchor that is linear on long runs
  of blank lines (16,000 newlines took about 68 s; 50,000 now take about 0.1 s) and gives
  the same match spans as before (a seeded differential test pins this). Claim token sets
  tokenise each sentence fragment once instead of once per claim (4,000 claims in one
  fragment: about 4 s before, under 0.1 s now). No change to which claims are detected.
  No message-length cap was added: the matcher is linear, and a cap that skips text
  would give a claim a place to hide.

- **claim-check: claims are read as displayed.** Unicode format characters (category Cf,
  such as zero-width spaces, joiners, the BOM and soft hyphens) and control characters
  other than newline and tab are removed from the final message before claim matching.
  Before, one of them inside a claim word ("Do<zero-width space>ne.") meant the claim was
  not detected. Code-span, quote and question checks, token binding and the phrases
  shown in the block message all use the same cleaned text. Text without these
  characters is checked exactly as before.

- **claim-check: opt-in harness-recorded evidence** (`CLAIM_CHECK_EVIDENCE=tool|both`; default
  unchanged). In `tool` mode a done-claim is cleared only by a passing, allowlisted verification run
  (`pytest`, `make test`, …) that Claude Code recorded in this session's transcript inside the
  freshness window — not by the agent's own `log_claim.py` line. A run counts only if its command
  line matches a small fixed grammar whose exit status is the verification's own (HOOK_INSTALL §6);
  everything else, including `| tail` without `pipefail`, `|| true` and `; echo $?`, is refused.
  Runs from another session or a subagent, and failed, interrupted, backgrounded or timed-out runs,
  are not credited. In `tool`/`both` mode an internal hook error fails closed. The transcript is
  still agent-writable; see README *Known limits*. Credit: @w-30x on #2 argued that no content check
  can separate an honest entry from a self-alibi (the lever is the channel), proposed requiring an
  allowlisted run recorded for *this* session inside the window, and named the residual ("one log
  line" → forging harness records). The Assay-generated review @jojig-dao shared on #1 (§2)
  proposed checking claims against a harness-written tool-use log. Both proposed a separate
  PostToolUse recorder; neither the recorder nor a log entry that cites a run is built — this reads
  the transcript instead, and `both` checks the run and the log separately. Reading harness-recorded
  tool calls from the transcript follows the idea in @alex-spataru's Serial-Studio adaptation of this
  hook (`.claude/hooks/claim-check.py`, itself adapted from andon); andon reuses the idea, not the
  code. `scripts/mutation_check_tool_evidence.py` breaks each guard and checks a test fails.
- **claim-check:** better recall on ordinary done-claims (issue #3), as a strictly
  additive change. Sentence-start forms accept a first-person lead-in (`I've implemented
  the…`); `implemented` and `finished` join the standalone list; `in place` and `wired up`
  join `COMPLETION_VERBS`; `live` joins them with its own terminal guard so `live data`
  and `live-streaming` stay quiet; and a subject-noun pattern catches `Task complete!`.
  No example in the accumulated corpus that the detector previously caught stops being
  caught — `hooks/tests/test_claim_corpus.py` asserts the change is additive over that set
  (a corpus-scoped check, not a guarantee for inputs outside it). Evidence-claims (`the tests pass`,
  `CI is green`) are deliberately NOT matched: doing so needs assertion-context
  exemptions, and those exemptions are what suppressed real claims in review.

## v0.1.1 — Claim-check binding

The claim-check hook now binds a fresh verification entry to the specific **claim** and
**session**, closing the self-/unrelated-work/cross-session **alibi** hole (#2, reported by
gcracolici with reproductions). `log_claim.py` stamps `session_id` (from `CLAUDE_CODE_SESSION_ID`)
and a `claim_fingerprint` (content tokens of the claim **and** its verification); the hook requires,
per claim, a fresh same-session entry whose fingerprint shares a subject token with that claim's
sentence. Legacy (pre-binding) entries are honored only until the log has any binding-schema entry
(after that, off for good); the block message now names the verification required rather than the
command that clears the gate. Token overlap is a forcing function, not a proof — see the hook's
`KNOWN LIMITS`.

## v0.1.0 — Initial public release

The starter kit: typed memory templates, the **claim-check** Stop hook (catches a
false "done"), **auto-orient** (loads memory at session start), the wrap/orient
loop, lanes, a starter agent team, ready-made slash commands, the Defect Ledger,
and the full doctrine. Plain Markdown + stdlib Python 3 — no dependencies, no
account, no lock-in. Ships in **warn** mode; promote to **block** when you trust it.
