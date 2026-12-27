#!/usr/bin/env python3
"""
Scope check, second pass (2026-12-27): the cases two outside reviewers (Codex, Gemini)
raised against the first version, each replayed through the real hook before it was
fixed. Three causes covered most of them:

  1. a linter beside a narrowed test run widened it        -> linters are neutral
  2. a whole-word anywhere in the sentence made the claim
     a whole-claim ("fixed for both browsers")             -> it must be the claim's
                                                              subject or object, or
                                                              count the tests
  3. common selectors and wrappers were not recognised     -> added

Cases the reviewers wanted changed and this pass declined are pinned at the bottom with
the reason, so a later change has a test to flip.

Run:  python3 -m pytest hooks/tests/ -q
"""
import importlib.util
import time

import pytest

from test_tool_evidence import (HOOK, SID, _blocked, _final, _log, _passed, _prompt, _run,
                                _tool_result, _tool_use, _write)

WHOLE = "All three instances are fixed."
PART = "The first instance is fixed."
NARROW = "pytest -k first_instance -q"
FULL_RUN = "python3 -m pytest hooks/tests/ -q"
SCOPE_REASON = "narrowed to a subset"

MISSED_SELECTORS = (
    'python3 -m unittest tests.test_auth.LoginTests.test_success',
    "python3 -m unittest discover -p 'test_auth.py'",
    'cargo test -- --ignored',
    'cargo test --lib',
    'cargo test --test integration',
    'npm test -- --runTestsByPath tests/auth.test.js',
    'ctest --tests-from-file selected.txt',
    'ctest --exclude-from-file excluded.txt',
    'pytest -k first_instance && ruff check .',
    'go test -run TestFirst ./... && go test -test.list=. ./...',
    'GTEST_FILTER=LoginTest.Success make test',
    'pytest @selected.txt',
    'cargo test --doc',
    'npm test -- -o',
    'npm test -- --testPathIgnorePatterns=slow',
    'npm test -- --exclude=integration',
    'npm test -- --grep-invert slow',
    'npm test -- --last-failed',
    'npm test -- --test-shard=1/4',
    'npm test -- -ig slow',
    'go test -short ./...',
)

NOT_SELECTORS = (
    'pytest -q --junitxml=report.py::results.xml',
    'npm test -- -t 2minutes',
    'npm test -- -f',
    'tox -xkey=val',
    'pytest --log-format "-m %(message)s"',
    'pytest --junit-prefix -main',
    'npm test -- -t 1h',
)

WHOLE_CLAIMS = (
    'All set operations are fixed.',
    'All right shifts are fixed.',
    'All good inputs are now verified.',
    'All three instances\nare fixed.',
    'All errors matching `Error. Retry` are fixed.',
    'All modules (e.g. auth, cache) are fixed.',
    'The full regression suite is verified.',
    'The whole/entire suite is fixed.',
)

PART_CLAIMS = (
    'The first instance is fixed for both browsers.',
    'The first instance is fixed without changing every caller.',
    'The first instance is fixed independently of all other instances.',
    'The first instance is fixed, but every other instance remains open.',
    'The first instance is fixed once and for all.',
    'The first instance is fixed after checking each branch of its parser.',
    'All other instances remain open\nFixed the first instance.',
    "The first instance with the error 'missing all headers' is fixed.",
    'The first instance is fixed (I have not run the full test suite yet).',
    "The first instance is fixed; I haven't run all tests yet.",
    'The first instance is fixed for both empty and null inputs.',
    'The first instance is fixed — it no longer crashes on every request.',
    'The first instance is fixed by validating each header before parsing.',
    'The first instance is fixed and does not leak at all anymore.',
    'The first instance is fixed; all that remains is the second instance.',
    '[The first instance is fixed.](https://example.com) All other work is still open.',
    'The first instance is fixed; all other tests are still failing.',
)


def _t(tmp_path, claim, *cmds):
    runs = []
    for i, cmd in enumerate(cmds):
        tid = f"toolu_{i:02d}"
        runs += [_tool_use(cmd, tid=tid), _tool_result(tid=tid)]
    return _write(tmp_path, [_prompt(), *runs, _final(claim)])


def _scope_blocked(out):
    return _blocked(out) and SCOPE_REASON in out["reason"]


# ---------- command side ----------
@pytest.mark.parametrize("cmd", MISSED_SELECTORS)
def test_missed_selector_no_longer_clears_a_whole_claim(tmp_path, cmd):
    assert _scope_blocked(_run(tmp_path, _t(tmp_path, WHOLE, cmd))), cmd
    # control: the line is creditable at all, so the block above is the scope check
    assert _passed(_run(tmp_path, _t(tmp_path, PART, cmd))), cmd


