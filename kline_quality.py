#!/usr/bin/env python3
"""kline_quality — find the problems in a daily OHLCV file before your backtest does.

A backtest that produces an impossible Sharpe ratio is usually not a
discovery, it is a data bug: a duplicated bar that doubles a day's return, a
close outside its own high/low, a fortnight of zero volume where the vendor
wrote a placeholder, a calendar day silently missing so a two-day move is
read as one. None of these raise an exception in pandas. They just move the
answer.

This tool reads the file and says which rows are wrong and what the wrongness
does to whatever reads it next.

Standard library only.

Exit codes: 0 = no errors, 1 = at least one error, 2 = the file could not be
read or lacks a required column.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

# Columns are matched case-insensitively against these; the first name in
# each tuple is the canonical one. Chinese names are here because half the
# exports a user in Shanghai receives use them.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "日期", "day", "time", "datetime"),
    "open": ("open", "开盘", "开盘价"),
    "high": ("high", "最高", "最高价"),
    "low": ("low", "最低", "最低价"),
    "close": ("close", "收盘", "收盘价"),
    "volume": ("volume", "vol", "成交量", "量"),
}

DATE_PATTERNS = (
    re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"),
    re.compile(r"^(\d{4})/(\d{2})/(\d{2})$"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
)


@dataclass
class Bar:
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    line: int


@dataclass
class Issue:
    code: str
    severity: str      # "error" | "warn"
    line: int
    message: str

    def render(self) -> str:
        where = f"line {self.line}" if self.line else "file"
        return f"{where:>10}  {self.severity:<5}  {self.code}  {self.message}"


def parse_date(raw: str) -> date | None:
    text = raw.strip()
    for pattern in DATE_PATTERNS:
        m = pattern.match(text)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    return None


def parse_number(raw: str) -> float | None:
    text = raw.strip().replace(",", "").replace("_", "")
    if not text or text in ("-", "--", "nan", "NaN", "None", "null"):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):   # NaN / inf
        return None
    return value


def resolve_columns(fieldnames: list[str] | None) -> tuple[dict[str, int], list[str]]:
    """Map canonical name -> column index. Returns (mapping, missing)."""
    mapping: dict[str, int] = {}
    if not fieldnames:
        return mapping, list(COLUMN_ALIASES)
    lowered = [f.strip().lower() for f in fieldnames]
    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias.lower() in lowered:
                mapping[canonical] = lowered.index(alias.lower())
                break
    missing = [c for c in COLUMN_ALIASES if c not in mapping]
    return mapping, missing


def load(path: str) -> tuple[list[Bar], list[Issue], list[str]]:
    bars: list[Bar] = []
    issues: list[Issue] = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration:
            return bars, [Issue("Q012", "error", 0, "the file is empty")], []

        mapping, missing = resolve_columns(header)
        if missing:
            issues.append(Issue("Q012", "error", 1,
                                f"header is missing column(s): {', '.join(missing)}"))
            return bars, issues, header

        for line_no, row in enumerate(reader, start=2):
            if not row or all(not cell.strip() for cell in row):
                continue
            if len(row) <= max(mapping.values()):
                issues.append(Issue("Q012", "error", line_no,
                                    f"row has {len(row)} field(s), header has {len(header)}"))
                continue

            raw_date = row[mapping["date"]]
            parsed = parse_date(raw_date)
            if parsed is None:
                issues.append(Issue("Q003", "error", line_no,
                                    f"date {raw_date.strip()!r} is not a date (expected "
                                    f"YYYY-MM-DD, YYYY/MM/DD or YYYYMMDD)"))
                continue

            values: dict[str, float] = {}
            for field in ("open", "high", "low", "close", "volume"):
                value = parse_number(row[mapping[field]])
                if value is None:
                    issues.append(Issue("Q012", "error", line_no,
                                        f"{field} {row[mapping[field]]!r} is not a number"))
                    break
                values[field] = value
            else:
                bars.append(Bar(parsed, values["open"], values["high"],
                                values["low"], values["close"], values["volume"], line_no))
    return bars, issues, header


def load_calendar(path: str) -> list[date]:
    days: list[date] = []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            text = raw.strip()
            if not text or text.startswith("#"):
                continue
            parsed = parse_date(text.split()[0])
            if parsed is not None:
                days.append(parsed)
    return days


def check_bars(bars: list[Bar], *, max_gap: float = 0.15,
               zero_run: int = 3, today: date | None = None) -> list[Issue]:
    issues: list[Issue] = []
    today = today or date.today()

    def add(code, severity, bar, message):
        issues.append(Issue(code, severity, bar.line, f"{bar.date.isoformat()}: {message}"))

    for bar in bars:
        if bar.high < bar.low:
            add("Q004", "error", bar,
                f"high {bar.high} is below low {bar.low} — the two are swapped or the row is corrupt")
        if not (bar.low <= bar.open <= bar.high):
            add("Q005", "error", bar,
                f"open {bar.open} is outside [{bar.low}, {bar.high}]")
        if not (bar.low <= bar.close <= bar.high):
            add("Q005", "error", bar,
                f"close {bar.close} is outside [{bar.low}, {bar.high}]")
        for field in ("open", "high", "low", "close"):
            value = getattr(bar, field)
            if value <= 0:
                add("Q006", "error", bar, f"{field} is {value} — prices are positive")
        if bar.volume < 0:
            add("Q007", "error", bar, f"volume is {bar.volume} — negative volume is not a bar")
        if bar.date > today:
            add("Q010", "warn", bar,
                f"dated in the future (today is {today.isoformat()}) — "
                f"timezone drift, or a placeholder someone meant to delete")

    # -- duplicates -------------------------------------------------------
    seen: dict[date, Bar] = {}
    for bar in bars:
        if bar.date in seen:
            add("Q001", "error", bar,
                f"duplicate date; also on line {seen[bar.date].line} — "
                f"a duplicated bar doubles a return without changing the price path")
        else:
            seen[bar.date] = bar

    # -- order ------------------------------------------------------------
    previous: Bar | None = None
    for bar in bars:
        if previous is not None and bar.date < previous.date:
            add("Q002", "warn", bar,
                f"out of order (previous row is {previous.date.isoformat()}) — "
                f"anything that shifts by row will be shifted by the wrong amount")
        previous = bar

    # -- gaps -------------------------------------------------------------
    previous = None
    for bar in bars:
        if previous is not None and previous.close > 0:
            move = abs(bar.open - previous.close) / previous.close
            if move > max_gap:
                add("Q008", "warn", bar,
                    f"opens {move*100:.1f}% away from the previous close "
                    f"({previous.close}); threshold is {max_gap*100:.0f}% — "
                    f"a real gap, a split, or an unadjusted adjustment")
        previous = bar

    # -- zero-volume runs -------------------------------------------------
    run: list[Bar] = []
    for bar in bars + [None]:  # sentinel so the last run gets flushed
        if bar is not None and bar.volume == 0:
            run.append(bar)
            continue
        if len(run) >= zero_run:
            add("Q009", "warn", run[0],
                f"{len(run)} consecutive bars with zero volume "
                f"({run[0].date.isoformat()} to {run[-1].date.isoformat()}) — "
                f"usually a vendor placeholder covering a suspension")
        run = []

    issues.sort(key=lambda i: (i.line, i.code))
    return issues


def check_calendar(bars: list[Bar], calendar: list[date]) -> list[Issue]:
    """Every calendar day inside the file's span should be a bar. A missing
    trading day turns a two-day move into a one-day move, which is exactly the
    kind of change that manufactures returns."""
    if not bars or not calendar:
        return []
    present = {bar.date for bar in bars}
    first, last = min(present), max(present)
    issues = []
    for day in calendar:
        if first <= day <= last and day not in present:
            issues.append(Issue("Q011", "warn", 0,
                                f"{day.isoformat()} is a trading day but has no bar"))
    return issues


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Find the problems in a daily OHLCV file.")
    ap.add_argument("path", help="CSV with date, open, high, low, close, volume")
    ap.add_argument("--calendar", metavar="FILE",
                    help="one trading date per line; enables the missing-day check")
    ap.add_argument("--max-gap", type=float, default=0.15, metavar="PCT",
                    help="gap between previous close and open that is worth reporting "
                         "(fraction, default 0.15)")
    ap.add_argument("--zero-run", type=int, default=3, metavar="N",
                    help="consecutive zero-volume bars worth reporting (default 3)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    try:
        bars, load_issues, header = load(args.path)
        calendar = load_calendar(args.calendar) if args.calendar else []
    except (OSError, UnicodeDecodeError) as exc:
        print(f"kline_quality: cannot read {args.path}: {exc}", file=sys.stderr)
        return 2

    issues = list(load_issues)
    if bars:
        issues += check_bars(bars, max_gap=args.max_gap, zero_run=args.zero_run)
    if calendar:
        issues += check_calendar(bars, calendar)

    # One order for the whole report. File-level findings (line 0, no row to
    # point at) sort last: they describe the file, not a place in it.
    issues.sort(key=lambda i: (i.line or 10 ** 9, i.code))

    errors = [i for i in issues if i.severity == "error"]
    warns = [i for i in issues if i.severity == "warn"]

    if args.json:
        print(json.dumps({
            "path": args.path,
            "columns": header,
            "bars": len(bars),
            "span": [bars[0].date.isoformat(), bars[-1].date.isoformat()] if bars else None,
            "errors": len(errors),
            "warnings": len(warns),
            "issues": [{"code": i.code, "severity": i.severity, "line": i.line,
                        "message": i.message} for i in issues],
        }, indent=2))
    else:
        print(f"{args.path}: {len(bars)} bars, {len(header)} columns")
        if bars:
            print(f"span: {bars[0].date.isoformat()} .. {bars[-1].date.isoformat()}")
        print()
        if not issues:
            print("no findings")
        for issue in issues:
            print(issue.render())
        print()
        print(f"{len(errors)} error(s), {len(warns)} warning(s)")

    if errors:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
