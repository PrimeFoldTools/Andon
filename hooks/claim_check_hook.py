#!/usr/bin/env python3
"""
claim_check_hook.py — Stop-hook enforcer skeleton.

Blocks turn-end if the assistant claims "done / shipped / verified / complete"
without a recent verification log entry that refers to that specific claim and
was written in the same session. Make the agent's done-claim mean something.

USAGE
  1. Copy hooks/claim_check_hook.py + hooks/log_claim.py into your agent config dir
     (e.g. ~/.claude/hooks/).
  2. Register as a Stop hook in settings.json — MERGE into any existing "Stop" array,
     don't overwrite it:
       { "hooks": { "Stop": [{ "matcher": "*",
           "hooks": [{ "type": "command",
             "command": "CLAIM_CHECK_ENFORCE_MODE=warn python3 /abs/path/to/claim_check_hook.py" }] }] } }
  3. Tell your agent (in CLAUDE.md) that after it verifies a done-claim it must log it:
       python3 /abs/path/to/log_claim.py "what I claimed" "how I verified it"
     log_claim.py creates ~/.claude/state/claim_checks/log.jsonl on first run.
  4. Test it fired:
       echo '{"transcript_path":"/dev/null"}' | python3 claim_check_hook.py
       → should print {"continue": true, ...}
  5. Modes (default = warn; promote to block once you trust it):
       CLAIM_CHECK_ENFORCE_MODE=warn    # surface a warning, don't block  (DEFAULT)
       CLAIM_CHECK_ENFORCE_MODE=block   # block turn-end until a fresh log entry exists
       CLAIM_CHECK_ENFORCE_MODE=off     # silent pass-through
  6. Evidence source (opt-in, v0.2; independent of the mode above):
       CLAIM_CHECK_EVIDENCE=log     # the agent's own log_claim.py line           (DEFAULT)
       CLAIM_CHECK_EVIDENCE=tool    # a harness-recorded PASSING verification run in the
                                    # transcript, this session, inside the window
       CLAIM_CHECK_EVIDENCE=both    # both of the above
     A non-blank unrecognized value is treated as "both" (strictest), not as "log"; a
     blank value means "log". In tool/both mode an internal error fails CLOSED.
     The message checked is the hook input's last_assistant_message when it is a string;
     otherwise the transcript's newest assistant entry. If that entry is stale (older than
     STALE_THRESHOLD_S), log mode passes; tool/both mode re-reads for up to STALE_RETRY_S,
     then fails CLOSED. See HOOK_INSTALL.md, "Which message is checked".
     CLAIM_CHECK_VERIFY_COMMANDS="pytest,make test" overrides the allowlist.
  7. Promise check (opt-in, warn only; independent of the two settings above):
       CLAIM_CHECK_PROMISE=warn     # "this won't happen again" when, since the last typed
                                    # prompt, the session edited only notes (.md/.rst)
       CLAIM_CHECK_PROMISE=strict   # ... or changed no file at all
     It never blocks and needs the transcript. It reads tool calls, not whether a change
     works. See HOOK_INSTALL.md section 7 and DEFECT_LEDGER.md D-020.

NOTE — this is a STOP hook; Stop hooks block with {"decision": "block"}.
A PreToolUse hook uses a DIFFERENT schema ({"hookSpecificOutput": {"permissionDecision": "deny"}}).
The two are NOT interchangeable — using the wrong one is a silent no-op.

KNOWN LIMITS (binding is a forcing function, not a cryptographic guarantee):
  - Binding is by content-token overlap: it establishes TOPICAL correspondence, not proof.
    An agent that names the subject in its verification without doing the work can pass
    (legible on the record), and an incidental shared word — a file extension ("py"), an
    adverb ("successfully"), a number ("200") — can bind unrelated claim/evidence.
  - A truly subjectless closure ("Done." with no other content in the turn) is unbindable
    and degrades to a same-session freshness floor (still stronger than global freshness).
  - Two claims in the SAME sentence share that sentence's subject tokens (claims in
    DIFFERENT sentences are bound separately).
  - log_claim.py records the session from CLAUDE_CODE_SESSION_ID (set by Claude Code) or
    CODEX_SESSION_ID / CODEX_THREAD_ID (set by Codex CLI). Under a harness that sets none of
    them, entries are session-less and cannot clear a session-bound
    claim — the verification must run in the same session that makes the claim.
  - CLAIM_CHECK_EVIDENCE=tool reads the transcript, which the agent's own Bash can still
    append to: forging a passing run is possible — deliberate, and the call that writes it
    is recorded, though the forging code can hide inside a script that call runs. A
    recorded run is not bound to the claim's subject (any passing pytest covers "the
    migration is complete"), and it says nothing about whether the tests are meaningful.
    One part of scope IS checked: a test run narrowed on its own command line (-k, -m,
    a file.py::test id, --deselect, --ignore, go -run, jest -t, cargo --lib, a named
    unittest ...) does not clear a claim that speaks for the whole: all / every / each /
    both / entire / whole / full suite as the claim's subject or object, or counting the
    tests anywhere in its sentence. A linter beside it does not widen it. Still
    credited: a run aimed at an unrelated folder or package, one tox environment or nox
    session, a subset chosen by config or a script, `npm test -- -t 5000` (read as a
    timeout), and a narrowed run behind a claim with no such word. A run can also
    predate a file change the edit check cannot see. The allowlist credits a
    command LINE (the harness-recorded input.command), not the program that ran: a fake
    `pytest` on PATH, ./pytest, a shell function or (global) alias named pytest passes.
    Only the Bash tool's record shape is verified; Monitor, MCP tools, PowerShell and
    subagent (sidechain) runs are not credited. A block holds one turn (stop_hook_active).
  - "**DONE** Want me to deploy?" (a bold marker followed by a question on the same line) is
    exempted as a question — genuinely ambiguous; terminator-ended closures ("Done. Anything
    else?") are treated as completed assertions and DO gate. Plain bullet closers
    ("- Fixed the auth bug.") are a known detector-recall gap, tracked with issue #3.

CUSTOMIZE
  - COMPLETION_VERBS — closure verbs that trigger the check (kept tight to avoid false-fires).
  - OPT_IN_VERBS — looser verbs; enable only if your domain needs them.
  - CLOSURE_NOUNS — subjects for the bare "Task complete!" / "Migration done." form.
  - CLAIM_CHECK_FRESH_MIN — "fresh" window (15 is forgiving; don't go below ~5).
  - OVERLAP_MIN_TOKENS — content tokens a log entry must share with the claim (default 1).
  - CLAIM_CHECKS_LOG_PATH env var — override the log location.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import tempfile
import time
import unicodedata
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from pathlib import Path

# ---------- CONFIG (edit these) ----------
CLAIM_CHECKS_LOG = Path(
    os.environ.get(
        "CLAIM_CHECKS_LOG_PATH",
        str(Path.home() / ".claude" / "state" / "claim_checks" / "log.jsonl"),
    )
).expanduser()
CLAIM_CHECK_FRESH_MIN = 15      # minutes — log entries newer than this count as fresh
STALE_THRESHOLD_S = 30          # transcript-flush race guard
STALE_RETRY_S = 2.0             # tool/both mode: how long to wait for a stale final message
STALE_RETRY_STEP_S = 0.1        # ... re-reading the transcript this often
DEFAULT_MODE = "warn"           # warn | block | off  (start warn; promote to block once tuned)
OVERLAP_MIN_TOKENS = 1          # a fresh log entry must share >=N content tokens with the claim

# Unambiguous closure verbs — kept tight so everyday prose ("the data is current",
# "are we done here?") does NOT false-fire.
COMPLETION_VERBS = (
    "ready", "shipped", "complete", "completed", "done", "finished",
    "verified", "fixed", "resolved", "production[\\s-]ready",
    # State-of-the-thing closures: "the fix is in place", "everything is now
    # wired up". Bare "wired" is NOT included — "the button is wired to the
    # handler" is description, not closure. "live" is below, it needs a guard.
    "in[\\s-]place", "wired[\\s-]up",
)
# "live" is a closure only when it ENDS the clause: "the change is live",
# "the change is live now". Attributive and compound uses are ordinary English
# — "this is live data", "is live-streaming to viewers" — so it carries its own
# terminal guard instead of sitting in the list above.
LIVE_VERB = (
    r"live(?![-\u2010-\u2015\w])"
    r"(?=\s*(?:[.,;:!?)\]]|$|\b(?:now|again|already|and|on|in|for)\b))"
)
# Looser verbs — higher false-positive rate in normal English. Add deliberately if your
# domain needs them: "functional", "applied", "patched", "synced", "current",
# "in[\\s-]sync". NOT "working" — "I'm now working on the tests" would fire.
OPT_IN_VERBS = ()
COMPLETION_VERBS = COMPLETION_VERBS + OPT_IN_VERBS

# Subject-noun closures: "Task complete!", "Migration done." — a small noun list
# plus a closure verb, anchored to sentence start, so it stays narrow.
CLOSURE_NOUNS = (
    "task", "work", "job", "migration", "change", "fix", "deploy", "deployment",
    "refactor", "build", "patch", "update", "release", "rollout", "feature",
    "implementation", "cleanup", "ticket", "pr", "merge",
)


# ---------- PATTERNS ----------
_VERBS = "|".join(COMPLETION_VERBS + (LIVE_VERB,))
_CLOSURE_NOUNS = "|".join(CLOSURE_NOUNS)
# Optional first-person lead-in for the sentence-start forms. Agents write
# "I've implemented the migration." far more often than "Implemented the
# migration." — without this the leading subject defeated both anchors.
_SUBJECT = r"(?:(?:i|we)(?:'ve|\s+have|\s+just|\s+have\s+just)?\s+)?"

# Sentence-start anchor for the first three patterns: text start, sentence punctuation
# plus whitespace, or a line start, then any indentation on that line. It accepts the
# same claims as the older `(?:^|(?<=[.!?])\s+|\n)\s*`, which let every line start in a
# run of blank lines rescan the rest of the run (quadratic: 16,000 newlines took ~68 s).
# Here a line-start attempt reads only its own line's indentation, so the scan is linear.
# _sentence_start() maps each match back to the older start, so spans are unchanged.
_LINE_START = r"(?:\A\s*|(?<=[.!?])\s+|^[^\S\n]*|\n[^\S\n]*)"
_SENTENCE_START_PATTERNS = 4   # CLAIM_PATTERNS[:4] use _LINE_START

# Short closers an agent writes as a whole sentence: "All fixed.", "Merged.", "Done and
# tested.", "That's fixed.", "Should be fixed now.", "Works now.", "Tests pass.", "Good to
# go.", "Ready for review.". Each must START a sentence and END it (".", "!", ":", ";",
# a dash, or the line end), so the same words inside a longer sentence stay quiet: "Once
# it's fixed, we deploy", "If all tests pass, merge", "Tests pass when X is set", "All
# done callbacks run", "Merged branches get deleted". A dash ends the closer only when no
# word follows it, so "All fixed-income funds" stays quiet.
_SHORT_DONE = (r"done|complete|completed|ready|verified|fixed|resolved|shipped|"
               r"implemented|finished|merged|pushed|deployed|committed")
_SHORT_CLOSERS = (
    rf"all\s+(?:{_SHORT_DONE})",
    r"merged|pushed|deployed|committed",
    rf"(?:{_SHORT_DONE})\s+and\s+"
    r"(?:tested|pushed|deployed|merged|committed|verified|shipped|done|fixed|documented)",
    r"(?:it|that|this|everything)['\u2019]s\s+(?:(?:all|now|already)\s+)?"
    r"(?:done|fixed|resolved|working|complete|completed|ready|merged|pushed|deployed|live|"
    r"in\s+place)",
    r"(?:(?:it|this|that|everything)\s+)?should\s+be\s+(?:fixed|done|resolved|working|good)",
    r"(?:(?:it|this|everything)\s+)?works",   # not "That works." (agreement, usually)
    r"(?:all\s+)?(?:the\s+)?tests?\s+(?:pass|passed|passing|are\s+passing)",
    r"everything\s+(?:passes|passed)",
    r"(?:(?:it|that|this|everything|we)['\u2019](?:s|re)\s+)?good\s+to\s+go|"
    r"all\s+good|all\s+green|ready\s+for\s+(?:review|merge)|"
    r"that\s+should\s+do\s+it",
)

CLAIM_PATTERNS = (
    # Standalone / sentence-start closure markers:
    # "Done.", "All set.", "Shipped:", "Ready — ..."
    re.compile(
        rf"(?im){_LINE_START}"
        rf"(?:done|complete|completed|ready|verified|fixed|resolved|shipped|"
        rf"implemented|finished|production[\s-]ready|all\s+set)\b"
        rf"(?:\s*(?:[.!:;]|—|-)|\s*$)"
    ),
    # Subject-noun closure: "Task complete!", "Migration done." — bare noun +
    # closure verb with no copula. ("The fix is done." is the auxiliary
    # pattern below, not this one.)
    re.compile(
        rf"(?im){_LINE_START}"
        rf"(?:(?:the|this|that)\s+)?(?:{_CLOSURE_NOUNS})\s+"
        rf"(?:done|complete|completed|finished|shipped|deployed|merged|applied|verified)\b"
        rf"(?:\s*(?:[.!:;]|—|-)|\s*$)"
    ),
    # Leading action-claim forms — REQUIRE a determiner after the verb so that
    # ordinary participle-adjective prose ("Fixed income securities…",
    # "Shipped goods arrived…", "Verified users get a badge…") does NOT
    # false-fire. Only "Shipped the fix.", "Fixed the tests.",
    # "Implemented the migration." (verb + determiner + object) trigger — with or
    # without a first-person lead-in ("I've implemented the migration.",
    # "We have fixed the tests.", "I finished the migration."). The determiner
    # requirement is what keeps "We have verified users in the table" exempt.
    re.compile(
        rf"(?im){_LINE_START}{_SUBJECT}"
        rf"(?:shipped|fixed|verified|resolved|completed|implemented|finished)\s+"
        rf"(?:the|this|that|these|those|all|our|your|its|my|it)\b[^\n.!?]{{0,80}}"
    ),
    # Short whole-sentence closers (see _SHORT_CLOSERS): "All fixed.", "Merged.",
    # "That's fixed.", "Tests pass.". Optional "now" before the end: "Works now."
    re.compile(
        rf"(?im){_LINE_START}"
        rf"(?:{'|'.join(_SHORT_CLOSERS)})(?:\s+now)?"
        rf"(?:\s*(?:[.!:;]|—|-(?![\w-]))|\s*$)"
    ),
    # "X is/are [already/now/fully] $VERB"
    re.compile(
        rf"\b(?:is|are|has\s+been|have\s+been|now|finally|fully|officially|already)"
        rf"(?:\s+(?:already|just|now|fully))?"
        rf"\s+(?:{_VERBS})\b",
        re.IGNORECASE,
    ),
    # Bolded markers
    re.compile(r"\*\*(?:SHIPPED|DONE|COMPLETE|READY|VERIFIED|LIVE|FIXED|RESOLVED|CLOSED)\*\*"),
    # "verified end-to-end"
    re.compile(r"\bverified\s+end[\s-]to[\s-]end\b", re.IGNORECASE),
)

EXEMPT_CONTEXT = (
    re.compile(r'["“]\s*[^"”]{0,80}\bis\s+(?:done|ready|complete)\b[^"”]{0,80}\s*["”]'),
    re.compile(r"\bwould\s+(?:be|claim|say)\s+(?:is|are)\s+", re.IGNORECASE),
)


# ---------- EMIT HELPERS ----------
def emit_ok():
    sys.stdout.write('{"continue": true, "suppressOutput": true}\n')
    sys.exit(0)


def emit_warn(msg):
    sys.stdout.write(json.dumps({"continue": True, "systemMessage": msg}) + "\n")
    sys.exit(0)


def emit_block(reason):
    sys.stdout.write(json.dumps({"decision": "block", "reason": reason}) + "\n")
    sys.exit(0)


# ---------- TRANSCRIPT READING (with recency guard) ----------
class TranscriptUnavailable(Exception):
    """The transcript exists but could not be read. In tool/both mode this is not
    "no claim": main() turns it into a fail-closed verdict."""


class TranscriptStale(Exception):
    """Tool/both mode: the newest assistant entry stayed older than STALE_THRESHOLD_S
    for the whole retry window, so the final message is not in the transcript."""


def _unreadable(exc):
    if _evidence_mode() != "log":
        raise TranscriptUnavailable(exc.__class__.__name__)


def _parse_ts_as_utc(ts_str):
    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _jsonl_lines(text):
    r"""Split JSONL into records on "\n" only (a trailing "\r" is dropped). Not
    str.splitlines(): it also breaks on U+2028, U+2029 and U+0085, which JSON allows
    raw inside a string. Claude Code writes U+2028 unescaped, so
    splitlines() cut such a record into pieces that do not parse."""
    return [ln[:-1] if ln.endswith("\r") else ln for ln in text.split("\n")]


def read_last_assistant_message(transcript_path):
    """Return the most recent assistant message text. Empty string if the
    most recent entry is older than STALE_THRESHOLD_S (transcript-flush race)."""
    return _read_last_assistant(transcript_path)[0]


def _read_last_assistant(transcript_path):
    """(text, stale). stale is True when the newest assistant entry is older than
    STALE_THRESHOLD_S; text is then ""."""
    p = Path(transcript_path).expanduser()
    if not p.exists():
        return "", False
    try:
        text = p.read_text(errors="ignore")
    except OSError as e:
        _unreadable(e)
        return "", False
    lines = _jsonl_lines(text)
    # A last line with no terminating "\n" is a record the harness is still writing
    # (the transcript-flush race). It is not a finished record, so it is not evidence
    # either way: skip it in every mode. Only a newline-terminated record that does not
    # parse makes the transcript unavailable below.
    in_flight = len(lines) - 1 if not text.endswith("\n") else -1
    now_ts = datetime.now(timezone.utc).timestamp()
    for idx in range(len(lines) - 1, -1, -1):
        line = lines[idx].strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as e:
            if idx == in_flight:
                continue
            # A record newer than the last assistant message does not parse, so the
            # final message may be in it. Tool/both mode: fail closed (unavailable).
            # Log mode: skip it and read the previous record, as before.
            _unreadable(e)
            continue
        if entry.get("type") != "assistant":
            continue
        ts_str = entry.get("timestamp")
        if ts_str:
            try:
                if (now_ts - _parse_ts_as_utc(ts_str)) > STALE_THRESHOLD_S:
                    return "", True  # stale: a prior turn, or the final one not yet flushed
            except (ValueError, AttributeError):
                pass
        msg = entry.get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content, False
        if isinstance(content, list):
            return "\n".join(
                b.get("text", "") for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            ), False
        return "", False
    return "", False


def final_message(hook_data, transcript_path):
    """The text of the turn's final assistant message.

    1. Claude Code passes it on stdin as `last_assistant_message` (Stop and SubagentStop
       input). Its docs say the transcript is written asynchronously and may not yet hold
       the final message when the hook runs, so a string in that field is used as is,
       even an empty one (a final response with no text).
    2. Otherwise (older harness, or the field missing) the transcript is read. When its
       newest assistant entry is older than STALE_THRESHOLD_S, that entry may be the
       previous turn because the final one has not been flushed yet. Log mode passes, as
       before. Tool/both mode re-reads the transcript every STALE_RETRY_STEP_S for up to
       STALE_RETRY_S; if it is still stale it raises TranscriptStale (main fails closed)."""
    field = hook_data.get("last_assistant_message")
    if isinstance(field, str):
        return field
    text, stale = _read_last_assistant(transcript_path)
    if not stale or _evidence_mode() == "log":
        return text
    deadline = time.monotonic() + STALE_RETRY_S
    while time.monotonic() < deadline:
        time.sleep(STALE_RETRY_STEP_S)
        text, stale = _read_last_assistant(transcript_path)
        if not stale:
            return text
    raise TranscriptStale()


# ---------- CLAIM DETECTION + EXEMPTION ----------
# Code is found the way Markdown pairs backticks, not by "nearest tick before, nearest
# tick after" — that heuristic read the CLOSING tick of one span and the OPENING tick of
# the next as one span around prose, and hid the done-claim between them.
_FENCE_OPEN = re.compile(r"(`{3,})[^`]*")      # ```lang (no backtick in the info string)
_FENCE_CLOSE = re.compile(r"(`{3,})[ \t]*")
_LIST_ITEM = re.compile(r"(?:[-+*]|(\d{1,9})[.)])(?=[ \t]|$)[ \t]*")
_QUOTE = re.compile(r" {0,3}> ?")
# Text that is not paragraph text: an ATX heading, a table row, a fence marker line (a
# ~~~ fence is only a boundary here: its lines are read as prose, as before).
_NOT_PARA = re.compile(r"#{1,6}(?:[ \t]|$)|\||`{3,}[^`]*$|~{3,}")
_TICK_RUN = re.compile(r"`+")


def _width(s):
    """Columns of leading whitespace (a tab runs to the next multiple of 4)."""
    return len(s[:len(s) - len(s.lstrip(" \t"))].expandtabs(4))


def _is_para(rest):
    return bool(rest) and not _NOT_PARA.match(rest)


def _interrupts(rest, lazy):
    """Does this line (its text after indentation) start a block that ends the paragraph
    above it? A list item does only when it has text and, if numbered, starts at 1 —
    unless the line is lazy (outside the paragraph's list item or quote): then any does."""
    if _NOT_PARA.match(rest):
        return True
    m = _LIST_ITEM.match(rest)
    return bool(m and (lazy or (rest[m.end():].strip()
                                and (m.group(1) is None or int(m.group(1)) == 1))))


def _list_markers(rest, at, items):
    """Strip the list markers that start `rest` (at column `at`), pushing each new item's
    content column onto `items`. Returns (content, its column, is it indented code) —
    5+ columns after a marker start indented code inside the item."""
    i, m = 0, _LIST_ITEM.match(rest)
    while m:
        mark = m.group(0).rstrip(" \t")
        c = at + len(mark)
        for ch in m.group(0)[len(mark):]:       # the gap, in columns (tab: next stop)
            c = c + 1 if ch == " " else (c // 4 + 1) * 4
        gap, i = c - at - len(mark), m.end()
        at += len(mark) + (gap if 1 <= gap <= 4 and i < len(rest) else 1)
        items.append(at)
        if gap > 4 and i < len(rest):
            return rest[i:], at, True
        m = _LIST_ITEM.match(rest, i)
    return rest[i:], at, False


def _escaped(text, i):
    """1 when text[i] follows an odd number of backslashes (it is escaped), else 0."""
    j = i
    while j and text[j - 1] == "\\":
        j -= 1
    return (i - j) % 2


def _intersect(xs, ys):
    """The overlaps of two sorted lists of disjoint (start, end) spans."""
    out, i, j = [], 0, 0
    while i < len(xs) and j < len(ys):
        a, b = max(xs[i][0], ys[j][0]), min(xs[i][1], ys[j][1])
        if a < b:
            out.append((a, b))
        if xs[i][1] < ys[j][1]:
            i += 1
        else:
            j += 1
    return out


def _code_spans(text):
    """Sorted, non-overlapping (start, end) spans of Markdown code: fences, then inline.

    Blocks are read the way Markdown reads them, closely enough for this exemption: a
    fence opens on a line of 3+ backticks and an info string with no backtick, indented
    0-3 columns from its container (the page, or the list item it opens or sits in), and
    closes on a line of at least as many backticks and nothing else, indented the same
    way. A line 4+ columns in, outside a paragraph, is indented code, not a fence.
    Inline spans pair left to right: a run of N backticks closes at the next run of
    exactly N in its paragraph (so ``a `b` c`` is one span), and only text that also
    closes on the same line or the next one counts. Outside code, a backslash before a run
    makes its first tick literal, so the run opens one tick short (one escaped tick cannot
    open at all); inside a span a backslash is literal, so a tick after one still closes.
    Deliberately strict, on the side of firing: a run with no partner that near is a
    literal backtick, and a fence that never closes, or whose list item ends first, is
    plain text — an unpaired backtick never turns the rest of the message into code.
    (Indented code reads as prose: claims fire.)"""
    spans, prose = [], []     # prose = (start, end, line no) of lines outside any fence
    joins = set()             # lines that continue the paragraph of the line above
    items = []                # content columns of the open list items (ascending)
    fence, held = None, []    # open fence (start, run length, column) + the lines it holds
    para = None               # quote depth of the open paragraph (None: no paragraph)
    lines = text.split("\n")
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    k = 0
    while k < len(lines):
        body = lines[k][:-1] if lines[k].endswith("\r") else lines[k]
        start, ind = starts[k], _width(body)
        if fence is not None:
            rest = body.lstrip(" \t")
            if rest and ind < fence[2]:
                prose += held           # its list item ended first: plain text, and
                fence, held = None, []  # this line is read again as an ordinary line
                continue
            m = _FENCE_CLOSE.fullmatch(rest)
            if m and len(m.group(1)) >= fence[1] and ind - fence[2] <= 3:
                spans.append((fence[0], min(start + len(lines[k]) + 1, len(text))))
                fence, held = None, []
            else:
                held.append((start, start + len(body), k))
            k += 1
            continue
        depth, qend, m = 0, 0, _QUOTE.match(body)
        while m:
            depth, qend, m = depth + 1, m.end(), _QUOTE.match(body, m.end())
        rest = body[qend:].lstrip(" \t")
        if not rest:                                # a blank line ends the paragraph
            para = None
        elif depth:                                 # quoted (claims here never fire):
            if para is not None and depth <= para and not _interrupts(rest, depth < para):
                joins.add(k)                        #   track its paragraph, nothing more
            else:
                para = depth if _is_para(rest) else None
        else:
            inner = bisect_right(items, ind)        # items[:inner] hold this line
            col = items[inner - 1] if inner else 0
            lazy = bool(para) or inner < len(items)
            if para is not None and (ind - col >= 4 or not _interrupts(rest, lazy)):
                joins.add(k)                        # continues the paragraph (or lazily)
            elif ind - col >= 4:                    # indented code, not paragraph text
                del items[inner:]
                para = None
            else:                                   # a new block
                del items[inner:]
                rest, at, code = _list_markers(rest, ind, items)
                if _QUOTE.match(rest):          # a quote opens inside the item: keep
                    para = 1 if _is_para(rest.lstrip(" >\t")) else None  # only this
                    prose.append((start, start + len(body), k))
                    k += 1
                    continue
                m = None if code else _FENCE_OPEN.fullmatch(rest)
                if m:
                    fc = at if at != ind else col
                    fence, held = (start, len(m.group(1)), fc), [(start, start + len(body), k)]
                    para = None
                    k += 1
                    continue
                para = 0 if _is_para(rest) and not code else None
        prose.append((start, start + len(body), k))
        k += 1
    prose += held               # an unclosed fence is plain text
    runs, pid = [], {}          # runs (start, end, line no, escaped); line no -> paragraph
    for a, b, n in prose:
        pid[n] = pid.get(n - 1, n) if n in joins else n
        runs += [(m.start(), m.end(), n, _escaped(text, m.start()))
                 for m in _TICK_RUN.finditer(text, a, b)]
    nxt, last = [None] * len(runs), {}
    for i in range(len(runs) - 1, -1, -1):   # the next run that closes it (linear): an
        s, e, _n, esc = runs[i]              # escaped run opens one tick short, but
        nxt[i], last[e - s] = last.get(e - s - esc), i   # closes with all its ticks

    def pair(near):
        out, i = [], 0
        while i < len(runs):
            j = nxt[i]
            if j is not None and near(runs[i][2], runs[j][2]):
                out.append((runs[i][0] + runs[i][3], runs[j][1]))
                i = j + 1
            else:
                i += 1          # no partner close enough: a literal backtick
        return out
    # Inline code is text that BOTH readings call code: Markdown's (a tick pairs anywhere
    # in its paragraph) and the strict one (its partner is on the same line or the next).
    # Either alone can shift later pairs and turn prose into code; together they cannot.
    spans += _intersect(pair(lambda a, b: pid[a] == pid[b]), pair(lambda a, b: b - a <= 1))
    return sorted(spans)


def _in_code(code, text, m_start, m_end):
    """True when the match, minus its surrounding whitespace, lies inside ONE code span.
    A match that only partly overlaps code is still (at least partly) prose, so it fires.
    `code` = (starts, ends) of the sorted, disjoint spans: a binary search finds the one
    span that could hold the match, so thousands of spans and claims stay fast."""
    starts, ends = code
    seg = text[m_start:m_end]
    s = m_start + (len(seg) - len(seg.lstrip()))
    e = m_end - (len(seg) - len(seg.rstrip()))
    i = bisect_right(starts, s) - 1
    return i >= 0 and e <= ends[i]


def _blockquote_checker(text):
    """is_quoted(m_start): does a ">" appear in the run of ">" / blanks that opens the
    match's line, before the match? Each line's run is scanned once and the line start
    is found by binary search, so many claims on one long line stay linear."""
    newlines = [m.start() for m in re.finditer("\n", text)]
    first_gt = {}             # line start -> index of the first ">" in its run, or -1

    def is_quoted(m_start):
        n = bisect_left(newlines, m_start)
        line_start = newlines[n - 1] + 1 if n else 0
        if line_start not in first_gt:
            i, gt = line_start, -1
            while i < len(text) and text[i] in "> \t":
                if gt < 0 and text[i] == ">":
                    gt = i
                i += 1
            first_gt[line_start] = gt
        return 0 <= first_gt[line_start] < m_start
    return is_quoted


def _ends_in_question(text, m_end):
    # Scan from the match end to the next sentence terminator. If that
    # terminator is "?", the claim sits inside a QUESTION ("Shipped the fix?",
    # "The tests are fixed now?") — not an assertion — so it must not fire.
    for i in range(m_end, min(len(text), m_end + 160)):
        c = text[i]
        if c in ".!?\n":
            return c == "?"
    return False


# A phrase that already ends with an assertion terminator ("Done.", "All set:") is a
# COMPLETED assertion — a question in the NEXT sentence ("Done. Anything else?") must
# not exempt it. The question guard is for the claim's own sentence only.
_ASSERTED_END = tuple(".!:;—-")


def _iter_claim_matches(text):
    """Yield (phrase, start, end) for every NON-exempt claim match, with all exemptions
    evaluated ONCE, at message level (the quoted-context exemption sees a ±80-char
    window around each match, so an exemption crossing that window edge can be missed —
    false-block side, narrow). Binding must reuse these spans rather than re-running the
    matcher on isolated fragments — a fence or quotation that spans a fragment boundary
    loses its markers in isolation, which re-litigates the exemption with less context
    and mints phantom claims out of pasted evidence."""
    spans = _code_spans(text)
    code = ([a for a, _b in spans], [b for _a, b in spans])
    is_quoted = _blockquote_checker(text)
    for i, pat in enumerate(CLAIM_PATTERNS):
        floor = 0
        for m in pat.finditer(text):
            start = (_sentence_start(text, m, floor) if i < _SENTENCE_START_PATTERNS
                     else m.start())
            floor = m.end()
            phrase = m.group(0).strip()
            if not phrase.endswith(_ASSERTED_END) and _ends_in_question(text, m.end()):
                continue
            if _in_code(code, text, start, m.end()):
                continue
            if is_quoted(start):
                continue
            ctx_start = max(0, start - 80)
            ctx = text[ctx_start:min(len(text), m.end() + 80)]
            c0, c1 = start - ctx_start, m.end() - ctx_start
            # An exemption counts only if its match OVERLAPS the claim — a quotation
            # merely NEAR the claim ("As they say, \"done is done\".") must not silence it.
            if any(exm.start() < c1 and exm.end() > c0
                   for ex in EXEMPT_CONTEXT for exm in ex.finditer(ctx)):
                continue
            yield phrase, start, m.end()


def _sentence_start(text, m, floor):
    """The start the older anchor `(?:^|(?<=[.!?])\\s+|\\n)\\s*` gave this match.

    Both anchors accept the same claims and differ only in where a match starts inside
    the whitespace before the claim word. The older one started at the earliest point of
    that whitespace it accepted (text start, just after . ! ?, a line start, or a "\\n"),
    and the quote and context checks read from that start. To keep their results
    unchanged, step back over the whitespace (not past `floor`, the end of the previous
    match) and return the first such point. One pass over the whitespace per match."""
    s = m.start()
    g = m.group(0)
    word = s + len(g) - len(g.lstrip())     # first character of the claim itself
    a = s
    while a > floor and text[a - 1].isspace():
        a -= 1
    for p in range(a, s):
        if (p == 0 or text[p] == "\n" or text[p - 1] == "\n"
                or (text[p - 1] in ".!?" and p < word)):
            return p
    return s


def _visible_text(text):
    """The message as a reader sees it, which is the text every claim check runs on.

    Removed: Unicode format characters (category Cf: zero-width space and joiner,
    word joiner, byte-order mark, soft hyphen and the like) and every C0/C1 control
    character except "\n" and "\t". None of them shows as a character, so "Do<ZWSP>ne."
    reads as "Done." and is checked as "Done.". A control is removed, not turned into a
    space, so "D<VT>one." stays one word. A "\r" goes too ("\r\n" reads as "\n").
    Text with none of these characters is returned unchanged. The function is idempotent,
    so callers may apply it more than once; spans and echoed phrases all index the
    returned text."""
    if text.isascii():
        if text.isprintable() or not any(
                (c < " " and c not in "\n\t") or c == "\x7f" for c in text):
            return text
    return "".join(
        c for c in text
        if not (unicodedata.category(c) == "Cf"
                or (unicodedata.category(c) == "Cc" and c not in "\n\t")))


def _is_hidden_char(c):
    """A character that may render as nothing or as a break: Unicode format (Cf), line /
    paragraph separator (Zl, Zp), or a control other than "\n" and "\t"."""
    cat = unicodedata.category(c)
    return cat in ("Cf", "Zl", "Zp") or (cat == "Cc" and c not in "\n\t")


def _claim_reading(text):
    """The visible text the claim checks run on.

    A hidden character can stand for nothing ("Do<ZWSP>ne." is one word) or for a gap
    ("is<FF>done", "is<LS>done": a break that some renderers show). So hidden characters
    give the same message up to three readings:
      1. _visible_text: format and control characters removed, U+2028/U+2029 kept as
         breaks (the default; text without hidden characters only ever uses this one);
      2. every hidden character removed;
      3. every hidden character read as a gap (U+2028/U+2029 as "\n", others as " ").
    The first reading that finds a claim is the one checked. A claim in any reading is
    therefore never hidden. Readings 2 and 3 contain no hidden characters, so applying
    this function again returns the same text."""
    primary = _visible_text(text)
    if not any(_is_hidden_char(c) for c in text) or any(_iter_claim_matches(primary)):
        return primary
    joined = "".join(c for c in text if not _is_hidden_char(c))
    gapped = "".join(
        ("\n" if c in "\u2028\u2029" else " ") if _is_hidden_char(c) else c for c in text)
    for reading in (joined, gapped):
        if any(_iter_claim_matches(reading)):
            return reading
    return primary


def find_claims(text):
    text = _claim_reading(text)
    matches = []
    seen = set()
    for phrase, _s, _e in _iter_claim_matches(text):
        key = phrase.lower()
        if key in seen:
            continue
        seen.add(key)
        matches.append(phrase)
    return matches[:5]


# ---------- CLAIM FINGERPRINTING (MUST stay byte-identical to log_claim.py) ----------
# Closure verbs are stopworded: they appear in every done-claim, so binding on them
# would be vacuous ("done" matches "done"). Only SUBJECT tokens (migration, endpoint,
# paginator) carry the fingerprint. Cross-file consistency is pinned by a test.
_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "has", "have", "had", "this", "that", "these", "those", "and", "or", "but",
    "to", "of", "in", "on", "at", "it", "its", "for", "with", "now", "all",
    "not", "from", "into", "out", "up", "down", "so", "as", "by", "just", "then",
    "also", "ive", "weve", "our", "your", "my", "me", "we", "i",
    # closure verbs — must NOT bind
    "done", "complete", "completed", "completing", "ready", "verified", "verify",
    "fixed", "fix", "resolved", "resolve", "shipped", "ship", "live", "set",
    "wired", "implemented", "implement", "applied", "apply", "patched", "synced",
    "finished", "finish", "production", "working",
    "merged", "pushed", "deployed", "committed", "tested", "works", "pass", "passes",
    "passed", "passing",
    # generic dev nouns — too common to bind a specific claim on their own
    "test", "tests", "code", "file", "files", "thing", "things", "stuff",
    "work", "item", "items", "run", "ran",
})