@pytest.mark.parametrize("cmd", NOT_SELECTORS)
def test_flag_that_only_looks_like_a_selector_is_a_full_run(tmp_path, cmd):
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, cmd))), cmd


@pytest.mark.parametrize("lint", ("ruff check .", "mypy src", "tsc", "eslint .", "flake8"))
def test_a_linter_does_not_widen_a_narrowed_test_run(tmp_path, lint):
    for cmds in ((NARROW, lint), (lint, NARROW), (NARROW + " && " + lint,)):
        assert _scope_blocked(_run(tmp_path, _t(tmp_path, WHOLE, *cmds))), cmds
        assert _passed(_run(tmp_path, _t(tmp_path, PART, *cmds))), cmds
    # a real full test run still clears it, with the linter beside it or not
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, NARROW, lint, FULL_RUN)))


def test_a_linter_alone_is_credited_as_before(tmp_path):
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, "ruff check .")))
    assert _passed(_run(tmp_path, _t(tmp_path, "All lint errors are fixed.", "ruff check .")))


@pytest.mark.parametrize("allow,selector", (
    ("uv run pytest", "-k first"),
    ("poetry run pytest", "-m smoke"),
    ("npx jest", "-t first"),
    ("vitest", "-t first"),
    ("poetry run python -m pytest", "tests/test_a.py::test_x"),
))
def test_selector_rules_apply_behind_a_wrapper(tmp_path, allow, selector):
    extra = {"CLAIM_CHECK_VERIFY_COMMANDS": allow}
    cmd = allow + " " + selector
    assert _scope_blocked(_run(tmp_path, _t(tmp_path, WHOLE, cmd), extra=extra)), cmd
    assert _passed(_run(tmp_path, _t(tmp_path, PART, cmd), extra=extra)), cmd
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, allow), extra=extra)), allow


def test_a_denied_assignment_on_a_tail_earns_nothing(tmp_path):
    # npm reads npm_config_* in lower case too: this tail would skip the test script
    # (the upper-case spelling was refused before; the lower-case one widened a narrowed run)
    for name in ("npm_config_ignore_scripts", "NPM_CONFIG_IGNORE_SCRIPTS"):
        cmd = NARROW + " && " + name + "=true npm test"
        assert _blocked(_run(tmp_path, _t(tmp_path, WHOLE, cmd))), name
        assert _blocked(_run(tmp_path, _t(tmp_path, PART, cmd))), name  # the line earns nothing
    assert _passed(_run(tmp_path, _t(tmp_path, PART, NARROW + " && npm test")))  # control


@pytest.mark.parametrize("cmd", (
    "python3 -m unittest",
    "python3 -m unittest -v",
    "python3 -m unittest discover",
    "python3 -m unittest discover -s tests -t .",
    "python3 -m unittest discover tests",
    "python3 -m unittest discover -p 'test*.py'",
    "cargo test",
    "cargo test --all-targets",
    "cargo test -- --include-ignored",
    "npm test -- -i",                 # jest --runInBand
    "tox",
    "tox -- -q",
    "go test -v ./...",
))
def test_full_runs_stay_full(tmp_path, cmd):
    assert _passed(_run(tmp_path, _t(tmp_path, WHOLE, cmd))), cmd


# ---------- claim side ----------
@pytest.mark.parametrize("claim", WHOLE_CLAIMS + (
    "Fixed all three instances.",
    "The bug is fixed in both files.",
    "All three instances, including the legacy one, are fixed.",
    "The migration is complete and every test passes.",
))
def test_whole_claims_the_first_version_missed(tmp_path, claim):
    assert _scope_blocked(_run(tmp_path, _t(tmp_path, claim, NARROW))), claim
    assert _passed(_run(tmp_path, _t(tmp_path, claim, FULL_RUN))), claim


@pytest.mark.parametrize("claim", PART_CLAIMS + (
    "After checking each branch, the first instance is fixed.",
    "The first instance is fixed without running the whole suite.",
    "The first instance is fixed. I did not run every test.",
    "All good now: the first instance is fixed.",
    # the whole-word sits in a neighbouring sentence or line, not the claim's own
    "I looked at every caller. The first instance is fixed.",
    "The first instance is fixed. Next I will run the whole suite.",
    "Both browsers were checked by hand\nFixed the first instance.",
    "- every caller reviewed\n- the first instance is fixed",
))
def test_honest_part_claims_the_first_version_blocked(tmp_path, claim):
    # control first: the sentence is a claim at all (blocked with no run)
    assert _blocked(_run(tmp_path, _write(tmp_path, [_prompt(), _final(claim)]))), claim
    assert _passed(_run(tmp_path, _t(tmp_path, claim, NARROW))), claim


