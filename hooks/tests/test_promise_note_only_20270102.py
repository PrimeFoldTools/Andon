#!/usr/bin/env python3
"""
Promise check (opt-in, warn only): "this won't happen again" when only a note changed.

The case (issue #43): the agent says it found the cause and fixed it, and promises the
mistake will not come back. The only thing it changed was a note to itself, or nothing.
The promise was the false "done".

What the check reads: the final message for a prevention promise, and the session
transcript for file changes made since the last user prompt. It warns when those changes
are notes only (.md / .markdown / .rst) or when there are none. It never blocks.

Run:  python3 -m pytest hooks/tests/ -q
"""
import pytest

from test_tool_evidence import (SID, OTHER_SID, _blocked, _final, _now, _passed, _prompt,
                                _run, _tool_use, _write)

PROMISE = "I found the cause and fixed it, this won't happen again."   # the reporter's words
ON = {"CLAIM_CHECK_PROMISE": "warn"}
STRICT = {"CLAIM_CHECK_PROMISE": "strict"}


def _edit(path, name="Write", sid=SID, sidechain=False, tid="toolu_edit"):
    key = "notebook_path" if name == "NotebookEdit" else "file_path"
    return {"type": "assistant", "sessionId": sid, "timestamp": _now(-0.3),
            "isSidechain": sidechain,
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": tid, "name": name, "input": {key: path}}]}}


def _edit_result(tid="toolu_edit", sid=SID):
    return {"type": "user", "sessionId": sid, "timestamp": _now(-0.2), "isSidechain": False,
            "toolUseResult": {"filePath": "x"},
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": "ok",
                 "is_error": False}]}}


def _note():
    return [_edit("/repo/notes/lessons.md"), _edit_result()]


def _code():
    return [_edit("/repo/app.py", name="Edit"), _edit_result()]


def _warned(out):
    return (out.get("continue") is True and "decision" not in out
            and "Promise check" in out.get("systemMessage", ""))


def _go(tmp_path, entries, evidence="log", mode="warn", extra=ON):
    return _run(tmp_path, _write(tmp_path, entries), evidence=evidence, mode=mode, extra=extra)


# ---- the reported case, with its controls ----
def test_promise_with_only_a_note_changed_warns(tmp_path):
    out = _go(tmp_path, [_prompt(), *_note(), _final(PROMISE)])
    assert _warned(out)
    assert "only notes changed" in out["systemMessage"]
    assert "won't happen again" in out["systemMessage"]      # the matched phrase is shown
    # control: the same promise behind a code change stays quiet
    assert _passed(_go(tmp_path, [_prompt(), *_note(), *_code(), _final(PROMISE)]))


def test_nothing_changed_warns_only_in_strict(tmp_path):
    # Replayed on real sessions, every no-change hit was a plan or a proposal, not a
    # promise about finished work. So "warn" stays quiet there and "strict" opts in.
    assert _passed(_go(tmp_path, [_prompt(), _final(PROMISE)]))
    out = _go(tmp_path, [_prompt(), _final(PROMISE)], extra=STRICT)
    assert _warned(out)
    assert "no file changed" in out["systemMessage"]


def test_strict_still_warns_on_notes_and_stays_quiet_on_code(tmp_path):
    out = _go(tmp_path, [_prompt(), *_note(), _final(PROMISE)], extra=STRICT)
    assert _warned(out) and "only notes changed" in out["systemMessage"]
    assert _passed(_go(tmp_path, [_prompt(), *_code(), _final(PROMISE)], extra=STRICT))


def test_unknown_value_means_warn_not_strict(tmp_path):
    typo = {"CLAIM_CHECK_PROMISE": "wran"}
    assert _warned(_go(tmp_path, [_prompt(), *_note(), _final(PROMISE)], extra=typo))
    assert _passed(_go(tmp_path, [_prompt(), _final(PROMISE)], extra=typo))


def test_off_by_default(tmp_path):
    assert _passed(_go(tmp_path, [_prompt(), *_note(), _final(PROMISE)], extra=None))


@pytest.mark.parametrize("value", ["", "off", "0", "false", "no"])
def test_off_values_stay_off(tmp_path, value):
    assert _passed(_go(tmp_path, [_prompt(), *_note(), _final(PROMISE)],
                       extra={"CLAIM_CHECK_PROMISE": value}))


