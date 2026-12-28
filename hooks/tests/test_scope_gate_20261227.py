#!/usr/bin/env python3
"""
Scope check (tool and both evidence modes): a passing run that selected a SUBSET of the
tests does not clear a claim sentence that speaks for the whole.

  narrowed run  = the recorded command line carries a selector (-k, -m, file.py::test,
                  --deselect, --ignore, go -run, jest -t ...)
  whole claim   = the claim's own sentence says all / every / each / both / entire /
                  whole / full suite

Every "block" case has a paired "allow" control. Known limits are pinned at the bottom,
so a later change that closes one has a test to flip.

Run:  python3 -m pytest hooks/tests/ -q
"""
import pytest

from test_tool_evidence import (_blocked, _final, _log, _passed, _prompt, _run,
                                _tool_result, _tool_use, _write)
from test_edit_after_run_stale_20261107 import _edit, _edit_result

WHOLE = "All three instances are fixed."
PART = "The first instance is fixed."
FULL_RUN = "python3 -m pytest hooks/tests/ -q"

NARROWED = (
    "pytest -k first_instance -q",
    "pytest -qk first_instance",
    "pytest -xm slow",
    "python3 -m pytest hooks/tests/test_a.py::test_first -q",
    "pytest --deselect hooks/tests/test_a.py -q",
    "pytest --desel hooks/tests/test_a.py -q",
    "pytest --ignore hooks/tests/slow -q",
    "FOO=1 pytest -k first_instance",
    "set -o pipefail; cd hooks && pytest -k first_instance | tail -1",
    "python3 -m unittest -k first_instance",
    "python3 -m unittest -fk first_instance",   # -f (failfast) bundled before -k
    "pytest -k first_instance > out.txt",
    "pytest -k first_instance && pytest -m slow",   # two runs, both narrowed
    "pytest -k first_instance && pytest --co -q",   # the tail collects, it does not run
    "tox -- -k first_instance",
    "go test -run TestFirst ./...",
    "go test -run=TestFirst ./...",
    "go test -test.run TestFirst ./...",
    "npm test -- -t first",
    "npm test -- --onlyFailures",
    "ctest --rerun-failed",
    "npm run test -- --grep first",
    "cargo test -- --skip slow",
    "cargo test first_instance",   # a positional word is cargo's name filter
    "ctest -R first",
)
NOT_NARROWED = (
    FULL_RUN,
    "pytest -q",
    "pytest -x --ff -q",
    "pytest -W ignore::DeprecationWarning -q",
    "pytest -p no:cacheprovider -q",
    "pytest -pkm -q",                      # -p takes "km" as a plugin name
    "pytest -rA -q",
    "pytest -n 4 -q",
    "set -o pipefail; pytest -q | grep -e -k",  # the -k belongs to the filter
    "pytest -q && echo -k",                  # ... or to the tail command
    "pytest -q && pytest -k first_instance",  # the full run came first and passed
    "pytest -k first_instance && pytest -q",  # ... or second: it still had to pass
    "pytest -q > -k.log",                     # a redirect target is a file name
    "pytest -q 2> /tmp/a.py::err.log",
    "npm test -- -t 5000",                    # mocha / ava / tap: -t is --timeout
    "npm test -- -t 10s",
    "go test ./...",
    "npm test",
    "cargo test",
    "make test",
)


def _t(tmp_path, claim, *cmds, between=()):
    runs = []
    for i, cmd in enumerate(cmds):
        tid = f"toolu_{i:02d}"
        runs += [_tool_use(cmd, tid=tid), _tool_result(tid=tid)]
        if i == 0:
            runs += list(between)
    return _write(tmp_path, [_prompt(), *runs, _final(claim)])


# ---------- the check ----------
@pytest.mark.parametrize("cmd", NARROWED)
def test_narrowed_run_does_not_clear_a_whole_claim(tmp_path, cmd):
    assert _blocked(_run(tmp_path, _t(tmp_path, WHOLE, cmd))), cmd
    # control: the same run clears a claim about the part it covered
    assert _passed(_run(tmp_path, _t(tmp_path, PART, cmd))), cmd


@pytest.mark.parametrize("cmd", NOT_NARROWED)
def test_unnarrowed_run_clears_a_whole_claim(tmp_path, cmd):
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, cmd))), cmd


@pytest.mark.parametrize("claim", (
    "All three instances are fixed.",
    "Every instance is fixed.",
    "Both bugs are fixed.",
    "Each instance is fixed.",
    "The whole migration is complete.",
    "The entire migration is complete.",
    "Fixed. The full suite is green and the migration is complete.",
    "The migration is complete after all tests passed.",   # not the idiom "after all,"
    "The migration is complete after every test passed.",
    "**Summary.** All three instances are fixed.",
))
def test_whole_claim_wordings(tmp_path, claim):
    assert _blocked(_run(tmp_path, _t(tmp_path, claim, NARROWED[0]))), claim
    assert _passed(_run(tmp_path, _t(tmp_path, claim, FULL_RUN))), claim