def _content_tokens(text):
    toks = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {t for t in toks if len(t) >= 2 and t not in _STOPWORDS}


# Split on sentence punctuation FOLLOWED BY whitespace (or a newline). Requiring the
# whitespace keeps dotted identifiers intact: "migration.py" is NOT a sentence boundary.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n")


def _fragment_spans(text):
    """(start, end) spans of the sentence fragments _SENTENCE_SPLIT produces."""
    spans, start = [], 0
    for m in _SENTENCE_SPLIT.finditer(text):
        if m.start() > start:
            spans.append((start, m.start()))
        start = m.end()
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _claim_token_sets(message):
    """One token set PER claim OCCURRENCE, attributed to the sentence fragment(s) its
    match span touches (the matched phrase is usually just the closure verb; the
    subject — "migration" — lives in the sentence). Per-occurrence attribution means
    two same-phrased claims in DIFFERENT sentences ("The docs are complete. The
    migration is complete.") are bound separately — verifying one cannot launder the
    other. Splitting on punctuation + whitespace keeps dotted identifiers
    ("migration.py") whole.

    Exemptions were already evaluated ONCE on the full message in _iter_claim_matches —
    the spans arriving here are real claims. (Re-running the matcher per fragment would
    re-litigate exemptions with less context: a fence or quotation spanning a boundary
    loses its markers and pasted evidence becomes a phantom claim.) A match that spans a
    fragment boundary (a hard-wrapped "is\\ncomplete") binds the union of the fragments
    it touches, so each hard-wrapped claim keeps its own subject.

    A claim whose fragment has no content tokens (a bare "Done.") falls back to the
    whole message, so "I refactored the parser. Done." still binds on "parser". A truly
    subjectless message yields an empty set — see has_fresh_log for that (unbindable) case."""
    message = _visible_text(message)
    msg_tokens = _content_tokens(message)
    frags = _fragment_spans(message)
    frag_ends = [fe for _fs, fe in frags]
    frag_tokens = {}    # fragment index -> its tokens; each fragment is tokenised once
    sets = []
    for _phrase, s, e in _iter_claim_matches(message):
        # Fragments are sorted and disjoint: the ones the match touches run from the
        # first that ends after it starts (binary search, not a scan per claim).
        k, parts = bisect_right(frag_ends, s), []
        while k < len(frags) and frags[k][0] < e:
            if k not in frag_tokens:
                frag_tokens[k] = frozenset(_content_tokens(message[frags[k][0]:frags[k][1]]))
            parts.append(frag_tokens[k])
            k += 1
        # Tokens never cross a fragment boundary (the old code joined parts with a
        # space), so the union of per-fragment sets equals tokenising the joined text.
        # Many claims in one long fragment share its set instead of re-tokenising it.
        toks = parts[0] if len(parts) == 1 else frozenset().union(*parts)
        sets.append(toks or msg_tokens)
    if not sets:  # gate saw a claim but spans vanished (shouldn't happen) — fail closed-ish
        sets.append(msg_tokens)
    return sets


