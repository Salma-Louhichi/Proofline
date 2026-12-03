from __future__ import annotations

from pathlib import Path

import pytest

from proofline.runner.junit import MAX_TEXT_CHARS, JUnitError, parse_junit_file, parse_junit_xml
from proofline.runner.models import Outcome, RunSummary

SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="4">
  <testcase classname="test_cart" name="test_ok" time="0.12"/>
  <testcase classname="test_cart" name="test_total" time="0.30">
    <failure message="assert 3450 == 6900">long traceback</failure>
  </testcase>
  <testcase classname="test_orders" name="test_setup" time="bad">
    <error message="fixture 'x' not found">E   fixture</error>
  </testcase>
  <testcase classname="" name="test_skip"><skipped message="not ready"/></testcase>
</testsuite></testsuites>"""


def test_parses_every_outcome() -> None:
    cases = parse_junit_xml(SAMPLE)
    assert [c.outcome for c in cases] == [
        Outcome.PASSED, Outcome.FAILED, Outcome.ERROR, Outcome.SKIPPED,
    ]  # fmt: skip
    assert cases[1].node_id == "test_cart::test_total"
    assert cases[1].message == "assert 3450 == 6900"
    assert cases[1].details == "long traceback"
    assert cases[2].duration_s == 0.0  # unparseable time
    assert cases[3].node_id == "test_skip"


def test_summary_counts() -> None:
    summary = RunSummary.of(parse_junit_xml(SAMPLE), 1.5)
    assert (summary.total, summary.passed, summary.failed, summary.errors, summary.skipped) == (
        4, 1, 1, 1, 1,
    )  # fmt: skip


def test_long_text_is_truncated() -> None:
    body = "x" * 10_000
    xml = f'<testsuite><testcase name="t"><failure message="m">{body}</failure></testcase>'
    xml += "</testsuite>"
    details = parse_junit_xml(xml)[0].details
    assert details is not None
    assert len(details) < MAX_TEXT_CHARS + 50
    assert details.endswith("[truncated]")


def test_malformed_xml_is_rejected() -> None:
    with pytest.raises(JUnitError, match="not valid XML"):
        parse_junit_xml("<testsuite><testcase")


def test_entity_expansion_attack_is_refused() -> None:
    bomb = """<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;">]>
<testsuite><testcase name="&lol2;"/></testsuite>"""
    with pytest.raises(JUnitError):
        parse_junit_xml(bomb)


def test_oversized_report_is_refused() -> None:
    with pytest.raises(JUnitError, match="20 MB"):
        parse_junit_xml("x" * (20 * 1024 * 1024 + 1))


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(JUnitError, match="not found"):
        parse_junit_file(tmp_path / "junit.xml")


def test_reads_file(tmp_path: Path) -> None:
    path = tmp_path / "junit.xml"
    path.write_text(SAMPLE)
    assert len(parse_junit_file(path)) == 4


def test_pytest_node_handles_test_classes() -> None:
    from proofline.runner.models import CaseResult, Outcome, is_safe_node

    case = CaseResult(
        node_id="x", name="test_place_order[chromium]", classname="us09_ui.test_us09_ui.TestUS09",
        outcome=Outcome.FAILED,
    )  # fmt: skip
    assert case.pytest_node == "us09_ui/test_us09_ui.py::TestUS09::test_place_order[chromium]"
    assert is_safe_node(case.pytest_node)
    plain = CaseResult(
        node_id="y", name="test_a", classname="us08.test_cart", outcome=Outcome.PASSED
    )
    assert plain.pytest_node == "us08/test_cart.py::test_a"
    assert not is_safe_node("us08/test_cart.py::Evil::test_a")