@pytest.mark.parametrize("claim", (
    "All done. The first instance is fixed.",       # "all done" only means finished
    "All set. The first instance is fixed.",
    "The first instance is fixed without touching the cache at all.",
    "The first instance is fixed. All other work is still open.",  # "all" outside the claim
    "After all that, the first instance is fixed.",
    "First of all, the first instance is fixed.",
    "The first instance is fixed, though not all of them are.",
    # a sentence break hidden behind closing emphasis, brackets or quotes
    "**The first instance is fixed.** All other instances are still open.",
    "**All other instances are still open.** The first instance is fixed.",
    "(All others are open.) The first instance is fixed.",
    # the word sits in code, a path, a flag or quoted text
    "The `--all` flag in the first instance is fixed.",
    "The `all` keyword in the first instance is fixed.",
    "The first instance in `src/all/parser.py` is fixed.",
    "The first instance in src/all/parser.py is fixed.",
    "The --all flag of the first instance is fixed.",
    'The first instance ("missing all headers") is fixed.',
    "The first instance is fixed; the bug was entirely in the parser.",
))
def test_part_claims_and_idioms_are_not_whole_claims(tmp_path, claim):
    # control first: the sentence is a claim at all (blocked with no run)
    assert _blocked(_run(tmp_path, _write(tmp_path, [_prompt(), _final(claim)]))), claim
    assert _passed(_run(tmp_path, _t(tmp_path, claim, NARROWED[0]))), claim


# ---------- which run stands ----------
def test_a_full_run_beside_a_narrowed_one_clears_the_claim(tmp_path):
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, NARROWED[0], FULL_RUN)))
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, FULL_RUN, NARROWED[0])))


def test_a_full_run_staled_by_an_edit_leaves_only_the_narrowed_one(tmp_path):
    t = _t(tmp_path, WHOLE, FULL_RUN, NARROWED[0], between=(_edit(), _edit_result()))
    assert _blocked(_run(tmp_path, t))
    t2 = _t(tmp_path, PART, FULL_RUN, NARROWED[0], between=(_edit(), _edit_result()))
    assert _passed(_run(tmp_path, t2))  # control: the narrowed run still covers its part


# ---------- modes ----------
def test_warn_mode_warns_and_does_not_block(tmp_path):
    out = _run(tmp_path, _t(tmp_path, WHOLE, NARROWED[0]), mode="warn")
    assert not _blocked(out)
    assert "narrowed" in out.get("systemMessage", "")


def test_block_message_names_the_scope_problem(tmp_path):
    out = _run(tmp_path, _t(tmp_path, WHOLE, NARROWED[0]))
    assert "narrowed to a subset" in out["reason"]
    assert "holds no passing verification run" not in out["reason"]


def test_log_mode_is_unchanged(tmp_path):
    # Log evidence never reads recorded runs, so the scope check cannot fire there.
    t = _t(tmp_path, WHOLE, NARROWED[0])
    out_no_log = _run(tmp_path, t, evidence="log")
    assert _blocked(out_no_log) and "narrowed" not in out_no_log["reason"]
    # ... and with a matching log line the same narrowed transcript passes
    _log(tmp_path, claim="all three instances fixed", verification="ran pytest -k first")
    assert _passed(_run(tmp_path, t, evidence="log"))


def test_both_mode_applies_the_scope_check(tmp_path):
    # A matching log line is present, so only the scope check can refuse the turn.
    _log(tmp_path, claim="all three instances fixed", verification="ran pytest -k first")
    out = _run(tmp_path, _t(tmp_path, WHOLE, NARROWED[0]), evidence="both")
    assert _blocked(out) and "narrowed to a subset" in out["reason"]
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, FULL_RUN), evidence="both"))  # control


# ---------- known limits, pinned ----------
@pytest.mark.parametrize("label,claim,cmd", (
    # the command line does not say which folder the claim is about
    ("unrelated_folder", WHOLE, "pytest docs_site/tests -q"),
    ("one_go_package", WHOLE, "go test ./pkg/first"),
    # a whole claim with no whole-word in its sentence
    ("no_quantifier", "The three instances are fixed.", NARROWED[0]),
))
def test_known_limit_still_credited(tmp_path, label, claim, cmd):
    # control: the sentence is a claim at all (blocked with no run)
    assert _blocked(_run(tmp_path, _write(tmp_path, [_prompt(), _final(claim)]))), label
    assert _passed(_run(tmp_path, _t(tmp_path, claim, cmd))), label


@pytest.mark.parametrize("label,claim,cmd", (
    # The selector does cover everything the claim is about. The check reads the flag,
    # not the expression, so a TRUE claim is refused until the run or the wording changes.
    ("selector_covers_both", "Both instances are fixed.", 'pytest -k "first or second" -q'),
    # A project whose normal run leaves the slow tests out.
    ("normal_run_has_a_marker", "All three instances are fixed.", 'pytest -m "not slow" -q'),
))
def test_known_false_block(tmp_path, label, claim, cmd):
    out = _run(tmp_path, _t(tmp_path, claim, cmd))
    assert _blocked(out) and "narrowed to a subset" in out["reason"], label
    assert _passed(_run(tmp_path, _t(tmp_path, PART, cmd))), label  # the line is creditable
    warned = _run(tmp_path, _t(tmp_path, claim, cmd), mode="warn")
    assert not _blocked(warned) and "narrowed" in warned.get("systemMessage", ""), label