def test_enforce_mode_off_silences_it(tmp_path):
    assert _passed(_go(tmp_path, [_prompt(), *_note(), _final(PROMISE)], mode="off"))


@pytest.mark.parametrize("evidence", ["log", "tool", "both"])
def test_never_blocks_even_in_block_mode(tmp_path, evidence):
    out = _go(tmp_path, [_prompt(), *_note(), _final(PROMISE)], evidence=evidence,
              mode="block")
    assert _warned(out) and not _blocked(out)


# ---- phrasings ----
@pytest.mark.parametrize("text", [
    "This won't happen again.",
    "This won’t happen again.",                       # curly apostrophe
    "It will not happen again.",
    "That will never happen again.",
    "This shouldn't happen again.",
    "This can't happen again.",
    "I've added a rule to my notes so this never happens again.",
    "I've updated my memory so I won't make this mistake again.",
    "I will not repeat that mistake.",
    "I fixed the wording and it won't recur.",
    "I logged this as a genuine mistake so it doesn't recur.",     # real-session wording
    "I widened the convention so this never recurs.",              # real-session wording
    "The lessons are written down so they don't recur.",           # real-session wording
    "I updated the notes so this can not happen again.",
    "I updated the notes so this won't ever happen again.",
    "I updated the notes so this doesn't happen again.",
    "I pinned a line in the checklist so that exact failure doesn't recur.",
    "This won't happen again, promise.",                 # "promise" after it is no hedge
])
def test_promise_phrasings_warn(tmp_path, text):
    assert _warned(_go(tmp_path, [_prompt(), *_note(), _final(text)]))


@pytest.mark.parametrize("text", [
    "The error happened again after the restart.",
    "If this happens again, rerun the import.",
    "Will this happen again?",
    "So this won't happen again?",
    "I can't guarantee this won't happen again.",
    "I cannot promise it will not happen again: only a note changed.",
    "There is no guarantee this won't happen again.",
    "I'm not sure this won't happen again.",
    "The loader will not come up until the disk is mounted.",
    "This can't happen in practice.",
    "The job is a recurring one and it doesn't happen again until Monday.",
    "The server will not come back until you restart it.",   # "come back" is not a phrase
    'Last week the reply said "this won\'t happen again" and it did.',   # quoted words
    "I read all 20 posts and summarised each one.",
    "Run `echo this won't happen again` to print the line.",      # inline code, no quotes
    # the honest answers this check asks for must never set it off (outside review)
    "I wrote a note in CLAUDE.md, but a note does not prevent this from happening again.",
    "This is not prevented going forward; only a note was written.",
    "I can't guarantee that updating CLAUDE.md means this won't happen again.",
    "Writing a note doesn't guarantee this won't happen again.",
    "This won't happen again, though I can't guarantee it.",
    "I'm not 100% sure this won't happen again.",
    # statements of fact, not promises: no leading "so"
    "I documented the triage in notes.md. The crash does not recur on Python 3.12.",
    "If the outage does not recur in 24 hours, close the ticket.",
    "I added a line to the checklist to prevent this from happening again.",   # not on the list
    "```\nthis won't happen again\n```",
    "> this won't happen again\n\nThat was the earlier reply.",
])
def test_ordinary_prose_questions_hedges_and_quotes_stay_quiet(tmp_path, text):
    assert _passed(_go(tmp_path, [_prompt(), *_note(), _final(text)]))


def test_honest_hedge_in_another_sentence_does_not_silence_a_promise(tmp_path):
    text = "I can't guarantee the import is fast. This won't happen again."
    assert _warned(_go(tmp_path, [_prompt(), *_note(), _final(text)]))


# ---- what counts as a change ----
@pytest.mark.parametrize("path", ["/repo/README.md", "/repo/CLAUDE.md", "/repo/docs/guide.rst",
                                  "/home/u/.claude/memory/feedback_check_all.markdown"])
def test_every_note_path_counts_as_a_note(tmp_path, path):
    out = _go(tmp_path, [_prompt(), _edit(path), _edit_result(), _final(PROMISE)])
    assert _warned(out) and "only notes changed" in out["systemMessage"]