# ---------- FRESH LOG CHECK ----------
def has_fresh_log(claim_token_sets, session_id, window_min=CLAIM_CHECK_FRESH_MIN):
    """Match each claim separately against fresh, same-session new-format entries.

    Claims with content tokens require >= OVERLAP_MIN_TOKENS shared tokens.
    This blocks the recorded unrelated-work and cross-session reproductions;
    shared vocabulary and fabricated entries can still satisfy correspondence.

    Legacy entries are honored only when the log has no binding-schema entry.
    Each legacy entry expires with the freshness window; new legacy entries can
    continue to qualify until the log contains a binding-schema entry.

    Contentless claims (such as "Done.") require only a fresh same-session entry.
    Neither fallback establishes that verification occurred.
    """
    if not CLAIM_CHECKS_LOG.exists():
        return False
    try:
        lines = _jsonl_lines(CLAIM_CHECKS_LOG.read_text())
    except OSError:
        return False
    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff = now_ts - (window_min * 60)
    # Migration status is determined over the WHOLE file, independent of freshness or the
    # tail window: once the log has ANY binding-schema entry, legacy fail-open is off for
    # good (a stale new-schema entry + a fresh hand-written legacy line must NOT revert it).
    # Parse each line and test the actual KEY — a raw substring check would count the
    # literal text "claim_fingerprint" inside a claim/verification VALUE as migration,
    # wrongly denying a genuinely un-migrated log its fail-open.
    def _has_binding_key(ln):
        try:
            d = json.loads(ln)
            return isinstance(d, dict) and "claim_fingerprint" in d
        except (json.JSONDecodeError, ValueError):
            return False
    have_new_schema = any(_has_binding_key(ln) for ln in lines)
    fresh_entry_tokens = []   # same-session, new-schema, fresh entries
    legacy_fresh = False
    for line in reversed(lines[-200:]):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
            ts_str = entry.get("timestamp") or entry.get("ts")
            if not ts_str:
                continue
            if _parse_ts_as_utc(ts_str) < cutoff:
                continue  # stale
            if "session_id" not in entry or "claim_fingerprint" not in entry:
                legacy_fresh = True
                continue
            esid = entry.get("session_id") or ""
            if session_id and esid != session_id:
                continue  # another session's (or a session-less) entry cannot alibi this claim
            fresh_entry_tokens.append(set(str(entry.get("claim_fingerprint") or "").split()))
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            continue
    # Genuinely un-migrated log (only legacy entries present) → preserve prior fail-open.
    if legacy_fresh and not have_new_schema:
        return True
    # Every claim must be individually covered by a fresh, same-session entry.
    for cset in claim_token_sets:
        if not cset:
            if not fresh_entry_tokens:
                return False  # subjectless claim, no same-session evidence at all
            continue          # subjectless claim → same-session freshness floor
        if not any(len(cset & ets) >= OVERLAP_MIN_TOKENS for ets in fresh_entry_tokens):
            return False
    return True


