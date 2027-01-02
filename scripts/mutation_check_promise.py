#!/usr/bin/env python3
"""
mutation_check_promise.py — break each guard of the promise check (CLAIM_CHECK_PROMISE)
and confirm the test suite notices.

Most of that check's tests assert silence ("ordinary prose stays quiet"), and a silence
test passes against a check that never speaks. So a green suite alone does not show the
check works. This script copies hooks/ to a temp dir, applies ONE textual mutation at a
time to claim_check_hook.py, runs hooks/tests/test_promise_note_only_20270102.py against
the copy, and expects it to FAIL (be killed). A mutation the suite survives is a guard no
test pins.

Run from the repo root:  python3 scripts/mutation_check_promise.py
Exit 0 only if the unmutated copy passes AND every mutation is killed.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST = "test_promise_note_only_20270102.py"
# Hermetic: an exported CLAIM_CHECK_* must not decide whether a mutation is killed.
_ENV = {k: v for k, v in os.environ.items()
        if not k.startswith("CLAIM_CHECK") and k != "CLAUDE_CODE_SESSION_ID"}

_GUARDS = "if _ends_in_question(text, e) or _in_code(code, text, s, e) or is_quoted(s):"
_HEDGE = "if _PROMISE_HEDGE.search(text, sent, s) or _PROMISE_HEDGE.search(text, e, sent_end):"
_SKIP = 'if entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):'
_NOTE_HEAD = ('"""True when this assistant entry, from this session, edits a note (a doc path)."""\n'
              '    if not isinstance(entry, dict) or entry.get("type") != "assistant":\n'
              '        return False\n')
_SENT_END = "_PROMISE_SENT_END = re.compile(r\"[.!?][\\\"')\\]]*\\s|\\n\")"
_CHANGE_GATE = "if change != _CHANGE_NOTES and not (strict and change == _CHANGE_NONE):"
_OFF = 'if v in ("", "off", "0", "false", "no"):\n        return "off"'
_TAIL = (') + promise_tail\n        if mode == "warn":\n            emit_warn(reason)\n'
         '        emit_block(reason)\n')
_NO_TAIL = (')\n        if mode == "warn":\n            emit_warn(reason)\n'
            '        emit_block(reason)\n')

# (name, exact source text, replacement) — each source text must occur exactly once.
MUTATIONS = (
    # --- what counts as a promise ---
    ("question counts as a promise", _GUARDS, "if _in_code(code, text, s, e) or is_quoted(s):"),
    ("code counts as a promise", _GUARDS, "if _ends_in_question(text, e) or is_quoted(s):"),
    ("blockquote counts as a promise", _GUARDS,
     "if _ends_in_question(text, e) or _in_code(code, text, s, e):"),
    ("double-quoted words count as a promise", "if qi >= 0 and e < quoted[qi][1]:", "if False:"),
    ("honest hedge warned on", _HEDGE, "if False:"),
    ("hedge after the promise not read", _HEDGE, "if _PROMISE_HEDGE.search(text, sent, s):"),
    ("hedge before the promise not read", _HEDGE, "if _PROMISE_HEDGE.search(text, e, sent_end):"),
    ("hedge anywhere in the message silences it", _HEDGE,
     "if _PROMISE_HEDGE.search(text, lo, s) or _PROMISE_HEDGE.search(text, e, hi):"),
    ("a dot inside a word ends the sentence", _SENT_END,
     '_PROMISE_SENT_END = re.compile(r"[.!?]|\\n")'),
    ('"again" not required', r'(?:(?:happen|occur|repeat)\s+again|recur|reoccur)\b",',
     r'(?:(?:happen|occur|repeat)(?:\s+again)?|recur|reoccur)\b",'),
    ("curly apostrophe not read", '_APOS = "[\'’]"', '_APOS = "[\']"'),
    ("real-session wordings dropped", r'rf"\bso\s+(?:that\s+)?', r'rf"\bNEVERMATCHES\s+(?:that\s+)?'),
    ('leading "so" not required',
     r're.compile(rf"\bso\s+(?:that\s+)?(?:[\w{_APOS[1:-1]}]+\s+){{1,4}}?{_DOES_NOT}\s+"',
     r're.compile(rf"\b{_DOES_NOT}\s+"'),
    # --- what counts as a change ---
    ("code change ignored", "            return _CHANGE_CODE\n", "            pass\n"),
    ("helper agent call ignored", " or _helper_call(entry, session_id):", ":"),
    ("note edits not seen", "        notes = notes or _note_edit(entry, session_id)",
     "        notes = False"),
    ("only Write counts as a note edit",
     'b.get("type") == "tool_use" and b.get("name") in EDIT_TOOLS:\n            inp = b.get("input")',
     'b.get("type") == "tool_use" and b.get("name") == "Write":\n            inp = b.get("input")'),
    ("another session's note counts",
     _NOTE_HEAD + '    if entry.get("sessionId") != session_id:', _NOTE_HEAD + "    if False:"),
    ("unreadable transcript reads as no change",
     "    except (OSError, TypeError, ValueError):\n        return None",
     "    except (OSError, TypeError, ValueError):\n        return _CHANGE_NONE"),
    # --- the window ---
    ("window never resets", "            start = i + 1\n", "            start = 0\n"),
    ("tool results reset the window",
     'if any(b.get("type") == "tool_result" for b in blocks):\n            return False',
     "if False:\n            return False"),
    ("image-only prompts not seen", 'other = any(b.get("type") != "text" for b in blocks)',
     "other = False"),
    ("blank prompts reset the window", "    return bool(text) or other", "    return True"),
    ("harness-injected records reset the window", _SKIP,
     'if entry.get("isSidechain") or entry.get("isCompactSummary"):'),
    ("subagent prompts reset the window", _SKIP,
     'if entry.get("isMeta") or entry.get("isCompactSummary"):'),
    ("compaction summaries reset the window", _SKIP,
     'if entry.get("isSidechain") or entry.get("isMeta"):'),
    ("non-human origin resets the window",
     'if isinstance(origin, dict) and origin.get("kind") != "human":', "if False:"),
    ("task notices without origin reset the window",
     'if text.startswith("<task-notification>"):', "if False:"),
    # --- modes ---
    ("on by default", _OFF, 'if v in ("off", "0", "false", "no"):\n        return "off"'),
    ("off values ignored", _OFF, 'if v in ("",):\n        return "off"'),
    ("warn behaves as strict", _CHANGE_GATE, "if change not in (_CHANGE_NOTES, _CHANGE_NONE):"),
    ("strict behaves as warn", _CHANGE_GATE, "if change != _CHANGE_NOTES:"),
    ("unknown value means strict", 'return "strict" if v == "strict" else "warn"',
     'return "strict"'),
    # --- wiring ---
    ("promise check can block", "    if note:\n        emit_warn(note)",
     "    if note:\n        emit_block(note)"),
    ("no done-claim: promise note dropped", "    if not claims:\n        _ok_or_note(promise_note)",
     "    if not claims:\n        emit_ok()"),
    ("cleared done-claim: promise note dropped",
     "    if log_ok and run_ok and not narrow_only:\n        _ok_or_note(promise_note)",
     "    if log_ok and run_ok and not narrow_only:\n        emit_ok()"),
    ("narrowed-run message drops the note",
     _TAIL + '    if evidence != "log" and not run_ok:',
     _NO_TAIL + '    if evidence != "log" and not run_ok:'),
    ("no-run message drops the note", _TAIL + "\n    reason = (", _NO_TAIL + "\n    reason = ("),
    ("log-mode message drops the note",
     'f"Override: CLAIM_CHECK_ENFORCE_MODE=warn or =off"\n    ) + promise_tail\n',
     'f"Override: CLAIM_CHECK_ENFORCE_MODE=warn or =off"\n    )\n'),
)


def _run_suite(hooks_copy):
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         str(hooks_copy / "tests" / TEST)],
        capture_output=True, text=True, env=_ENV,
    )
    killers = [ln.split("::")[-1].split(" ")[0] for ln in r.stdout.splitlines()
               if ln.startswith("FAILED")]
    return r.returncode, ", ".join(sorted({k.replace("test_", "", 1).split("[")[0]
                                           for k in killers}))


def main():
    src = (ROOT / "hooks" / "claim_check_hook.py").read_text()
    survivors, rows = [], []
    with tempfile.TemporaryDirectory() as td:
        hooks_copy = Path(td) / "hooks"
        shutil.copytree(ROOT / "hooks", hooks_copy,
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        rc, _ = _run_suite(hooks_copy)
        if rc != 0:
            print("BASELINE FAILED — unmutated copy does not pass; fix that first.")
            return 1
        for name, old, new in MUTATIONS:
            n = src.count(old)
            if n != 1:
                rows.append((name, "SKIPPED", f"source text found {n}x, need 1"))
                survivors.append(name)
                continue
            (hooks_copy / "claim_check_hook.py").write_text(src.replace(old, new))
            rc, killer = _run_suite(hooks_copy)
            # A kill is a named failing test. A nonzero exit with no FAILED line is a
            # collection/import error: the mutant was never exercised, so it is not a kill.
            killed = rc != 0 and bool(killer)
            status = "KILLED" if killed else ("ERROR" if rc != 0 else "SURVIVED")
            rows.append((name, status, killer or ("pytest exit %d, no failing test" % rc)))
            if not killed:
                survivors.append(name)
        (hooks_copy / "claim_check_hook.py").write_text(src)
    for name, status, killer in rows:
        print(f"{status:9} {name:46} {killer[:80]}")
    print(f"\n{len([r for r in rows if r[1] == 'KILLED'])}/{len(MUTATIONS)} killed")
    return 0 if not survivors else 1


if __name__ == "__main__":
    sys.exit(main())