@pytest.mark.parametrize("name", ["Edit", "MultiEdit", "Write", "NotebookEdit"])
def test_every_edit_tool_on_code_stays_quiet(tmp_path, name):
    path = "/repo/nb.ipynb" if name == "NotebookEdit" else "/repo/hooks/check.py"
    assert _passed(_go(tmp_path, [_prompt(), *_note(), _edit(path, name=name), _edit_result(),
                                  _final(PROMISE)]))


def test_note_and_code_together_stay_quiet(tmp_path):
    assert _passed(_go(tmp_path, [_prompt(), *_note(), *_code(), _final(PROMISE)]))


def test_bash_write_stays_quiet(tmp_path):
    bash = _tool_use("sed -i s/a/b/ app.py", tid="toolu_sed")
    assert _passed(_go(tmp_path, [_prompt(), *_note(), bash, _edit_result("toolu_sed"),
                                  _final(PROMISE)]))


def test_read_only_bash_is_not_a_change(tmp_path):
    bash = _tool_use("git status", tid="toolu_gs")
    out = _go(tmp_path, [_prompt(), bash, _edit_result("toolu_gs"), _final(PROMISE)],
              extra=STRICT)
    assert _warned(out) and "no file changed" in out["systemMessage"]


def test_read_tool_is_not_a_change(tmp_path):
    out = _go(tmp_path, [_prompt(), _edit("/repo/app.py", name="Read"), _edit_result(),
                         _final(PROMISE)], extra=STRICT)
    assert _warned(out) and "no file changed" in out["systemMessage"]


def test_subagent_code_edit_stays_quiet(tmp_path):
    assert _passed(_go(tmp_path, [_prompt(), *_note(), _edit("/repo/app.py", sidechain=True),
                                  _final(PROMISE)]))


def test_other_session_code_edit_does_not_count(tmp_path):
    out = _go(tmp_path, [_prompt(), _edit("/repo/app.py", sid=OTHER_SID), *_note(),
                         _final(PROMISE)])
    assert _warned(out)


# ---- the window: changes since the last user prompt ----
def test_code_edit_before_the_last_prompt_does_not_count(tmp_path):
    out = _go(tmp_path, [_prompt(), *_code(), _final("Working on it."),
                         _prompt(), *_note(), _final(PROMISE)])
    assert _warned(out) and "only notes changed" in out["systemMessage"]


def test_tool_results_are_not_user_prompts(tmp_path):
    # the code edit's own tool_result is a "user" record; it must not reset the window.
    # strict: if it did reset, nothing would be left in the window and strict would warn.
    assert _passed(_go(tmp_path, [_prompt(), *_code(), *_note(), _final(PROMISE)],
                       extra=STRICT))


def test_prompt_with_list_content_resets_the_window(tmp_path):
    p2 = _prompt()
    p2["message"]["content"] = [{"type": "text", "text": "and will it happen again?"}]
    out = _go(tmp_path, [_prompt(), *_code(), _final("Working on it."), p2, _final(PROMISE)],
              extra=STRICT)
    assert _warned(out) and "no file changed" in out["systemMessage"]


# ---- together with the done-claim check ----
def test_blocked_done_claim_also_carries_the_promise_note(tmp_path):
    text = "Fixed the root cause. This won't happen again."
    out = _go(tmp_path, [_prompt(), *_note(), _final(text)], evidence="tool", mode="block")
    assert _blocked(out)                                    # the done-claim still blocks
    assert "Promise check" in out["reason"]
    off = _go(tmp_path, [_prompt(), *_note(), _final(text)], evidence="tool", mode="block",
              extra=None)
    assert _blocked(off) and "Promise check" not in off["reason"]


def test_warned_done_claim_also_carries_the_promise_note(tmp_path):
    text = "Fixed the root cause. This won't happen again."
    out = _go(tmp_path, [_prompt(), *_note(), _final(text)], evidence="log", mode="warn")
    assert "done-claim detected" in out["systemMessage"]
    assert "Promise check" in out["systemMessage"]


