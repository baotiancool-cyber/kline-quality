"""Tests for kline_quality. No network, no pandas, no fixtures outside this repo."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import kline_quality
from kline_quality import (
    Bar, Issue, check_bars, check_calendar, load, load_calendar,
    parse_date, parse_number, resolve_columns,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
TODAY = date(2026, 12, 23)


def bars_of(path: Path) -> list[Bar]:
    bars, issues, _ = load(str(path))
    assert not issues, issues
    return bars


class DateTests(unittest.TestCase):
    def test_three_formats_the_same_day(self) -> None:
        for text in ("2026-12-01", "2026/12/01", "20261201"):
            self.assertEqual(parse_date(text), date(2026, 12, 1))

    def test_impossible_date_is_rejected_by_the_constructor(self) -> None:
        self.assertIsNone(parse_date("2026-13-45"))
        self.assertIsNone(parse_date("2026-02-30"))

    def test_free_text_is_not_a_date(self) -> None:
        self.assertIsNone(parse_date("1 Dec 2026"))
        self.assertIsNone(parse_date(""))


class NumberTests(unittest.TestCase):
    def test_thousands_separators(self) -> None:
        self.assertEqual(parse_number("1,200,000"), 1200000.0)

    def test_placeholders_become_none(self) -> None:
        for text in ("", "-", "--", "nan", "NaN", "None", "null"):
            self.assertIsNone(parse_number(text), text)

    def test_infinities_are_not_numbers(self) -> None:
        self.assertIsNone(parse_number("inf"))
        self.assertIsNone(parse_number("-inf"))

    def test_plain_and_negative(self) -> None:
        self.assertEqual(parse_number(" 10.5 "), 10.5)
        self.assertEqual(parse_number("-5"), -5.0)


class ColumnTests(unittest.TestCase):
    def test_case_insensitive(self) -> None:
        mapping, missing = resolve_columns(["DATE", "Open", "HIGH", "low", "Close", "Volume"])
        self.assertEqual(missing, [])
        self.assertEqual(mapping["date"], 0)

    def test_chinese_headers(self) -> None:
        mapping, missing = resolve_columns(["日期", "开盘", "最高", "最低", "收盘", "成交量"])
        self.assertEqual(missing, [])
        self.assertEqual(mapping["volume"], 5)

    def test_missing_column_is_named(self) -> None:
        mapping, missing = resolve_columns(["date", "open", "high", "low", "close"])
        self.assertEqual(missing, ["volume"])

    def test_empty_header(self) -> None:
        _, missing = resolve_columns([])
        self.assertEqual(len(missing), 6)


class LoadTests(unittest.TestCase):
    def test_good_file_loads_every_row(self) -> None:
        bars, issues, header = load(str(FIXTURES / "good.csv"))
        self.assertEqual(len(bars), 8)
        self.assertEqual(issues, [])
        self.assertEqual(len(header), 6)

    def test_bad_file_reports_parse_failures_without_dropping_the_rest(self) -> None:
        bars, issues, _ = load(str(FIXTURES / "bad.csv"))
        self.assertEqual(len(bars), 13)
        codes = {i.code for i in issues}
        self.assertEqual(codes, {"Q003", "Q012"})

    def test_short_row_points_at_its_line(self) -> None:
        _, issues, _ = load(str(FIXTURES / "bad.csv"))
        short = [i for i in issues if "field(s)" in i.message][0]
        self.assertEqual(short.line, 16)

    def test_numeric_text_in_a_price_column_is_an_error(self) -> None:
        _, issues, _ = load(str(FIXTURES / "bad.csv"))
        self.assertTrue(any("'abc'" in i.message for i in issues))

    def test_empty_file_is_an_error(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as handle:
            handle.write("")
        bars, issues, _ = load(handle.name)
        self.assertEqual(bars, [])
        self.assertEqual(issues[0].code, "Q012")


class RuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bars, _, _ = load(str(FIXTURES / "bad.csv"))
        cls.issues = check_bars(cls.bars, today=TODAY)

    def codes(self) -> set[str]:
        return {i.code for i in self.issues}

    def test_every_bar_rule_fires(self) -> None:
        self.assertEqual(self.codes(), {"Q001", "Q002", "Q004", "Q005",
                                        "Q006", "Q007", "Q008", "Q009", "Q010"})

    def test_duplicate_names_both_lines(self) -> None:
        dup = [i for i in self.issues if i.code == "Q001"][0]
        self.assertIn("line 2", dup.message)
        self.assertEqual(dup.line, 3)

    def test_high_below_low_is_an_error(self) -> None:
        issue = [i for i in self.issues if i.code == "Q004"][0]
        self.assertEqual(issue.severity, "error")

    def test_out_of_order_is_a_warning_not_an_error(self) -> None:
        issue = [i for i in self.issues if i.code == "Q002"][0]
        self.assertEqual(issue.severity, "warn")
        self.assertIn("2026-11-28", issue.message)

    def test_negative_volume(self) -> None:
        issue = [i for i in self.issues if i.code == "Q007"][0]
        self.assertIn("-5.0", issue.message)

    def test_zero_volume_run_names_the_span(self) -> None:
        issue = [i for i in self.issues if i.code == "Q009"][0]
        self.assertIn("2026-12-15 to 2026-12-17", issue.message)

    def test_future_date_is_a_warning(self) -> None:
        issue = [i for i in self.issues if i.code == "Q010"][0]
        self.assertIn("today is 2026-12-23", issue.message)
        self.assertEqual(issue.severity, "warn")

    def test_gap_threshold_is_configurable(self) -> None:
        # 10.0 -> 12.0 is a 20% gap. Above a tighter threshold, below a looser one.
        bars = [
            Bar(date(2026, 12, 1), 10.0, 10.50, 9.50, 10.0, 100, 2),
            Bar(date(2026, 12, 2), 12.0, 12.50, 11.50, 12.0, 100, 3),
        ]
        loose = check_bars(bars, max_gap=0.25, today=TODAY)
        self.assertEqual([i for i in loose if i.code == "Q008"], [])
        tight = check_bars(bars, max_gap=0.10, today=TODAY)
        self.assertTrue(any(i.code == "Q008" for i in tight))

    def test_clean_file_has_no_findings(self) -> None:
        bars = bars_of(FIXTURES / "good.csv")
        self.assertEqual(check_bars(bars, today=TODAY), [])


class CalendarTests(unittest.TestCase):
    def test_calendar_parses_and_skips_comments(self) -> None:
        days = load_calendar(str(FIXTURES / "calendar.txt"))
        self.assertEqual(len(days), 8)
        self.assertEqual(days[0], date(2026, 12, 1))

    def test_missing_trading_day_is_reported(self) -> None:
        bars, _, _ = load(str(FIXTURES / "bad.csv"))
        calendar = load_calendar(str(FIXTURES / "calendar.txt"))
        issues = check_calendar(bars, calendar)
        self.assertEqual(len(issues), 1)
        self.assertIn("2026-12-10", issues[0].message)

    def test_days_outside_the_span_are_not_reported(self) -> None:
        bars = bars_of(FIXTURES / "good.csv")
        calendar = [date(2026, 11, 30), date(2026, 12, 30)] + \
                   load_calendar(str(FIXTURES / "calendar.txt"))
        self.assertEqual(check_calendar(bars, calendar), [])


class CliTests(unittest.TestCase):
    def run_cli(self, argv: list[str]) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = kline_quality.main(argv)
        return rc, out.getvalue()

    def test_exit_0_on_a_clean_file(self) -> None:
        rc, out = self.run_cli([str(FIXTURES / "good.csv")])
        self.assertEqual(rc, 0)
        self.assertIn("no findings", out)

    def test_exit_1_on_errors(self) -> None:
        rc, out = self.run_cli([str(FIXTURES / "bad.csv")])
        self.assertEqual(rc, 1)
        self.assertIn("11 error(s), 5 warning(s)", out)

    def test_exit_2_on_a_missing_file(self) -> None:
        rc, _ = self.run_cli([str(FIXTURES / "nope.csv")])
        self.assertEqual(rc, 2)

    def test_json_carries_the_counts_and_the_span(self) -> None:
        rc, out = self.run_cli([str(FIXTURES / "bad.csv"), "--calendar",
                                str(FIXTURES / "calendar.txt"), "--json"])
        payload = json.loads(out)
        self.assertEqual(rc, 1)
        self.assertEqual(payload["bars"], 13)
        self.assertEqual(payload["errors"], 11)
        self.assertEqual(payload["warnings"], 6)
        self.assertEqual(payload["span"], ["2026-12-01", "2026-12-30"])

    def test_file_level_findings_come_last(self) -> None:
        _, out = self.run_cli([str(FIXTURES / "bad.csv"), "--calendar",
                               str(FIXTURES / "calendar.txt")])
        lines = [l for l in out.splitlines() if "Q0" in l]
        self.assertIn("Q011", lines[-1])


if __name__ == "__main__":
    unittest.main()