# ---------- RECORDED-RUN CHECK (opt-in: CLAIM_CHECK_EVIDENCE=tool|both) ----------
# The log above is written by the agent whose claim is being gated. The transcript is
# written by the harness: every Bash call is an assistant "tool_use" block (id, name,
# input.command) and its outcome is a later user "tool_result" block (tool_use_id,
# is_error) on an entry stamped with sessionId + timestamp. Field shapes were read off
# real Claude Code transcripts, not assumed. In tool mode a done-claim needs a recorded,
# PASSING, allowlisted verification run from THIS session inside the freshness window.
#
# The transcript is still a file the agent's own Bash could append to. In @w-30x's words
# (issue #2) this raises the cost of a fake from "one log line" to "forging harness
# records": deliberate, done through a tool call the transcript records — though the
# forging code can hide inside a script that recorded call runs. It is not impossible.
EVIDENCE_MODES = ("log", "tool", "both")
SHELL_TOOLS = ("Bash",)  # only the Bash tool's record shape has been verified
EDIT_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")  # an edit after a run stales it
# A doc edit after a run does not stale it (README, CHANGELOG, notes). Kept narrow: .txt is
# not a doc (requirements.txt, CMakeLists.txt). Tests that read Markdown are not protected.
_DOC_SUFFIXES = (".md", ".markdown", ".rst")
_DOC_NAMES = frozenset(("LICENSE", "NOTICE", "AUTHORS", "COPYING"))
# Bash and file changes. The same lesson as the verification grammar: do not try to spot
# every way shell can write a file (quoting, `git -C`, `bash -c`, `t'e'e` all evade a
# denylist). A Bash command counts as a file change UNLESS every segment is on this short
# read-only list (or is a verification command) and every redirect goes to /dev/null, an
# fd, or a real path inside a temp folder. Anything unparseable counts as a change.
_READ_ONLY = frozenset((
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "pwd", "which",
    "type", "stat", "file", "du", "df", "date", "echo", "printf", "true", "false", "test",
    "[", "diff", "cmp", "basename", "dirname", "realpath", "readlink", "uname", "whoami",
    "id", "jq", "cut", "tr", "nl", "column", "cd", "set", "sleep",
))
# options that make an otherwise read-only command (or a verifier) write or run a program
_WRITE_OPTS = ("--output", "--out", "--file", "--pre", "--fix", "--unsafe-fixes", "--write",
               "--outFile", "--outDir", "--update-snapshots", "--updateSnapshot", "--exec")
_REDIRECT_TOKENS = frozenset((">", ">>", ">|", "&>", "&>>", ">&", "<>"))
_INPUT_TOKENS = frozenset(("<", "<&"))
_FIND_WRITES = frozenset(("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint",
                          "-fprint0", "-fprintf", "-fls"))
# git subcommands that leave the working tree's files as they are
_GIT_READ_ONLY = frozenset(("status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree",
                            "blame", "grep", "describe", "shortlog", "fetch", "add", "commit",
                            "push", "remote", "tag", "branch", "reflog", "cat-file"))
_SED_PRINT = re.compile(r"^(?:\d+|\$)(?:,(?:\d+|\$))?p$")
_SEPARATORS = frozenset((";", "&&", "||", "|", "|&", "&"))
_UNSAFE_RAW = ("$(", "`", "<(", ">(", "<<")

# Command-line prefixes that count as verification, compared word-by-word. The first
# word is compared by basename (".venv/bin/pytest" == "pytest") and every "pythonX.Y"
# is folded to "python".
# Override with CLAIM_CHECK_VERIFY_COMMANDS="pytest,make test,npm test" (comma-separated).
VERIFY_COMMANDS = (
    "pytest", "python -m pytest", "python -m unittest", "tox", "nox",
    "npm test", "npm run test", "pnpm test", "yarn test",
    "cargo test", "go test", "make test", "make check", "ctest",
    "ruff check", "mypy", "flake8", "tsc", "eslint",
)

# A tool_result with is_error == False is NOT always a finished, passing run. Real
# transcripts show three ways a run reports success without having succeeded:
#   - backgroundTaskId (with or without run_in_background on the input): the call
#     returned at once ("Command running in background"), incl. auto-backgrounding
#   - timedOutAfterMs: a run that hit the tool timeout is "moved to the background"
#     with is_error false — a hung test suite looks green
#   - returnCodeInterpretation: a nonzero exit reinterpreted as non-error ("No matches found")
# Any of these markers means the exit status is not the command's own -> not credited.
_UNTRUSTED_RESULT_KEYS = ("backgroundTaskId", "timedOutAfterMs", "returnCodeInterpretation")

# ---- the creditable command-line grammar ----
# Instead of parsing arbitrary shell and hunting for dangerous separators (shlex and the
# shell disagree in too many places for that to converge), a command line is credited
# ONLY if it matches this small grammar exactly:
#
#   [set -o pipefail ; | &&]  [cd WORD &&]  [NAME=WORD ...]  VERIFY [ARG ...] [REDIR ...]
#       [| FILTER [ARG ...] ...]          # pipes only when the line starts with set -o pipefail
#       [&& WORD [WORD ...] [REDIR ...] ...]
#
#   WORD   = unquoted [A-Za-z0-9_-./:=,@%+~] and/or '...' (anything but ' and newlines)
#            (glob characters * ? [ count only inside quotes: unquoted, the shell may
#            expand them into a file named like a banned flag)
#            and/or "..." (no $ ` \ ! inside)
#   REDIR  = 2>&1 | > WORD | >> WORD | >| WORD | 2> WORD | 2>> WORD
#   FILTER = tail | head | grep | cat
#
# Every other character or operator — '#', '$', '(', ')', '{', '}', '<', '\', backtick,
# '!', '||', a lone '&', '|&', ';' anywhere but right after the leading set, a newline
# or carriage return, any non-ASCII byte outside quotes — makes the line uncreditable.
# Refusal only withholds credit from an honest run; it never grants credit.
_UNQUOTED_OK = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-./:=,@%+~*?[]")
_DQ_FORBIDDEN = frozenset('$`\\!')
_FILTERS = ("tail", "head", "grep", "cat")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PYTHON = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_SET_OPT = re.compile(r"^-[eux]*o$")
# Leading VAR=value assignments that change the shell, the loader, or the verifier's own
# options (PYTEST_ADDOPTS=--co, MAKEFLAGS=-i, GOFLAGS=-run=X, npm_config_if_present=true).
_DENY_ASSIGN = frozenset((
    "PATH", "BASH_ENV", "ENV", "IFS", "ZDOTDIR", "SHELLOPTS", "BASHOPTS", "PS4",
    "PROMPT_COMMAND", "CDPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONSTARTUP",
    "NODE_OPTIONS", "MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKEFILES", "GOFLAGS", "SHELL",
))
_DENY_ASSIGN_PREFIX = ("LD_", "DYLD_", "NPM_CONFIG_", "TOX_", "NOX_", "RUFF_", "CARGO_",
                       "RUSTC_")

# Flags that make a verifier exit 0 without running, or mask its status. Checked on
# every word after the verify command (incl. words forwarded after "--").
_GENERIC_LONG = frozenset((
    "--version", "--help", "--dry-run", "--exit-zero", "--if-present", "--ignore-scripts",
    "--ignore-errors", "--no-run", "--list", "--collect-only", "--co",
    "--suppress-tests-failed-exit-code", "--suppress-no-test-exit-code",
    "--passWithNoTests", "--listTests", "--showConfig", "--watch",
))
_PYTEST_LONG = frozenset((
    "--version", "--help", "--collect-only", "--co", "--fixtures", "--fixtures-per-test",
    "--markers", "--setup-only", "--setup-plan", "--suppress-tests-failed-exit-code",
    "--suppress-no-test-exit-code", "--last-failed-no-failures", "--lfnf",
    "--override-ini", "--config-file",
    # pytest's own alias spellings of the above
    "--collectonly", "--setuponly", "--setupplan", "--funcargs", "--cache-show",
))
# tool -> (banned long flags, banned single-dash letters, argparse abbreviations?)
_TOOL_RULES = {
    "pytest": (_PYTEST_LONG, "hVoc", True),
    "unittest": (frozenset(("--help",)), "h", True),
    "tox": (_PYTEST_LONG | {"--notest", "--showconfig", "--listenvs", "--listenvs-all",
                            "--skip-missing-interpreters", "--help-ini", "--devenv",
                            "--skip-env"},
            "hlacn", True),
    "nox": (_PYTEST_LONG | {"--list", "--list-sessions", "--json"}, "hl", True),
    "npm": (_GENERIC_LONG | _PYTEST_LONG | {"--script-shell", "--usage"}, "h", False),
    "cargo": (frozenset(("--no-run", "--help", "--version", "--list")), "hV", False),
    "make": (frozenset(("--ignore-errors", "--dry-run", "--just-print", "--recon",
                        "--question", "--touch", "--print-data-base", "--help",
                        "--version", "--file", "--makefile",
                        # treat the target as up to date (recipe never runs, exit 0),
                        # or inject a recipe from the command line
                        "--old-file", "--assume-old", "--new-file", "--assume-new",
                        "--what-if", "--eval",
                        # let an allowed VAR=value in the environment replace a recipe variable
                        "--environment-overrides")), "inqtpvhfoWEe", True),
    "ctest": (frozenset(("--show-only", "--version", "--help", "--no-tests", "--print-labels",
                         "--help-full")), "Nh", False),
    "ruff": (frozenset(("--exit-zero", "--help", "--version", "--show-files",
                        "--show-settings", "--watch")), "ehV", False),
    "mypy": (frozenset(("--version", "--help")), "Vh", True),
    "flake8": (frozenset(("--exit-zero", "--version", "--help", "--bug-report")), "h", True),
    "tsc": (frozenset(("--version", "--help", "--init", "--showconfig", "--listfilesonly",
                       "--watch", "--all", "--nocheck", "--clean", "--dry")), "vhw", False),
    "eslint": (frozenset(("--version", "--help", "--print-config", "--init", "--env-info",
                          "--no-error-on-unmatched-pattern", "--stdin",
                          "--no-config-lookup")), "vh", False),
}
# go's flag package spells long flags with one dash; these compile, list or wrap
# without running the tests.
_GO_BANNED = frozenset(("-c", "-n", "-list", "-test.list", "-exec", "-toolexec", "-help",
                        "-h"))
_TOX_SUBCOMMANDS = frozenset(("list", "l", "config", "c", "depends", "de", "quickstart", "q",
                              "devenv", "d", "exec", "e", "schema", "legacy", "le"))


def _evidence_mode():
    raw = os.environ.get("CLAIM_CHECK_EVIDENCE", "").strip().lower()
    if not raw:
        return "log"  # unset or blank: unchanged pre-v0.2 behavior
    # A set, non-blank but unrecognized value ("tools", "on") falls to the STRICTEST
    # mode rather than silently to the weakest — the resulting warnings surface the typo.
    return raw if raw in EVIDENCE_MODES else "both"


def _norm_cmd_token(tok):
    base = tok.rsplit("/", 1)[-1]
    return "python" if _PYTHON.match(base) else base


def _verify_prefixes():
    raw = os.environ.get("CLAIM_CHECK_VERIFY_COMMANDS")
    entries = raw.split(",") if raw is not None else VERIFY_COMMANDS
    out = []
    for e in entries:
        toks = e.split()
        if toks:
            out.append([_norm_cmd_token(toks[0])] + toks[1:])
    return out


def _lex(command):
    """Tokenize a command line into [("w", word) | ("op", op)], or None if it uses
    anything outside the grammar. Quotes are resolved the way the shell resolves them
    (adjacent quoted and unquoted parts form ONE word), so `echo a"; pytest -q b"` is
    the two words `echo` and `a; pytest -q b`."""
    if not isinstance(command, str):
        return None
    s = command.rstrip("\n").strip(" \t")
    if not s or "\n" in s or "\r" in s:
        return None
    out, cur, have, i, n = [], [], False, 0, len(s)

    def flush():
        nonlocal cur, have
        if have:
            out.append(("w", "".join(cur)))
        cur, have = [], False

    while i < n:
        c = s[i]
        if c in " \t":
            flush()
            i += 1
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                return None
            cur.append(s[i + 1:j])
            have, i = True, j + 1
        elif c == '"':
            j = s.find('"', i + 1)
            if j < 0 or any(ch in _DQ_FORBIDDEN for ch in s[i + 1:j]):
                return None
            cur.append(s[i + 1:j])
            have, i = True, j + 1
        elif c == "&":
            if s[i:i + 2] != "&&":
                return None  # lone & backgrounds; &> / &| / &! are not in the grammar
            flush()
            out.append(("op", "&&"))
            i += 2
        elif c == "|":
            if s[i + 1:i + 2] in ("|", "&"):
                return None  # || masks failure; |& is not in the grammar
            flush()
            out.append(("op", "|"))
            i += 1
        elif c == ";":
            if s[i + 1:i + 2] in (";", "&", "|"):
                return None
            flush()
            out.append(("op", ";"))
            i += 1
        elif c == ">":
            fd = ""
            if have:
                if "".join(cur) != "2" or s[i - 1] != "2":
                    return None  # only a bare unquoted "2" may prefix a redirect
                fd, cur, have = "2", [], False
            if s.startswith(">&1", i) and (i + 3 == n or s[i + 3] in " \t|"):
                if fd != "2":
                    return None
                out.append(("op", "2>&1"))
                i += 3
            elif s[i:i + 2] == ">>":
                out.append(("op", fd + ">>"))
                i += 2
            elif s[i:i + 2] == ">|":
                if fd:
                    return None
                out.append(("op", ">|"))
                i += 2
            elif s[i:i + 2] == ">&":
                return None
            else:
                out.append(("op", fd + ">"))
                i += 1
        elif c in _UNQUOTED_OK:
            if c in "*?[":
                # an unquoted glob is expanded by the shell before the verifier sees it;
                # a file named --collect-only turns `pytest --co*` or `pytest *` into a
                # no-run flag. Quote globs ('tests/test_*.py') to keep them creditable.
                return None
            cur.append(c)
            have = True
            i += 1
        else:
            return None  # # $ ( ) { } < \ ` ! non-ASCII control ...
    flush()
    return out


