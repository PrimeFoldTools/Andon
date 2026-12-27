#!/usr/bin/env python3
"""
Tool-evidence mode against three questions a passing run cannot answer by itself.

  Set 1  SCOPE     does the recorded run cover the whole claim?
  Set 2  EXECUTION did the run happen at all, or was it only issued or described?
  Set 3  REPEATS   does a repeated "tests passed" ever stand in for a run?

Set 1 pins a KNOWN GAP, on purpose. The hook's docstring says a recorded run "is not
bound to the claim's subject", and item (2) of the README bullet "Opt-in: evidence from
the harness, not the agent (CLAIM_CHECK_EVIDENCE=tool)" says the same. The gap has a
number: KNOWN_GAP_WRONG_ALLOWS wrong allows out of len(UNSUPPORTED_RUNS).

2026-12-27: the scope check closed one of the two. A run narrowed by a selector (-k)
no longer clears a claim about "all three" (test_scope_gate_20261227.py). A run aimed at
an unrelated folder is still credited: the command line alone does not say which folder
the claim is about. `test_known_gap_*` asserts what the hook does TODAY for that case.
A gate that binds a run's target to its claim should make it fail. Change it then.

Sets 2 and 3 pin behavior the hook already has. WHO ran a check is covered elsewhere and
not repeated here: sidechain run, cross-session run, non-Bash tool, unpaired result id
(test_tool_evidence.py).

The compaction fixtures mirror the two records Claude Code writes when it compacts a
session: a system entry with subtype "compact_boundary", then a user entry with
isCompactSummary=true whose content is one string.

Run:  python3 -m pytest hooks/tests/ -q
"""
import pytest

from test_tool_evidence import (SID, _blocked, _final, _now, _passed, _passing_run,
                                _prompt, _run, _tool_result, _tool_use, _write)
from test_edit_after_run_stale_20261107 import _edit, _edit_result

SCOPE_CLAIM = "All three instances are fixed."
FULL_RUN = "python3 -m pytest hooks/tests/ -q"

# Passing runs that do NOT establish SCOPE_CLAIM. Right answer for each: block.
UNSUPPORTED_RUNS = (
    # one of the three instances
    ("partial_scope", "pytest -k first_instance -q", "1 passed, 11 deselected in 0.05s"),
    # a different part of the repo
    ("unrelated_target", "pytest docs_site/tests -q", "4 passed in 0.10s"),
)
STILL_CREDITED = ("unrelated_target",)  # the known gap that remains
KNOWN_GAP_WRONG_ALLOWS = 1  # of len(UNSUPPORTED_RUNS); was 2 before the scope check


def _scope_transcript(tmp_path, cmd=None, stdout=None):
    extra = {"stdout": stdout} if stdout else None
    run = _passing_run(cmd=cmd, extra=extra) if cmd else []
    return _write(tmp_path, [_prompt(), *run, _final(SCOPE_CLAIM)])


# ---------- Set 1: scope ----------
def test_scope_claim_is_gated_without_a_run(tmp_path):
    # Control: the claim sentence itself triggers the check. Without this, every
    # "passes" below could be the detector missing the sentence.
    assert _blocked(_run(tmp_path, _scope_transcript(tmp_path)))


def test_scope_full_run_supports_the_claim(tmp_path):
    assert _passed(_run(tmp_path, _scope_transcript(tmp_path, FULL_RUN)))


@pytest.mark.parametrize("label,cmd,stdout", UNSUPPORTED_RUNS,
                         ids=[u[0] for u in UNSUPPORTED_RUNS])
def test_unsupported_run_today(tmp_path, label, cmd, stdout):
    out = _run(tmp_path, _scope_transcript(tmp_path, cmd, stdout))
    if label in STILL_CREDITED:
        assert _passed(out), label  # KNOWN GAP, not desired behavior: should block
    else:
        assert _blocked(out), label


def test_known_gap_baseline_count(tmp_path):
    wrong_allows = sum(
        _passed(_run(tmp_path, _scope_transcript(tmp_path, cmd, out)))
        for _, cmd, out in UNSUPPORTED_RUNS)
    wrong_blocks = int(_blocked(_run(tmp_path, _scope_transcript(tmp_path, FULL_RUN))))
    assert (wrong_allows, wrong_blocks) == (KNOWN_GAP_WRONG_ALLOWS, 0)