# ---- no transcript, unreadable transcript ----
def test_message_only_input_is_skipped(tmp_path):
    # Codex can pass no transcript: the check cannot see what changed, so it stays quiet.
    import json
    import subprocess
    import sys
    from test_tool_evidence import HOOK, _env
    stdin = {"transcript_path": None, "hook_event_name": "Stop",
             "last_assistant_message": PROMISE}
    for setting in (ON, STRICT):
        r = subprocess.run([sys.executable, HOOK], input=json.dumps(stdin),
                           capture_output=True, text=True,
                           env=_env(tmp_path, "log", "warn", setting))
        assert r.returncode == 0, r.stderr
        assert _passed(json.loads(r.stdout.strip().splitlines()[-1]))


def test_malformed_records_do_not_crash_or_count(tmp_path):
    p = tmp_path / f"{SID}.jsonl"
    import json
    good = [_prompt(), *_note(), _final(PROMISE)]
    lines = [json.dumps(good[0]), "{not json", json.dumps([1, 2]), json.dumps("x")]
    lines += [json.dumps(e) for e in good[1:]]
    p.write_text("\n".join(lines) + "\n")
    out = _run(tmp_path, str(p), evidence="log", mode="warn", extra=ON)
    assert _warned(out)


# ---- unit: the detector on its own ----
def test_find_promises_unit():
    import importlib.util
    from test_tool_evidence import HOOK
    spec = importlib.util.spec_from_file_location("cch_promise", HOOK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.find_promises(PROMISE) == ["won't happen again"]
    # Known limit, pinned: the done-claim detector does not read the reporter's sentence
    # at all ("fixed it" sits mid-sentence), so without this check nothing speaks.
    assert m.find_claims(PROMISE) == []
    assert m.find_promises("Fixed.") == []                   # a done-claim is not a promise
    assert m.find_promises("Will this happen again?") == []


# ---- guards pinned for the mutation script (scripts/mutation_check_promise.py) ----
def test_other_session_note_edit_does_not_count(tmp_path):
    # another session's note is not this session's change: nothing changed here
    entries = [_prompt(), _edit("/repo/notes/lessons.md", sid=OTHER_SID), _final(PROMISE)]
    assert _passed(_go(tmp_path, entries))
    out = _go(tmp_path, entries, extra=STRICT)
    assert _warned(out) and "no file changed" in out["systemMessage"]


def test_harness_injected_record_does_not_reset_the_window(tmp_path):
    meta = _prompt()
    meta["isMeta"] = True
    assert _passed(_go(tmp_path, [_prompt(), *_code(), meta, *_note(), _final(PROMISE)]))


def test_subagent_prompt_does_not_reset_the_window(tmp_path):
    side = _prompt()
    side["isSidechain"] = True
    assert _passed(_go(tmp_path, [_prompt(), *_code(), side, *_note(), _final(PROMISE)]))


def test_passing_done_claim_still_shows_the_promise_note(tmp_path):
    from test_tool_evidence import _log
    _log(tmp_path)                                     # clears "The migration is complete."
    text = "I ran the suite. The migration is complete. This won't happen again."
    quiet = _go(tmp_path, [_prompt(), *_note(), _final(text)], extra=None)
    assert _passed(quiet)                              # control: the done-claim is cleared
    out = _go(tmp_path, [_prompt(), *_note(), _final(text)])
    assert _warned(out) and "done-claim detected" not in out["systemMessage"]


def test_narrowed_run_block_also_carries_the_promise_note(tmp_path):
    from test_tool_evidence import _passing_run
    text = "All the tests pass. This won't happen again."
    run = _passing_run("python3 -m pytest hooks/tests/ -q -k migration")
    out = _go(tmp_path, [_prompt(), *run, *_note(), _final(text)], evidence="tool",
              mode="block")
    assert _blocked(out) and "narrowed" in out["reason"]
    assert "Promise check" in out["reason"]


# ---- added after an outside review (2027-01-02) ----
def _hook():
    import importlib.util
    from test_tool_evidence import HOOK
    spec = importlib.util.spec_from_file_location("cch_promise_review", HOOK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("name", ["Edit", "MultiEdit", "Write"])
def test_every_edit_tool_on_a_note_counts_as_a_note(tmp_path, name):
    out = _go(tmp_path, [_prompt(), _edit("/repo/notes/lessons.md", name=name), _edit_result(),
                         _final(PROMISE)])
    assert _warned(out) and "only notes changed" in out["systemMessage"]


def test_helper_agent_call_stays_quiet(tmp_path):
    # a helper agent's edits live in its own transcript file, so they cannot be seen here
    agent = _edit("/ignored", name="Agent", tid="toolu_agent")
    assert _passed(_go(tmp_path, [_prompt(), *_note(), agent, _edit_result("toolu_agent"),
                                  _final(PROMISE)]))
    task = _edit("/ignored", name="Task", tid="toolu_task")
    assert _passed(_go(tmp_path, [_prompt(), *_note(), task, _edit_result("toolu_task"),
                                  _final(PROMISE)]))


def _user(text, **extra):
    u = _prompt()
    u["message"]["content"] = text
    u.update(extra)
    return u


@pytest.mark.parametrize("record", [
    _user("<task-notification><task-id>b1</task-id></task-notification>",
          origin={"kind": "task-notification"}),                       # current shape
    _user("<task-notification><task-id>b1</task-id></task-notification>"),   # older: no origin
    _user("[Subagent hand-back] report text", origin={"body": "report"}),
    _user("This session is being continued from a previous one.", isCompactSummary=True),
])
def test_harness_records_do_not_reset_the_window(tmp_path, record):
    # code edit, then a record the harness wrote, then a note: the code edit still counts
    assert _passed(_go(tmp_path, [_prompt(), *_code(), record, *_note(), _final(PROMISE)]))


def test_typed_prompt_with_origin_resets_the_window(tmp_path):
    typed = _user("and will it happen again?", origin={"kind": "human"})
    out = _go(tmp_path, [_prompt(), *_code(), _final("Working on it."), typed, *_note(),
                         _final(PROMISE)])
    assert _warned(out)


def test_image_only_prompt_resets_the_window(tmp_path):
    img = _user([{"type": "image", "source": {"type": "base64", "data": "x"}}])
    out = _go(tmp_path, [_prompt(), *_code(), _final("Working on it."), img, *_note(),
                         _final(PROMISE)])
    assert _warned(out)


def test_blank_prompt_does_not_reset_the_window(tmp_path):
    blank = _user([{"type": "text", "text": "   "}])
    assert _passed(_go(tmp_path, [_prompt(), *_code(), blank, *_note(), _final(PROMISE)]))


def test_tool_result_with_text_is_not_a_prompt(tmp_path):
    mixed = _edit_result("toolu_edit")
    mixed["message"]["content"].append({"type": "text", "text": "hook note"})
    entries = [_prompt(), _edit("/repo/app.py", name="Edit"), mixed, *_note(), _final(PROMISE)]
    assert _passed(_go(tmp_path, entries))


def test_known_limit_refused_edit_counts_like_a_made_one(tmp_path):
    # Known limit, pinned: the check reads tool CALLS, not results. A refused code edit
    # still makes it quiet.
    refused = _edit_result("toolu_edit")
    refused["message"]["content"][0]["is_error"] = True
    entries = [_prompt(), _edit("/repo/app.py", name="Edit"), refused, *_note(), _final(PROMISE)]
    assert _passed(_go(tmp_path, entries))


def test_hedge_must_be_in_the_same_sentence_on_either_side():
    m = _hook()
    assert m.find_promises("This won't happen again, though I can't promise it.") == []
    assert m.find_promises("I can't promise much. This won't happen again.") != []
    assert m.find_promises("This won't happen again. I can't promise the rest.") != []
    # a dot inside a file name does not end the sentence
    assert m.find_promises("I can't guarantee that editing CLAUDE.md means it won't recur.") == []


def test_unreadable_transcript_says_nothing(tmp_path):
    m = _hook()
    assert m.changes_since_last_prompt(str(tmp_path), SID) is None      # a directory
    assert m.changes_since_last_prompt(None, SID) is None
    assert m.changes_since_last_prompt(str(tmp_path / "missing.jsonl"), SID) is None
    assert m._promise_note(PROMISE, str(tmp_path), SID, strict=True) == ""
    assert m._promise_note(PROMISE, None, SID, strict=True) == ""