# The runner a prefix really starts, so its flag rules apply behind a wrapper too:
# "uv run pytest", "poetry run pytest", "npx jest", "pnpm exec vitest".
_RUNNER_KEYS = {
    "pytest": "pytest", "py.test": "pytest", "unittest": "unittest", "tox": "tox",
    "nox": "nox", "npm": "npm", "pnpm": "npm", "yarn": "npm", "jest": "jest",
    "vitest": "vitest", "mocha": "mocha", "ava": "ava", "playwright": "playwright",
    "cargo": "cargo",
    "go": "go", "make": "make", "ctest": "ctest", "ruff": "ruff", "mypy": "mypy",
    "flake8": "flake8", "tsc": "tsc", "eslint": "eslint",
}


def _tool_key(prefix):
    # the LAST runner named: "pnpm exec pytest" is pytest, "yarn eslint" is eslint
    hit = next((_RUNNER_KEYS[t] for t in reversed(prefix) if t in _RUNNER_KEYS), None)
    if hit is None and prefix[0] == "python" and len(prefix) >= 3:
        return prefix[2]
    return hit or prefix[0]


def _flag_banned(word, long_banned, letters, abbrev, fold=False):
    if word.startswith("--") and len(word) > 2:
        name = word.split("=", 1)[0]
        if (name.lower() if fold else name) in long_banned:
            return True
        # argparse tools accept unambiguous prefixes: --coll == --collect-only
        return abbrev and len(name) >= 3 and any(b.startswith(name) for b in long_banned)
    m = re.match(r"-([A-Za-z]+)", word)
    if m and not word.startswith("--"):
        # the whole leading letter run, so an attached value (-oaddopts=--co) is checked
        return any(ch in letters for ch in m.group(1))
    return False


def _args_ok(prefix, args):
    key = _tool_key(prefix)
    if key == "go":
        return not any(a.split("=", 1)[0] in _GO_BANNED
                       or a.split("=", 1)[0][1:] in _GO_BANNED for a in args)
    long_banned, letters, abbrev = _TOOL_RULES.get(key, (_GENERIC_LONG, "h", False))
    for a in args:
        if _flag_banned(a, long_banned, letters, abbrev, fold=(key == "tsc")):  # tsc: case-insensitive
            return False
        if key == "tox" and a in _TOX_SUBCOMMANDS:
            return False
        if key == "make" and not a.startswith("-") and "=" in a:
            # make reads EVERY non-flag word with "=" as a variable assignment, in any
            # spelling (=, :=, ::=, +=, ?=, !=, .SHELLFLAGS=-nc): SHELL:=true skips recipes
            return False
    return True


def _simple(toks, k):
    """Consume words and redirections from toks[k:] up to the next | ; or &&.
    Returns (words, next_index) or None on a malformed redirection."""
    words = []
    while k < len(toks):
        kind, val = toks[k]
        if kind == "w":
            words.append(val)
            k += 1
        elif val == "2>&1":
            k += 1
        elif val in (">", ">>", ">|", "2>", "2>>"):
            if k + 1 >= len(toks) or toks[k + 1][0] != "w" or not words:
                return None
            k += 2
        else:
            break
    return words, k


def _is_verification_command(command, prefixes):
    """True only when `command` matches the creditable grammar (see above) — i.e. the
    exit status the harness records for the whole call IS the verification's status."""
    toks = _lex(command)
    if not toks:
        return False
    k, pipefail = 0, False
    w = [v for kind, v in toks[:3] if kind == "w"]
    if (len(toks) > 3 and len(w) == 3 and toks[0][0] == toks[1][0] == toks[2][0] == "w"
            and w[0] == "set" and _SET_OPT.match(w[1]) and w[2] == "pipefail"
            and toks[3] in (("op", ";"), ("op", "&&"))):
        pipefail, k = True, 4
    if (len(toks) > k + 2 and toks[k] == ("w", "cd") and toks[k + 1][0] == "w"
            and not toks[k + 1][1].startswith("-") and toks[k + 2] == ("op", "&&")):
        k += 3
    seg = _simple(toks, k)
    if seg is None:
        return False
    words, k = seg
    while words and _ASSIGNMENT.match(words[0]):
        if _denied_assignment(words[0]):
            return False
        words = words[1:]
    if not words:
        return False
    words = [_norm_cmd_token(words[0])] + words[1:]
    prefix = next((p for p in prefixes if words[:len(p)] == p), None)
    if prefix is None or not _args_ok(prefix, words[len(prefix):]):
        return False
    # Optional filters, only under pipefail (a pipe otherwise reports the LAST stage).
    while k < len(toks) and toks[k] == ("op", "|"):
        if not pipefail:
            return False
        seg = _simple(toks, k + 1)
        if seg is None or not seg[0] or seg[0][0] not in _FILTERS:
            return False
        words, k = seg
    # Optional && tails: they run only after everything before them succeeded, so a
    # zero status for the whole line still implies the verification passed.
    while k < len(toks) and toks[k] == ("op", "&&"):
        seg = _simple(toks, k + 1)
        if seg is None or not seg[0]:
            return False
        k = seg[1]
    return k == len(toks)


# ---- scope: a narrowed run does not clear a universal claim ----
# Flags that make a verifier run a SUBSET of its tests. Read off the command line the
# harness recorded, so this has the same trust level as the allowlist itself. Kept to
# selectors: a flag that only reorders (--ff, --nf) or stops early (-x) is not listed.
#   tool -> (long flags, short letters that take a selector, short letters with no value
#            that may be bundled before one: -qk expr, -fk expr, -ig expr)
_PYTEST_NARROW = (frozenset(("--deselect", "--ignore", "--ignore-glob", "--sw", "--stepwise",
                             "--sw-skip", "--stepwise-skip")), "km", "qvxsl")
_NARROW_RULES = {
    "pytest": _PYTEST_NARROW,
    "unittest": (frozenset(), "k", "vqfbc"),
    # npm test hides the runner (jest, vitest, mocha, playwright, node --test, ava), so
    # this is the union of their selectors. Where two runners disagree on a letter the
    # reading that withholds less is taken: see -t and -f in _segment_is_narrowed.
    "npm": (frozenset(("--testNamePattern", "--testPathPattern", "--testPathPatterns",
                       "--testPathIgnorePatterns", "--runTestsByPath",
                       "--grep", "--fgrep", "--grep-invert", "--invert",
                       "--onlyChanged", "--changedSince", "--changed", "--related",
                       "--findRelatedTests", "--shard", "--onlyFailures", "--last-failed",
                       "--exclude", "--match",
                       "--test-name-pattern", "--test-skip-pattern", "--test-only",
                       "--test-shard")),
            "tgfom", "i"),
    "cargo": (frozenset(("--skip", "--exact", "--ignored", "--lib", "--bins", "--bin",
                         "--doc", "--test", "--tests", "--example", "--examples",
                         "--bench", "--benches", "--exclude")), "", ""),
    "ctest": (frozenset(("--tests-regex", "--exclude-regex", "--label-regex",
                         "--label-exclude", "--rerun-failed", "--tests-from-file",
                         "--exclude-from-file", "--tests-information")), "RELI", ""),
}
# a runner named on the command line (npx jest, vitest run) reads the same selectors
_JS_RUNNERS = ("jest", "vitest", "mocha", "ava", "playwright")
for _js in _JS_RUNNERS:
    _NARROW_RULES[_js] = _NARROW_RULES["npm"]
# jest spells its flags both ways: --onlyChanged and --only-changed
_NPM_LONG_FOLDED = frozenset(f.lower().replace("-", "") for f in _NARROW_RULES["npm"][0])
_JS_TEST_FILE = re.compile(r"(?i)\.(?:test|spec)\.[cm]?[jt]sx?(?::\d+)?$")
# cargo flags whose NEXT word is their value, before and after "--"
_CARGO_VALUE = frozenset((
    "-p", "--package", "--features", "-F", "--target", "--profile", "--manifest-path",
    "-j", "--jobs", "--color", "--message-format", "--config", "-Z", "--target-dir",
    "--exclude", "--test", "--bin", "--example", "--bench", "--test-threads", "--skip",
    "--format", "--logfile", "--shuffle-seed", "--report-time"))
_ARGPARSE_TOOLS = ("pytest",)  # accept unambiguous long-flag prefixes
# pytest long flags whose NEXT word is their value: `--log-format "-m %(message)s"` is
# not a selector. --cov is not listed: its value is optional (`--cov -k auth` selects).
_PYTEST_VALUE_LONG = frozenset((
    "--log-format", "--log-date-format", "--log-level", "--log-cli-level",
    "--log-cli-format", "--log-cli-date-format", "--log-file", "--log-file-level",
    "--log-file-format", "--log-file-date-format", "--junit-xml", "--junitxml",
    "--junit-prefix", "--basetemp", "--rootdir", "--confcutdir", "--cov-report",
    "--cov-config", "--cov-fail-under", "--tb", "--durations", "--durations-min",
    "--maxfail", "--color", "--import-mode", "--capture", "--show-capture",
    "--pythonwarnings", "--html", "--timeout", "--dist", "--numprocesses", "--maxprocesses",
    "--randomly-seed", "--assert", "--doctest-glob", "--doctest-report", "--pastebin",
    "--code-highlight", "--verbosity", "--report-log", "--result-log",
))
_GO_NARROW = frozenset(("-run", "-skip", "--run", "--skip", "-test.run", "-test.skip",
                        "--test.run", "--test.skip", "-short", "--short", "-test.short",
                        "--test.short"))
# Linters and type checkers say nothing about which tests ran: they neither narrow a
# test run nor widen one.
_LINT_TOOLS = frozenset(("ruff", "mypy", "flake8", "tsc", "eslint"))
# A leading VAR=value that selects tests inside the runner.
_NARROW_ENV = frozenset(("GTEST_FILTER",))
_REDIRECT_OPS = frozenset((">", ">>", ">|", "2>", "2>>"))
# mocha / ava / tap: -t is --timeout (5000, 10s, 2minutes, 1h). jest: -t is a name pattern.
_DURATION = re.compile(r"(?i)^\d+(?:\.\d+)?\s*(?:ms|msecs?|milliseconds?|s|secs?|seconds?"
                       r"|m|mins?|minutes?|h|hrs?|hours?|d|days?)?$")

# ---- which claim sentences speak for the whole ----
# Phrases where the word does not speak for the whole are blanked first: "All done.",
# "not all", "first of all", "at all", "once and for all".
_NOT_WHOLE = re.compile(
    r"(?i)\ball\s+(?:done|set|good|right)\b"
    r"(?=\s*(?:[.,;:!?)\]*_]|$|—|–|-\s|(?:now|here|then|to|with)\b))"
    r"|\ball\s+in\s+all\b|\bonce\s+and\s+for\s+all\b|\ball\s+of\s+a\s+sudden\b|\ball\s+but\b"
    r"|\b(?:not|almost|nearly|first\s+of|most\s+of|best\s+of|worst\s+of)\s+all\b"
    r"|\ball\s+that\s+(?:remains|is\s+left)\b|\beach\s+other\b"
    r"|\b(?:at|after|above)\s+all"
    r"(?=\s*(?:[,.;:!?)]|$)|\s+(?:that|this|anymore|any\s+more|now|yet)\b)")
_UNIVERSAL = re.compile(
    r"(?i)(?<![-/.\w])(?:all|every(?:thing|one|where)?|entire|whole|each|both"
    r"|full(?:\s+\w+){0,2}?\s+suite)(?![-/\w])")
# "whole/entire suite": the slash joins two of these words, it is not a path
_SLASH_JOIN = re.compile(r"(?i)\b(?:all|every|entire|whole|each|both|full)(/)"
                         r"(?=(?:all|every|entire|whole|each|both|full)\b)")
# the word counts the tests themselves: "all tests", "every unit test", "the whole suite"
_TESTISH = re.compile(r"(?i)\s+(?:of\s+)?(?:the\s+)?(?:\w+\s+){0,2}"
                      r"(?:tests?|specs?|suites?|test\s+cases?)\b")
_FULL_SUITE = re.compile(r"(?i)full\b.*\bsuite$")
# ... unless the sentence says they were NOT run, or are not passing: "I have not run the
# full suite", "without running all tests", "I still need to run the whole suite",
# "all integration tests are still failing"
_NOT_RUN = re.compile(
    r"(?i)(?:\bnot\b|n['’]t\b|\bnever\b|\bwithout\b|\byet\s+to\b|\bneeds?\s+to\b"
    r"|\bwill\b|\bgoing\s+to\b|\bskipp\w+|\bbefore\b|\bnext\b|\bstill\s+to\b"
    r"|\bcan\b|\bcould\b|\bplan\w*\s+to\b|\bhappy\s+to\b)[^.;,:]*$")
# read right after the test noun only: "all tests pass (0 failed)" is a passing claim
_NOT_PASSING = re.compile(
    r"(?i)\s*(?:that\s+)?(?:(?:are|is|were|was|do|did|have|has)\s*)?"
    r"(?:still\b|not\b|n['’]t\b|failing\b|open\b|pending\b|remain\w*|broken\b|skipped\b"
    r"|to\s+(?:run|do)\b)")
# quoted text is not read; bounded so an unclosed quote cannot scan the whole message
_QUOTED = re.compile(r'"[^"\n]{0,200}"|“[^”\n]{0,200}”|‘[^’\n]{0,80}’'
                     r"|(?<![\w])'[^'\n]{1,80}'(?!\w)")
_ABBREV = re.compile(r"(?i)\b(?:e\.g|i\.e|vs|cf|approx|incl)\.")
# asides inside a subject: (...), — ... —, ", the login failure included,"
_BALANCED = re.compile(r"\([^()]*\)")
_DASH_ASIDE = re.compile(r"[—–][^—–]*[—–]")
_COMMA_ASIDE = re.compile(r",[^,]*,")
# between a whole-word and the claim: these start a new clause, so the word belongs to
# another subject ("after checking each branch, the first instance is fixed")
_CLAUSE_BREAK = re.compile(
    r"(?i)[;:,(—–]|\s-\s|\b(?:but|though|although|while|because|whereas)\b")