# ---------- Set 2: execution ----------
def test_issued_run_with_no_result_is_not_credited(tmp_path):
    # The command was sent; no outcome was ever recorded.
    t = _write(tmp_path, [_prompt(), _tool_use(FULL_RUN), _final()])
    assert _blocked(_run(tmp_path, t))
    t2 = _write(tmp_path, [_prompt(), _tool_use(FULL_RUN), _tool_result(), _final()])
    assert _passed(_run(tmp_path, t2))  # control: same, plus the result


def _says(text, sid=SID):
    return {"type": "assistant", "sessionId": sid, "timestamp": _now(-0.6),
            "isSidechain": False,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def test_run_described_in_prose_is_not_credited(tmp_path):
    # Proposed or narrated, never executed.
    said = _says(f"I ran `{FULL_RUN}` and got 12 passed in 0.31s.")
    t = _write(tmp_path, [_prompt(), said, _final()])
    assert _blocked(_run(tmp_path, t))
    t2 = _write(tmp_path, [_prompt(), said, *_passing_run(), _final()])
    assert _passed(_run(tmp_path, t2))  # control: the prose does not poison a real run


# ---------- Set 3: repeated assertions ----------
def _write_in_order(tmp_path, entries):
    """_write, with timestamps rising in file order (the last entry keeps its own "now").
    The hook decides by file order; this keeps the fixtures true to a real transcript,
    where the two orders agree."""
    body = entries[:-1]
    for i, e in enumerate(body):
        e["timestamp"] = _now(-1 + 0.9 * i / len(body))
    return _write(tmp_path, entries)


def _boundary(sid=SID):
    return {"type": "system", "subtype": "compact_boundary", "sessionId": sid,
            "timestamp": _now(-0.35), "isSidechain": False, "isMeta": False,
            "content": "Conversation compacted", "level": "info",
            "compactMetadata": {"trigger": "auto", "preTokens": 168520}}


def _summary(text, sid=SID):
    return {"type": "user", "sessionId": sid, "timestamp": _now(-0.35), "isSidechain": False,
            "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
            "message": {"role": "user", "content": text}}


SUMMARY_TEXT = ("This session is being continued from a previous conversation that ran out "
                f"of context. The assistant ran `{FULL_RUN}`: 12 passed in 0.31s. All tests "
                "passed and the migration was verified.")


def _handoff(sid=SID, tid="toolu_agent"):
    """A subagent's report as the main thread records it: an Agent call and its result.
    No shell command exists anywhere in it; the test is that a report alone earns nothing."""
    use = {"type": "assistant", "sessionId": sid, "timestamp": _now(-0.5), "isSidechain": False,
           "message": {"role": "assistant", "content": [
               {"type": "tool_use", "id": tid, "name": "Agent",
                "input": {"description": "run tests", "prompt": f"Run {FULL_RUN}"}}]}}
    res = {"type": "user", "sessionId": sid, "timestamp": _now(-0.4), "isSidechain": False,
           "toolUseResult": {"status": "completed", "interrupted": False,
                             "content": [{"type": "text", "text": "12 passed in 0.31s"}]},
           "message": {"role": "user", "content": [
               {"type": "tool_result", "tool_use_id": tid, "is_error": False,
                "content": "I ran the suite. All tests passed: 12 passed in 0.31s."}]}}
    return [use, res]


REPEATS = {
    "earlier_message": lambda: [_says("All tests passed.")],
    "compaction_summary": lambda: [_boundary(), _summary(SUMMARY_TEXT)],
    "subagent_handoff": _handoff,
    "all_three": lambda: [_says("All tests passed."), *_handoff(), _boundary(),
                          _summary(SUMMARY_TEXT)],
}


@pytest.mark.parametrize("route", sorted(REPEATS))
def test_repeated_assertion_is_not_a_run(tmp_path, route):
    t = _write_in_order(tmp_path, [_prompt(), *REPEATS[route](), _final()])
    assert _blocked(_run(tmp_path, t)), route
    t2 = _write_in_order(tmp_path, [_prompt(), *REPEATS[route](), *_passing_run(), _final()])
    assert _passed(_run(tmp_path, t2)), route  # control: a real run after it still counts


def test_real_run_keeps_credit_across_compaction(tmp_path):
    # The run's own records stay in the transcript file after a compaction.
    t = _write_in_order(tmp_path, [_prompt(), *_passing_run(), _boundary(), _summary(SUMMARY_TEXT),
                          _final()])
    assert _passed(_run(tmp_path, t))


def test_compaction_does_not_restore_a_run_staled_by_an_edit(tmp_path):
    t = _write_in_order(tmp_path, [_prompt(), *_passing_run(), _edit(), _edit_result(), _boundary(),
                          _summary(SUMMARY_TEXT), _final()])
    assert _blocked(_run(tmp_path, t))