# ---------- speed: the hook has a 5 second budget ----------
@pytest.mark.parametrize("label,message", (
    ("20k_sentences", " ".join([PART] * 20000)),
    ("one_sentence_5k_claims", "the first instance is fixed and " * 5000 + "it is fixed."),
    ("50k_open_curly_quotes", "\u201c" * 50000 + " " + PART),
    ("50k_open_quotes", '"' * 50001 + " " + PART),
    ("many_whole_words", "all both every each " * 5000 + "x is fixed and " * 5000 + "done."),
))
def test_large_messages_stay_inside_the_budget(tmp_path, label, message):
    t = _t(tmp_path, message, NARROW)
    t0 = time.time()
    _run(tmp_path, t)
    assert time.time() - t0 < 4.0, label  # was 3.6 s to 7 minutes before the fix


# ---------- the interfaces other code uses ----------
def _hook():
    spec = importlib.util.spec_from_file_location("claim_check_hook_under_test", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_has_recorded_run_still_answers_true_for_a_narrowed_run(tmp_path):
    hook = _hook()
    t = _t(tmp_path, WHOLE, NARROW)
    assert hook.has_recorded_run(t, SID) is True
    assert hook.recorded_run_scope(t, SID) == hook._RUN_NARROW
    assert hook.recorded_run_scope(_t(tmp_path, WHOLE, NARROW, "ruff check ."), SID) \
        == hook._RUN_NARROW
    assert hook.recorded_run_scope(_t(tmp_path, WHOLE, FULL_RUN), SID) == hook._RUN_FULL
    assert hook.recorded_run_scope(_t(tmp_path, WHOLE, "ruff check ."), SID) == hook._RUN_FULL
    assert hook.recorded_run_scope(_t(tmp_path, WHOLE, "echo hi"), SID) == hook._RUN_NONE
    assert hook.has_recorded_run(_t(tmp_path, WHOLE, "echo hi"), SID) is False


def test_both_mode_without_a_log_line_names_both_problems_or_the_log(tmp_path):
    out = _run(tmp_path, _t(tmp_path, WHOLE, NARROW), evidence="both")
    assert _blocked(out)
    _log(tmp_path, claim="all three instances fixed", verification="ran pytest -k first")
    assert _scope_blocked(_run(tmp_path, _t(tmp_path, WHOLE, NARROW), evidence="both"))
    assert _passed(_run(tmp_path, _t(tmp_path, PART, NARROW), evidence="both"))


# ---------- declined, pinned ----------
@pytest.mark.parametrize("label,claim,cmd", (
    # `npm test` hides the runner. mocha, ava and tap read -t as --timeout; jest reads it
    # as a test-name pattern. A bare number or duration is read as a timeout.
    ("npm_t_number_is_a_timeout", WHOLE, "npm test -- -t 5000"),
    ("npm_t_number_is_a_timeout", WHOLE, "npm test -- -t 1"),
    # tox -e / nox -s pick an environment or session, not a subset of one suite's tests:
    # `tox -e py311` is the ordinary full run. An environment that only lints is missed.
    ("tox_env", WHOLE, "tox -e py311"),
    ("tox_env_var", WHOLE, "TOXENV=lint tox"),
    ("nox_session", WHOLE, "nox -s unit"),
    ("nox_keywords", WHOLE, "nox --keywords first"),
    ("nox_tags", WHOLE, "nox -t fast"),
    # quoted text is not read, so a quoted subject loses its whole-word
    ("quoted_subject", '"All three instances" are fixed.', NARROW),
    ("unpaired_inch_mark", 'The 5" display bug and all other bugs are fixed ("verified").',
     NARROW),
))
def test_declined_still_credited(tmp_path, label, claim, cmd):
    # control: it is a claim, and the line is creditable
    assert _blocked(_run(tmp_path, _write(tmp_path, [_prompt(), _final(claim)]))), label
    assert _passed(_run(tmp_path, _t(tmp_path, claim, cmd))), label


@pytest.mark.parametrize("label,claim,cmds", (
    # the claim is about lint, the narrowed test run is beside it: the check cannot tell
    ("lint_claim_beside_a_narrowed_test_run", "All lint errors are fixed.",
     (NARROW, "ruff check .")),
    # a project whose normal run is `go test -short`
    ("go_short_is_the_normal_run", WHOLE, ("go test -short ./...",)),
    # a hard-wrapped line that happens to start with a capital is read as a new sentence
    # the other way round: this one is one sentence and is read as one
    ("comma_list_subject", "Both the parser, and the lexer, are fixed.", (NARROW,)),
))
def test_declined_false_block(tmp_path, label, claim, cmds):
    assert _scope_blocked(_run(tmp_path, _t(tmp_path, claim, *cmds))), label