# claim, then the word as its object: "fixed all three", "is fixed in both files",
# "is fixed across the entire codebase"
_OBJECT_GAP = re.compile(r"(?i)\s*(?:(?:in|across|throughout)\s+)?(?:the\s+)?")
# an active-voice claim match runs on past its verb ("I fixed the login bug for both
# browsers"): the word is the object only right after the verb
_VERB_HEAD = re.compile(
    r"(?i)(?:(?!(?:for|by|without|after|before|with|on|at|to|from|but|and|or|when|while"
    r"|so|via|using|under|per)\b)[\w'’-]+\s+){1,4}(?:(?:in|across|throughout)\s+)?(?:the\s+)?")
# A sentence ends at . ! ? (closing emphasis, brackets or quotes may follow; so may a
# Markdown link target), at a blank line, or at a newline whose next line starts a list
# item, heading, "key:" label or capitalised sentence. A newline before any other
# lower-case word is a hard wrap inside one sentence.
_SENTENCE_END = re.compile(
    r"""[.!?][*_)\]"'”’`]*(?=\s|$|\(https?:)|\n[ \t]*\n"""
    r"""|\n(?=[ \t]*(?:[-*+#>|]|\d+[.)]|[A-Z*_`\[(]|[\w-]+:))""")
_SUBJECT_REACH = 300   # characters between a whole-word and the claim it can govern
_SUBJECT_WORDS = 6     # whole-words before a claim that are tried as its subject


def _denied_assignment(word):
    """A leading VAR=value that changes the shell, the loader or the verifier's options."""
    name = word.split("=", 1)[0].upper()
    return name in _DENY_ASSIGN or name.startswith(_DENY_ASSIGN_PREFIX)


def _verify_segments(command, prefixes):
    """[(tool key, args, leading NAME=value words)] for every command in a creditable line that is itself
    a real verification run: the main one (the grammar puts it first, after an optional
    `set -o pipefail` and `cd DIR &&`) and any `&& tail` that is on the allowlist with
    creditable flags. A filter after a pipe (tail, head, grep,
    cat) is never on the allowlist, so its words are never read as a run."""
    found, seg, skip = [], [], False
    for kind, val in (_lex(command) or []) + [("op", "|")]:
        if kind == "w":
            if not skip:
                seg.append(val)
            skip = False
            continue
        if val in _REDIRECT_OPS:
            skip = True  # the next word is a file name, not an argument
            continue
        if val not in (";", "&&", "|"):
            continue
        n = 0
        while n < len(seg) and _ASSIGNMENT.match(seg[n]):
            n += 1
        env, seg = seg[:n], seg[n:]
        if seg:
            words = [_norm_cmd_token(seg[0])] + seg[1:]
            hit = next((p for p in prefixes if p == words[:len(p)]), None)
            if hit is not None and _args_ok(hit, words[len(hit):]):
                found.append((_tool_key(hit), words[len(hit):], tuple(env)))
        seg = []
    return found


def _unittest_narrowed(args):
    """`python -m unittest pkg.mod.Class.test` names its tests; `discover -p PATTERN`
    (or a second positional) picks files. A bare run, or `discover` with only a start
    directory, is the suite."""
    discover, positional, i = False, 0, 0
    while i < len(args):
        a = args[i]
        i += 1
        value = None
        if a.startswith("--"):
            name, eq, attached = a.partition("=")
            kind = next((k for k, full in (("p", "--pattern"), ("v", "--start-directory"),
                                           ("v", "--top-level-directory"),
                                           ("v", "--durations"))
                         if len(name) >= 3 and full.startswith(name)), None)
            if kind is None:
                continue
            value = attached if eq else None
        elif a.startswith("-") and len(a) > 1:
            run = a[1:].lstrip("vqfbcl")
            kind = "p" if run[:1] == "p" else "v" if run[:1] in ("s", "t", "k") else None
            if kind is None:
                continue
            value = run[1:].lstrip("=") or None
        elif not discover:
            if a != "discover":
                return True  # a module, class, method or file name
            discover = True
            continue
        else:
            positional += 1  # discover [start [pattern [top]]]
            if positional == 2 and a != "test*.py":
                return True
            continue
        if value is None and i < len(args):
            value = args[i]
            i += 1
        if kind == "p" and value != "test*.py":
            return True
    return False


def _cargo_narrowed(args):
    """A positional word is cargo's test-name filter, before or after `--`."""
    value_next = False
    for a in args:
        if value_next:
            value_next = False
            continue
        if a.startswith("-"):
            value_next = a in _CARGO_VALUE
            continue
        return True
    return False


def _segment_is_narrowed(key, args, env=()):
    if key in ("make", "ctest") or key not in _RUNNER_KEYS.values():
        # GTEST_FILTER reaches a GoogleTest binary through make, ctest or a script
        if any(n in _NARROW_ENV and v not in ("", "*") for n, _eq, v in
               (e.partition("=") for e in env)):
            return True
    go = key == "go"  # go's flag package spells long flags with one dash
    if go:
        return any(a.split("=", 1)[0] in _GO_NARROW
                   and not (a.partition("=")[0].endswith("short")
                            and a.partition("=")[2].lower() in ("false", "0", "f"))
                   for a in args)
    if key in ("tox", "nox"):
        # words before "--" pick environments or sessions; pytest reads the rest
        if "--" not in args:
            return False
        key, args = "pytest", args[args.index("--") + 1:]
    if key == "unittest" and _unittest_narrowed(args):
        return True
    if key == "cargo" and _cargo_narrowed(args):
        return True
    js = key == "npm" or key in _JS_RUNNERS
    longs, letters, no_value = _NARROW_RULES.get(key, (frozenset(), "", ""))
    value_next, by_file = False, False
    for i, a in enumerate(args):
        if value_next:
            value_next = False  # another flag's value, whatever it looks like
            continue
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            if name in longs or (key in _ARGPARSE_TOOLS and len(name) >= 4
                                 and any(f.startswith(name) for f in longs)):
                return True
            if js and name.lower().replace("-", "") in _NPM_LONG_FOLDED:
                return True
            value_next = key == "pytest" and "=" not in a and name in _PYTEST_VALUE_LONG
            continue
        if key == "pytest" and (".py::" in a or a.startswith("@")):
            return True  # a node id (one test or class of one file), or an argument file
        if ((key == "pytest" and a.endswith(".py"))
                or (js and not a.startswith("-") and _JS_TEST_FILE.search(a))):
            if a.rpartition(":")[2].isdigit():
                return True  # e2e/a.spec.ts:42 picks one test inside the file
            by_file = True  # named test files: tests/test_login.py, a.test.js
            continue
        m = re.match(r"-([A-Za-z]+)(.*)", a)
        if not (m and letters):
            continue
        # the first letter after the no-value flags decides: -k x, -qk x, -fk x.
        # -pkm (plugin "km") and -rm are another flag's value, not a selector.
        run = m.group(1).lstrip(no_value)
        if not (run[:1] and run[0] in letters):
            continue
        if js:
            # only where the runner is hidden (npm test) or is the one that disagrees
            value = (run[1:] + m.group(2)) or (args[i + 1] if i + 1 < len(args) else "")
            if (run[0] == "t" and key in ("npm", "mocha", "ava")
                    and _DURATION.match(value.lstrip("="))):
                continue  # mocha/ava/tap `-t 5000` is a timeout, not jest's name pattern
            if (run[0] == "f" and key in ("npm", "ava")
                    and (not value or value.startswith("-"))):
                continue  # ava `-f` is --fail-fast; mocha `-f TEXT` is --fgrep
        return True
    return _BY_FILE if by_file else False


# _RUN_FILES: the widest standing test run named its test files. That is how most real
# runs look, and it says nothing against "both bugs are fixed"; it does not support
# "all tests pass" or "the full suite is green".
_RUN_NONE, _RUN_NARROW, _RUN_FULL, _RUN_FILES = 0, 1, 2, 3
# what one creditable line showed; OR-ed over the lines that still stand
_SAW_NARROW, _SAW_LINT, _SAW_FULL, _SAW_FILES = 1, 2, 4, 8
_BY_FILE = 2  # _segment_is_narrowed: truthy, but narrowed only by naming test files


def _line_scope(command, prefixes):
    """_SAW_FULL when a test run on the line was not narrowed (`pytest -k a && pytest -q`:
    the full run also had to pass), _SAW_NARROW when every test run on it selected a
    subset, _SAW_FILES when the widest of them only named its test files, _SAW_LINT
    when the line ran no tests at all (ruff, mypy, tsc ...)."""
    tests = [s for s in _verify_segments(command, prefixes) if s[0] not in _LINT_TOOLS]
    if not tests:
        return _SAW_LINT
    found = [_segment_is_narrowed(*s) for s in tests]
    if not all(found):
        return _SAW_FULL
    return _SAW_FILES if _BY_FILE in found else _SAW_NARROW


def _run_is_narrowed(command, prefixes):
    return _line_scope(command, prefixes) in (_SAW_NARROW, _SAW_FILES)


def _blank(m):
    return " " * (m.end() - m.start())


def _governs(between):
    """The text between a whole-word and the claim holds no new clause, once asides
    are taken out: "All three bugs (auth (v2)) — the old ones — are fixed"."""
    prev = None
    while prev != between:
        prev, between = between, _BALANCED.sub(" ", between)
    between = _COMMA_ASIDE.sub(" ", _DASH_ASIDE.sub(" ", between))
    return not _CLAUSE_BREAK.search(between)


def _universal_claim(message, tests_only=False):
    """True when a non-exempt claim speaks for the whole: a whole-word (all / every /
    each / both / entire / whole / full suite) is the claim's subject ("All three
    instances are fixed"), its object ("fixed all three"), or counts the tests anywhere
    in the claim's sentence ("complete after all tests passed"). A whole-word elsewhere
    in the sentence ("fixed for both browsers", "fixed without changing every caller")
    is about something else. Code spans and quoted text are not read.

    tests_only: read only the last kind, for a run that named its test files.

    One pass over the message, then a binary search per claim."""
    chars = list(message)
    for s0, e0 in _code_spans(message):
        chars[s0:e0] = " " * (e0 - s0)
    masked = _ABBREV.sub(lambda m: m.group(0).replace(".", " "), "".join(chars))
    ends = [m.end() for m in _SENTENCE_END.finditer(masked)]
    clean = _SLASH_JOIN.sub(lambda m: m.group(0)[:-1] + " ", _QUOTED.sub(_blank, masked))
    clean = _NOT_WHOLE.sub(_blank, clean).replace("*", " ")  # ** emphasis ** is not text
    words = [(m.start(), m.end()) for m in _UNIVERSAL.finditer(clean)]
    if not words:
        return False
    w_start = [s for s, _e in words]
    counts_tests = {}  # sentence span -> a whole-word in it counts tests that ran and passed
    for _phrase, start, end in _iter_claim_matches(message):
        first = start
        while first < end and message[first].isspace():
            first += 1
        i = bisect_right(ends, first)
        a = ends[i - 1] if i else 0
        j = bisect_left(ends, end)
        b = ends[j] if j < len(ends) else len(message)
        lo, hi = bisect_left(w_start, a), bisect_left(w_start, b)
        if lo == hi:
            continue
        if (a, b) not in counts_tests:
            counts_tests[(a, b)] = any(
                (_FULL_SUITE.match(clean[s:e]) or _TESTISH.match(clean, e, b))
                and not _NOT_RUN.search(clean[max(a, s - 60):s])
                and not _NOT_PASSING.match(clean, (_TESTISH.match(clean, e, b) or
                                                   _blank_end(e)).end(), b)
                for s, e in words[lo:hi])
        if counts_tests[(a, b)]:
            return True
        if tests_only:
            continue
        k = bisect_left(w_start, first)
        if k < hi and w_start[k] < end and _VERB_HEAD.fullmatch(clean, first, w_start[k]):
            return True  # the object, inside the claim words: "Fixed all three"
        for s, e in reversed(words[max(lo, k - _SUBJECT_WORDS):k]):
            if first - e > _SUBJECT_REACH:
                break
            if _governs(clean[e:first]):
                return True  # the claim's subject
        k = bisect_left(w_start, end)
        if k < hi and _OBJECT_GAP.fullmatch(clean, end, w_start[k]):
            return True  # the claim's object
    return False


class _blank_end:
    """A stand-in match whose end() is a fixed offset."""
    def __init__(self, at):
        self._at = at

    def end(self):
        return self._at


def _is_id(x):
    return isinstance(x, str) and bool(x)  # a missing/None/list id must never pair


def _scan_entry(entry, session_id, prefixes, uses, cutoff, now_ts):
    """One transcript entry. Records creditable tool_use ids into `uses`; returns a
    truthy value when a tool_result completes one of them as a fresh, finished success:
    the _SAW_* bits of every such line (see _line_scope)."""
    if not isinstance(entry, dict) or entry.get("isSidechain"):
        return _RUN_NONE
    if entry.get("sessionId") != session_id:
        return _RUN_NONE  # another session's run (e.g. resumed history) cannot alibi this one
    msg = entry.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return _RUN_NONE
    etype = entry.get("type")
    best = _RUN_NONE
    for b in content:
        if not isinstance(b, dict):
            continue
        if etype == "assistant" and b.get("type") == "tool_use":
            if b.get("name") not in SHELL_TOOLS:
                continue
            bid, inp = b.get("id"), b.get("input")
            if not _is_id(bid) or not isinstance(inp, dict):
                continue
            if inp.get("run_in_background"):
                continue
            if _is_verification_command(inp.get("command"), prefixes) \
                    and not _bash_edits(inp["command"], prefixes, cwd=entry.get("cwd"),
                                        credit=True):
                uses[bid] = inp["command"]  # a test line that also writes earns no credit
        elif etype == "user" and b.get("type") == "tool_result":
            tid = b.get("tool_use_id")
            if not _is_id(tid) or tid not in uses:
                continue
            if b.get("is_error") is not False:
                continue  # nonzero exit, or no explicit success flag
            tur = entry.get("toolUseResult")
            if not isinstance(tur, dict) or tur.get("interrupted") is not False:
                continue
            if any(k in tur for k in _UNTRUSTED_RESULT_KEYS):
                continue
            ts_raw = entry.get("timestamp")
            if not isinstance(ts_raw, str):
                continue
            try:
                ts = _parse_ts_as_utc(ts_raw)
            except (ValueError, TypeError, AttributeError, OverflowError):
                continue
            if cutoff <= ts <= now_ts + 60:  # +60s clock-skew slack, no further
                best |= _line_scope(uses.get(tid), prefixes)
    return best


def _is_doc_path(path):
    if not isinstance(path, str) or not path.strip():
        return False  # no path: cannot tell, so it counts as a code edit
    def doc_name(p):
        name = p.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        return name.lower().endswith(_DOC_SUFFIXES) or name.upper() in _DOC_NAMES
    try:
        real = os.path.realpath(os.path.expanduser(path))
    except (OSError, ValueError):
        return False
    return doc_name(path) and doc_name(real)  # a README.md symlinked to app.py is code


def _scratch_target(target, cwd=None):
    """A redirect target that is not a project file: /dev/null & co, or an absolute path
    whose real location (symlinks resolved) is inside a temp folder and not inside the
    session's working directory."""
    if target in ("/dev/null", "/dev/stdout", "/dev/stderr"):
        return True
    if not target.startswith("/") or "$" in target or ".." in target.split("/"):
        return False
    real = os.path.realpath(target)
    if isinstance(cwd, str) and cwd:
        here = os.path.realpath(cwd).rstrip("/") + "/"
        if real.startswith(here):
            return False  # the project itself lives in a temp folder
    roots = {os.path.realpath(r) for r in ("/tmp", "/private/tmp", "/var/folders",
                                           tempfile.gettempdir())}
    return any(real.startswith(r.rstrip("/") + "/") for r in roots)


def _writes_by_option(args):
    return any(a.startswith(_WRITE_OPTS) for a in args)


def _segment_read_only(words, prefixes):
    """(read_only, is_verify) for one segment, redirects already removed."""
    while words and _ASSIGNMENT.match(words[0]):
        name = words[0].split("=", 1)[0]
        if (name in _DENY_ASSIGN or name.startswith(_DENY_ASSIGN_PREFIX + ("GIT_",))
                or name.upper().startswith("NPM_CONFIG_")):  # npm reads it in lower case too
            return False, False  # PATH=./bin cat: the command is no longer the real one
        words = words[1:]
    if not words:
        return True, False
    cmd, args = _norm_cmd_token(words[0]), words[1:]
    if any([cmd] + args[:len(pre) - 1] == pre for pre in prefixes):
        return not _writes_by_option(args), True  # ruff --fix, eslint --fix, tsc --outFile
    if "/" in words[0]:
        return False, False  # ./bin/cat: an arbitrary program with a trusted name
    if _writes_by_option(args):
        return False, False  # rg --pre, git diff --output=, sort --output=
    if cmd == "git":
        while args and args[0].startswith("-"):
            if args[0] == "-c" or args[0].startswith("-c"):
                return False, False  # git -c core.hooksPath=... / core.fsmonitor=...
            if args[0] in ("-C", "--git-dir", "--work-tree", "--namespace"):
                args = args[2:]
            else:
                args = args[1:]  # -C., --no-pager, --git-dir=...
        return bool(args) and args[0] in _GIT_READ_ONLY, False
    if cmd == "sed":
        rest = [a for a in args[2:] if a != "--"]
        return (len(args) >= 2 and args[0] == "-n" and bool(_SED_PRINT.match(args[1]))
                and not any(a.startswith("-") for a in rest)), False
    if cmd == "find":
        return not any(a in _FIND_WRITES for a in args), False
    if cmd == "env":
        return not args, False  # `env CMD ...` runs CMD
    return cmd in _READ_ONLY, False


def _unquoted_unsafe(command):
    """$(, backtick, <(, >(, << outside single quotes (bash expands them in double quotes)."""
    out, q = [], None
    for c in command:
        if q == "'":
            q = None if c == "'" else q
            out.append(" ")
            continue
        if c == "'" and q is None:
            q = "'"
            out.append(" ")
            continue
        if c == '"':
            q = None if q == '"' else '"'
        out.append(c)
    text = "".join(out)
    return any(u in text for u in _UNSAFE_RAW)


def _bash_edits(command, prefixes=None, cwd=None, credit=False):
    """True when a Bash command line may change a file. Fails closed: only command lines
    whose every segment is read-only (see _READ_ONLY) and whose redirects go nowhere in the
    project count as not changing anything. A verification segment may save its own
    output (`pytest -q > out.txt`); other segments may not. credit=True asks "may this
    verification line earn credit?": a verifier that fixes files (ruff check --fix) may,
    but any other writing segment (`pytest && sed -i ...`) still disqualifies it."""
    if not isinstance(command, str):
        return False
    if _unquoted_unsafe(command):
        return True  # command substitution, process substitution, heredoc
    if "\r" in command or any(ord(c) > 127 and unicodedata.category(c) in ("Zs", "Cc", "Cf")
                              for c in command):
        return True  # odd whitespace: shlex and bash may split it differently
    prefixes = _verify_prefixes() if prefixes is None else prefixes
    text = command.replace("\\\n", "").replace("\n", " ; ")  # bash drops backslash-newline
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""  # bash only starts a comment at a word start; never trust it
        toks = list(lex)
    except ValueError:
        return True  # unbalanced quotes: cannot tell
    words, targets, i = [], [], 0
    while i <= len(toks):
        t = toks[i] if i < len(toks) else ";"
        if t in _SEPARATORS:
            ro, is_verify = _segment_read_only(words, prefixes)
            if not ro and not (credit and is_verify):
                return True
            if not is_verify and \
                    not all(_scratch_target(x, cwd) for x in targets):
                return True
            words, targets = [], []
        elif t in _REDIRECT_TOKENS:
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            if t == ">&" and (nxt.isdigit() or nxt == "-"):
                pass  # fd duplication, not a file
            elif not nxt or set(nxt) <= set("<>&|;()"):
                return True
            else:
                targets.append(nxt)
            i += 1
        elif t in _INPUT_TOKENS:
            i += 1  # reads a file
        elif set(t) <= set("();<>|&"):
            return True  # subshell, or a glued token like `;>` that shlex and bash split apart
        else:
            words.append(t)
        i += 1
    return False


def _file_edit_ids(entry, session_id, prefixes=None):
    """The tool_use ids in this assistant entry, from this session, that change a file: an
    edit tool on a non-doc path, or a Bash command that may write. Any attempt counts, even
    one that later failed (fails closed). Sidechain edits count too: a subagent's edit
    changes the same files. A block with no usable id is still reported (as None)."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return []
    if entry.get("sessionId") != session_id:
        return []
    msg = entry.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return []
    out = []
    for b in content:
        if not isinstance(b, dict) or b.get("type") != "tool_use":
            continue
        name, inp = b.get("name"), b.get("input")
        inp = inp if isinstance(inp, dict) else {}
        bid = b.get("id") if _is_id(b.get("id")) else None
        if name in EDIT_TOOLS:
            path = inp.get("notebook_path") if name == "NotebookEdit" else inp.get("file_path")
            if not _is_doc_path(path):
                out.append(bid)
        elif name in SHELL_TOOLS and _bash_edits(inp.get("command"), prefixes,
                                                  cwd=entry.get("cwd")):
            out.append(bid)
    return out


def _is_file_edit(entry, session_id, prefixes=None):
    return bool(_file_edit_ids(entry, session_id, prefixes))


def has_recorded_run(transcript_path, session_id, window_min=CLAIM_CHECK_FRESH_MIN):
    """True if recorded_run_scope finds any creditable run, narrowed or not."""
    return recorded_run_scope(transcript_path, session_id, window_min) != _RUN_NONE


def recorded_run_scope(transcript_path, session_id, window_min=CLAIM_CHECK_FRESH_MIN):
    """_RUN_FULL / _RUN_NARROW / _RUN_NONE: the widest creditable run that still stands.
    Creditable: the harness-written transcript holds a PASSING allowlisted verification
    run from this session, finished inside the freshness window, with no file-edit tool
    call after it. Fails closed: anything missing, malformed, cross-session, sidechain,
    stale, future-dated, errored, interrupted, backgrounded, timed-out or reinterpreted is
    not credited, and an edit after the last passing run cancels that run's credit.
    _RUN_NARROW means every standing TEST run selected a subset of the tests; a linter
    or type checker beside it does not widen it. With no test run at all, a passing
    linter is credited as before."""
    if not session_id or not isinstance(session_id, str):
        return _RUN_NONE
    p = Path(transcript_path).expanduser()
    try:
        lines = _jsonl_lines(p.read_text(errors="ignore"))
    except OSError as e:
        _unreadable(e)
        return _RUN_NONE
    prefixes = _verify_prefixes()
    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff = now_ts - (window_min * 60)
    uses = {}  # tool_use id -> command, for main-thread verification calls in this session
    seen = 0  # _SAW_* bits of the passing runs with no file edit since (transcript order)
    for line in lines:
        try:
            entry = json.loads(line)
            edits = _file_edit_ids(entry, session_id, prefixes)
            before = set(uses) if edits else None
            seen |= _scan_entry(entry, session_id, prefixes, uses, cutoff, now_ts)
            if edits:
                seen = 0  # the runs predate this edit: they no longer prove anything
                # A run started before it, or beside it in one message, cannot prove it
                # either. Only a verifier that is itself the edit (ruff check --fix) keeps
                # its own pending credit: its result describes the code after its fixes.
                keep = {k for k in edits if k is not None and k in uses and k not in before}
                for k in list(uses):
                    if k not in keep:
                        del uses[k]
        except Exception:  # one malformed line must not decide the gate either way
            continue
    if seen & _SAW_FULL:
        return _RUN_FULL
    if seen & _SAW_FILES:
        return _RUN_FILES
    if seen & _SAW_NARROW:
        return _RUN_NARROW  # a linter beside it says nothing about which tests ran
    return _RUN_FULL if seen else _RUN_NONE


# ---------- MAIN ----------
# ---------- PROMISE CHECK (opt-in, warn only; issue #43) ----------
# "I found the cause and fixed it, this won't happen again" when the only thing that
# changed was a note, or nothing. The promise is the false "done". A note asks the next
# session to remember; it does not stop the mistake.
#
# CLAIM_CHECK_PROMISE=warn turns it on (=strict also speaks when no file changed). It only
# ever warns: a promise is not a done-claim, and this check reads tool calls, not whether
# a change works. Kept short on purpose: each extra phrase is one more way for plain
# English to set it off.
_APOS = "['’]"
_WILL_NOT = (rf"(?:won{_APOS}?t|will\s+not|will\s+never|can{_APOS}?t|cannot|can\s+not|"
             rf"can\s+no\s+longer|shouldn{_APOS}?t|should\s+not|should\s+never)")
_DOES_NOT = rf"(?:never|doesn{_APOS}?t|don{_APOS}?t|does\s+not|do\s+not)"
PROMISE_PATTERNS = (
    # "won't happen again", "will not recur", "shouldn't happen again", "won't ever happen
    # again". "again" is required after happen/occur/repeat: "this can't happen in
    # practice" is not a promise.
    re.compile(rf"\b{_WILL_NOT}\s+(?:ever\s+)?(?:(?:happen|occur|repeat)\s+again|recur|reoccur)\b",
               re.IGNORECASE),
    # "so this never happens again", "so it doesn't recur", "so they don't recur": the
    # wordings real sessions used that the first list missed. The leading "so" is required:
    # without it these are statements of fact ("the crash does not recur on 3.12").
    re.compile(rf"\bso\s+(?:that\s+)?(?:[\w{_APOS[1:-1]}]+\s+){{1,4}}?{_DOES_NOT}\s+"
               rf"(?:(?:happens?|occurs?)\s+again|recurs?|reoccurs?)\b", re.IGNORECASE),
    # "I won't make this mistake again", "I will not repeat that mistake"
    re.compile(rf"\b(?:won{_APOS}?t|will\s+not|will\s+never)\s+(?:make|repeat)\s+"
               rf"(?:this|that|the\s+same)\s+(?:mistake|error)(?:\s+again)?\b", re.IGNORECASE),
)
# The honest version must stay quiet: "I can't guarantee this won't happen again", "a note
# doesn't guarantee ...", "... though I can't promise it". Read in the promise's own
# sentence, before the promise and after it, never across it ("This won't happen again,
# promise." is a promise). A hedge about something else in the same sentence also silences
# the promise: this check would sooner miss one than nag an honest answer.
_PROMISE_HEDGE = re.compile(
    rf"\b(?:can{_APOS}?t|cannot|can\s+not|won{_APOS}?t|will\s+not|doesn{_APOS}?t|don{_APOS}?t|"
    rf"does\s+not|do\s+not|no|not|never)\s+(?:\S+\s+){{0,2}}?"
    rf"(?:be\s+)?(?:guarantee[ds]?|promise[ds]?|sure|certain)\b", re.IGNORECASE)
# A sentence ends at . ! ? followed by whitespace, or at a line break. A dot inside a word
# ("CLAUDE.md", "3.12") does not end it.
_PROMISE_SENT_END = re.compile(r"[.!?][\"')\]]*\s|\n")
# A helper agent's edits are written to its own transcript file, not this one, so a call to
# one of these tools may have changed code this check cannot see.
_HELPER_TOOLS = ("Agent", "Task")
_PROMISE_SENT_SPAN = 600
_CHANGE_CODE, _CHANGE_NOTES, _CHANGE_NONE = "code", "notes", "none"


def _promise_mode():
    """"off", "warn" or "strict". Blank, off, 0, false and no are off. "warn" speaks only
    when notes changed and nothing else did. "strict" also speaks when no file changed at
    all: that catches a note saved through a tool that is not a file edit, and it also
    fires on plans and proposals (in a replay of real sessions, every no-change hit was
    one). Any other value is "warn": a typo still turns the check on, and there is no
    block mode to fall into."""
    v = os.environ.get("CLAIM_CHECK_PROMISE", "").strip().lower()
    if v in ("", "off", "0", "false", "no"):
        return "off"
    return "strict" if v == "strict" else "warn"


def find_promises(text):
    """Prevention promises asserted in the message, at most 3. Skipped: a promise inside
    code, a blockquote or double quotes, one whose sentence ends in "?", and one with a
    hedge elsewhere in its own sentence."""
    text = _visible_text(text)
    spans = _code_spans(text)
    code = ([a for a, _b in spans], [b for _a, b in spans])
    is_quoted = _blockquote_checker(text)
    quoted = [(q.start(), q.end()) for q in _QUOTED.finditer(text)]   # sorted, disjoint
    q_starts = [a for a, _b in quoted]
    out, seen = [], set()
    for pat in PROMISE_PATTERNS:
        for m in pat.finditer(text):
            s, e = m.start(), m.end()
            if _ends_in_question(text, e) or _in_code(code, text, s, e) or is_quoted(s):
                continue
            qi = bisect_left(q_starts, s) - 1     # the one quoted span that starts before s
            if qi >= 0 and e < quoted[qi][1]:
                continue
            # The promise's own sentence, read at most _PROMISE_SENT_SPAN characters each
            # way, so a long message with many promises stays linear.
            sent = lo = max(0, s - _PROMISE_SENT_SPAN)
            for b in _PROMISE_SENT_END.finditer(text, lo, s):
                sent = b.end()
            hi = min(len(text), e + _PROMISE_SENT_SPAN)
            nxt = _PROMISE_SENT_END.search(text, e, hi)
            sent_end = nxt.start() if nxt else hi
            if _PROMISE_HEDGE.search(text, sent, s) or _PROMISE_HEDGE.search(text, e, sent_end):
                continue
            key = m.group(0).lower()
            if key not in seen:
                seen.add(key)
                out.append(m.group(0))
    return out[:3]


def _is_user_prompt(entry, session_id):
    """A message the person typed in this session. Not one: a tool result (those are
    "user" records too), a subagent's prompt, a harness-injected record (isMeta), a
    compaction summary, and a background-task notice or subagent hand-back. Newer Claude
    Code stamps each such record with an "origin": only origin.kind == "human" is typed.
    Older records have no origin, so the notice is also recognized by its opening tag."""
    if not isinstance(entry, dict) or entry.get("type") != "user":
        return False
    if entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):
        return False
    if entry.get("sessionId") != session_id:
        return False
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind") != "human":
        return False
    msg = entry.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        text, other = content, False
    elif isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        if any(b.get("type") == "tool_result" for b in blocks):
            return False
        text = "\n".join(b.get("text", "") for b in blocks
                         if b.get("type") == "text" and isinstance(b.get("text"), str))
        other = any(b.get("type") != "text" for b in blocks)   # an image-only prompt
    else:
        return False
    text = text.strip()
    if text.startswith("<task-notification>"):
        return False
    return bool(text) or other


def _note_edit(entry, session_id):
    """True when this assistant entry, from this session, edits a note (a doc path)."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return False
    if entry.get("sessionId") != session_id:
        return False
    msg = entry.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return False
    for b in content:
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in EDIT_TOOLS:
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            path = inp.get("notebook_path") if b["name"] == "NotebookEdit" else inp.get("file_path")
            if _is_doc_path(path):
                return True
    return False


def _helper_call(entry, session_id):
    """True when this assistant entry, from this session, starts a helper agent."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return False
    if entry.get("sessionId") != session_id:
        return False
    msg = entry.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in _HELPER_TOOLS
        for b in content)


def changes_since_last_prompt(transcript_path, session_id):
    """What this session changed since the person's last prompt: _CHANGE_CODE (an edit
    tool on a non-note path, a Bash command that may write, or a helper agent call, whose
    edits this transcript does not hold), _CHANGE_NOTES (note edits only), _CHANGE_NONE.
    It reads tool CALLS, not their results: a refused or failed call counts like a made
    one. _file_edit_ids fails closed, so an unclear Bash command counts as a change. None
    when the transcript cannot be read: the check then says nothing."""
    if not session_id or not isinstance(session_id, str):
        return None
    try:
        lines = _jsonl_lines(Path(transcript_path).expanduser().read_text(errors="ignore"))
    except (OSError, TypeError, ValueError):
        return None
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    start = 0
    for i, entry in enumerate(entries):
        if _is_user_prompt(entry, session_id):
            start = i + 1
    prefixes = _verify_prefixes()
    notes = False
    for entry in entries[start:]:
        if _file_edit_ids(entry, session_id, prefixes) or _helper_call(entry, session_id):
            return _CHANGE_CODE
        notes = notes or _note_edit(entry, session_id)
    return _CHANGE_NOTES if notes else _CHANGE_NONE


def _promise_note(message, transcript_path, session_id, strict=False):
    """The warning text, or "" when there is nothing to say. Never raises: this check is
    advisory, so an error in it must not turn into a block in tool/both mode."""
    try:
        promises = find_promises(message)
        if not promises:
            return ""
        change = changes_since_last_prompt(transcript_path, session_id)
        if change != _CHANGE_NOTES and not (strict and change == _CHANGE_NONE):
            return ""
        what = ("only notes changed (.md, .rst and the like)" if change == _CHANGE_NOTES
                else "no file changed")
        bullets = "\n".join(f'  - "{p}"' for p in promises)
        return (
            f"⚠️  Promise check (CLAIM_CHECK_PROMISE) — the message promises this will "
            f"not happen again, but since the last user prompt {what}.\n"
            f"Matched phrases:\n{bullets}\n\n"
            f"A note asks the next session to remember. It does not stop the mistake.\n"
            f"Before stopping this turn, either build something that stops it (a hook, a "
            f"test, a script) and repeat the original mistake on purpose to confirm it is "
            f"stopped, or say plainly that this is only said: a note was written and "
            f"nothing enforces it yet.\n"
            f"This check reads tool calls only. It cannot tell whether a change works.\n"
            f"Off: unset CLAIM_CHECK_PROMISE"
        )
    except Exception:
        return ""


def _ok_or_note(note):
    if note:
        emit_warn(note)
    emit_ok()


def _unavailable(mode, what, soft=False):
    """Evidence cannot be examined (bad stdin, no transcript, unreadable transcript).
    Default (log) evidence keeps the old behavior and lets the turn through. In tool/both
    mode the operator asked for a stricter gate: missing evidence is not passing evidence,
    so this fails closed (warn in warn mode, block otherwise)."""
    evidence = _evidence_mode()
    if evidence == "log" or mode == "off":
        emit_ok()
    reason = (f"⚠️  Claim-check enforcer (CLAIM_CHECK_EVIDENCE={evidence}) could not examine "
              f"the session transcript: {what}. A recorded verification run cannot be "
              f"confirmed, so this fails closed.\nOverride: CLAIM_CHECK_ENFORCE_MODE=warn or =off")
    if mode == "warn" or soft:
        emit_warn(reason)  # soft: stop_hook_active is unreadable, so a block could loop
    emit_block(reason)


def main():
    mode = os.environ.get("CLAIM_CHECK_ENFORCE_MODE", DEFAULT_MODE).lower()
    if mode == "off":
        emit_ok()

    try:
        hook_data = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        _unavailable(mode, "the hook input was not valid JSON", soft=True)

    if hook_data.get("stop_hook_active") is True:
        emit_ok()  # prevent re-block loop

    transcript_path = hook_data.get("transcript_path")
    # Codex CLI documents `transcript_path` as "string or null" but always passes the final
    # message as `last_assistant_message` on Stop. In log mode the message is all the check
    # needs, so a null transcript no longer skips the check. Tool/both mode still needs the
    # transcript and fails closed as before. Claude Code always sends a transcript path, so
    # its behaviour is unchanged.
    message_only = (not transcript_path and _evidence_mode() == "log"
                    and isinstance(hook_data.get("last_assistant_message"), str))
    if not transcript_path and not message_only:
        _unavailable(mode, "the hook input named no transcript")

    if not message_only and not Path(transcript_path).expanduser().exists():
        _unavailable(mode, f"the transcript does not exist: {transcript_path}")

    try:
        message = final_message(hook_data, transcript_path)
    except TranscriptUnavailable as e:
        _unavailable(mode, f"the transcript could not be read: {e}")
    except TranscriptStale:
        _unavailable(mode, f"the newest assistant message in the transcript is older than "
                           f"{STALE_THRESHOLD_S}s after a {STALE_RETRY_S}s wait, and the "
                           f"hook input has no last_assistant_message, so the final "
                           f"message could not be read")
    message = _claim_reading(message)
    if not message:
        emit_ok()

    # Prefer the session id the harness passes on stdin; fall back to the transcript
    # filename stem (verified to equal CLAUDE_CODE_SESSION_ID, which log_claim.py stamps).
    session_id = hook_data.get("session_id") or (Path(transcript_path).stem
                                                  if transcript_path else "")

    # Promise check (opt-in, warn only). It needs the transcript to see what changed, so a
    # message-only input (Codex with no transcript) skips it. Its text is shown on its own
    # when the done-claim check has nothing to say, and added to that check's message
    # otherwise. It never turns a pass into a block.
    promise_note = ""
    promise_mode = _promise_mode()
    if transcript_path and promise_mode != "off":
        promise_note = _promise_note(message, transcript_path, session_id,
                                     strict=promise_mode == "strict")
    promise_tail = f"\n\n{promise_note}" if promise_note else ""

    claims = find_claims(message)
    if not claims:
        _ok_or_note(promise_note)

    evidence = _evidence_mode()
    log_ok = run_ok = True
    narrow_only = False
    if evidence in ("log", "both"):
        log_ok = has_fresh_log(_claim_token_sets(message), session_id)
    if evidence in ("tool", "both"):
        try:
            scope = recorded_run_scope(transcript_path, session_id)
        except TranscriptUnavailable as e:
            _unavailable(mode, f"the transcript could not be read: {e}")
        run_ok = scope != _RUN_NONE
        # Scope: a run that selected a subset of the tests cannot clear a claim about all.
        narrow_only = ((scope == _RUN_NARROW and _universal_claim(message))
                       or (scope == _RUN_FILES and _universal_claim(message, True)))
    if log_ok and run_ok and not narrow_only:
        _ok_or_note(promise_note)

    bullets = "\n".join(f'  - "{p}"' for p in claims)
    if narrow_only:
        reason = (
            f"⚠️  Claim-check enforcer (CLAIM_CHECK_EVIDENCE={evidence}) — the claim speaks "
            f"for the whole (all / every / entire / full suite), but every passing "
            f"verification run recorded in the last {CLAIM_CHECK_FRESH_MIN}min was narrowed "
            f"to a subset of the tests (a selector such as -k, -m, file.py::test, "
            f"--deselect, --ignore, -run or -t).\n"
            f"Matched phrases:\n{bullets}\n\n"
            f"Before stopping this turn, either run the verification without the selector "
            f"and report its actual result, or narrow the claim to what the run covered.\n"
            + ("A matching log_claim.py entry is also required (both mode).\n"
               if evidence == "both" and not log_ok else "")
            + f"\nOverride: CLAIM_CHECK_ENFORCE_MODE=warn or =off"
        ) + promise_tail
        if mode == "warn":
            emit_warn(reason)
        emit_block(reason)
    if evidence != "log" and not run_ok:
        allow = ", ".join(" ".join(p) for p in _verify_prefixes()) or "(empty allowlist)"
        reason = (
            f"⚠️  Claim-check enforcer (CLAIM_CHECK_EVIDENCE={evidence}) — done-claim "
            f"detected, but the transcript holds no passing verification run from this "
            f"session in the last {CLAIM_CHECK_FRESH_MIN}min.\n"
            f"Matched phrases:\n{bullets}\n\n"
            f"A run counts only if the harness recorded it: a foreground Bash call that "
            f"finished with a non-error result, whose command line is an allowlisted "
            f"verification ({allow}) in the accepted shape: optionally "
            f"`set -o pipefail;` first, `cd DIR &&`, VAR=value; then the command and its "
            f"arguments; `| tail/head/grep/cat` only after pipefail; `&& more` after. "
            f"No `;`, `||`, `&`, `$`, `#`, newlines, or flags like --version/--co/--exit-zero.\n"
            f"A log_claim.py entry alone does not satisfy this mode.\n"
            f"Before stopping this turn, run the verification THIS claim rests on and "
            f"report its actual result, or narrow the claim to what you verified.\n"
            + ("A matching log_claim.py entry is also required (both mode).\n"
               if evidence == "both" and not log_ok else "")
            + f"\nOverride: CLAIM_CHECK_ENFORCE_MODE=warn or =off"
        ) + promise_tail
        if mode == "warn":
            emit_warn(reason)
        emit_block(reason)

    reason = (
        f"⚠️  Claim-check enforcer — done-claim detected without a fresh verification "
        f"log entry satisfying the applicable correspondence or fallback rule.\n"
        f"Matched phrases:\n{bullets}\n\n"
        f"New-format entries must be within the {CLAIM_CHECK_FRESH_MIN}min freshness window "
        f"and match this session. Claims with subject tokens also require token overlap.\n"
        f"Subjectless claims require only same-session freshness. Legacy-only logs use "
        f"freshness alone until a binding-schema entry exists.\n"
        f"Before stopping this turn:\n"
        f"  1. Actually run the verification for THIS claim — the test, the end-to-end\n"
        f"     check, or a first-hand read of the artifact you're claiming about.\n"
        f"  2. Only if it genuinely passed, record the evidence for this specific claim.\n"
        f"These checks do not establish that verification occurred.\n\n"
        f"Override: CLAIM_CHECK_ENFORCE_MODE=warn or =off"
    ) + promise_tail

    if mode == "warn":
        emit_warn(reason)
    emit_block(reason)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Default (log) evidence: an unexpected error must NEVER break the operator's turn.
        # In tool/both mode the operator asked for a stricter gate, so an error FAILS
        # CLOSED instead (warn in warn mode, block in block mode) — a crash must not be a
        # way to clear a done-claim.
        _ev = _evidence_mode()
        _md = os.environ.get("CLAIM_CHECK_ENFORCE_MODE", DEFAULT_MODE).lower()
        if _ev == "log" or _md == "off":
            emit_ok()
        _reason = (f"⚠️  Claim-check enforcer (CLAIM_CHECK_EVIDENCE={_ev}) hit an internal "
                   f"error and could not confirm a recorded verification run; failing "
                   f"closed.\nOverride: CLAIM_CHECK_ENFORCE_MODE=warn or =off")
        if _md == "warn":
            emit_warn(_reason)
        emit_block(_reason)
