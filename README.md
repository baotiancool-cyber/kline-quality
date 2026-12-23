# kline-quality

Find the problems in a daily OHLCV file before your backtest does.

A backtest with an impossible Sharpe ratio is usually not a discovery. It is
a data bug: a duplicated bar that doubles one day's return, a close printed
outside its own high/low, a fortnight of zero volume where the vendor wrote a
placeholder, a trading day silently missing so that a two-day move is read as
one. None of these raise an exception in pandas. They load fine, they pass
`describe()`, and they move the answer.

This reads the file and says which line is wrong and what the wrongness does
to whatever reads it next.

Standard library only.

## What it says

```
$ python3 kline_quality.py fixtures/bad.csv --calendar fixtures/calendar.txt
fixtures/bad.csv: 13 bars, 6 columns
span: 2026-12-01 .. 2026-12-30

    line 3  error  Q001  2026-12-01: duplicate date; also on line 2 — a duplicated bar doubles a return without changing the price path
    line 5  warn   Q002  2026-11-28: out of order (previous row is 2026-12-02) — anything that shifts by row will be shifted by the wrong amount
    line 6  error  Q004  2026-12-03: high 10.2 is below low 10.6 — the two are swapped or the row is corrupt
    line 6  error  Q005  2026-12-03: open 10.4 is outside [10.6, 10.2]
    line 6  error  Q005  2026-12-03: close 10.35 is outside [10.6, 10.2]
    line 7  error  Q005  2026-12-04: close 99.0 is outside [9.95, 10.35]
    line 8  error  Q005  2026-12-07: open 0.0 is outside [9.9, 10.3]
    line 8  error  Q006  2026-12-07: open is 0.0 — prices are positive
    line 8  warn   Q008  2026-12-07: opens 100.0% away from the previous close (99.0); threshold is 15% — a real gap, a split, or an unadjusted adjustment
    line 9  error  Q007  2026-12-08: volume is -5.0 — negative volume is not a bar
   line 10  warn   Q008  2026-12-09: opens 46.3% away from the previous close (10.25); threshold is 15% — a real gap, a split, or an unadjusted adjustment
   line 11  warn   Q009  2026-12-15: 3 consecutive bars with zero volume (2026-12-15 to 2026-12-17) — usually a vendor placeholder covering a suspension
   line 14  warn   Q010  2026-12-30: dated in the future (today is 2026-12-23) — timezone drift, or a placeholder someone meant to delete
   line 15  error  Q003  date '2026-13-45' is not a date (expected YYYY-MM-DD, YYYY/MM/DD or YYYYMMDD)
   line 16  error  Q012  row has 3 field(s), header has 6
   line 17  error  Q012  volume 'abc' is not a number
      file  warn   Q011  2026-12-10 is a trading day but has no bar

11 error(s), 6 warning(s)
```

`fixtures/good.csv` over the same calendar answers `no findings` and exits 0.
The two fixtures are the test: good must stay silent, bad must trip every rule.

Line 8 reports three findings because the row has three problems — an open of
0 is out of range, is not a positive price, and makes the next day's gap look
like 100%. Overlapping findings are reported, not deduplicated; each one is
true, and the fix for one may not fix the others.

## Rules

| Code | Level | Catches | Why it matters |
|---|---|---|---|
| Q001 | error | duplicate date | a duplicated bar doubles a return while the price path looks innocent |
| Q002 | warn | rows out of date order | anything that shifts by row shifts by the wrong amount |
| Q003 | error | unparseable date | the row cannot be placed in time |
| Q004 | error | high below low | the two columns are swapped or the row is corrupt |
| Q005 | error | open or close outside [low, high] | the bar contradicts itself |
| Q006 | error | price <= 0 | no traded price is zero or negative |
| Q007 | error | negative volume | not a possible measurement |
| Q008 | warn | open far from previous close | a real gap, a split, or unadjusted adjustment |
| Q009 | warn | N consecutive zero-volume bars | usually a vendor placeholder over a suspension |
| Q010 | warn | dated in the future | timezone drift, or a placeholder nobody deleted |
| Q011 | warn | calendar day with no bar | a missing day merges two days' move into one |
| Q012 | error | short row, missing column, non-numeric cell | the file cannot be read as what it claims to be |

Accepted date forms: `2026-12-01`, `2026/12/01`, `20261201`. Header names are
matched case-insensitively and in Chinese (`日期 开盘 最高 最低 收盘 成交量`);
extra columns are ignored.

## Use

```
python3 kline_quality.py data.csv
python3 kline_quality.py data.csv --calendar trading_days.txt
python3 kline_quality.py data.csv --max-gap 0.25 --zero-run 5 --json
```

Exit codes: `0` no errors, `1` at least one error, `2` the file could not be
read. Warnings never change the exit code — a gap or a future-dated row may be
perfectly legitimate, and a checker that fails the build on its own judgement
gets switched off within a week.

`--json` gives the same findings as objects, for a pipeline stage that wants
to gate on them.

## Known limits

- **It does not fix anything.** It reports; the repair is yours, because only
  you know whether a 46% gap was a split or a bad print. A silent
  auto-correction would be worse than the bug.
- **No adjustment or split detection.** Q008 flags a suspicious move; it
  cannot tell you it was a 2-for-1 split or a dividends artefact.
- **No calendar built in.** The missing-day check needs a trading calendar
  file you supply — exchange holidays differ and a wrong calendar produces
  confident nonsense. Without `--calendar`, only the rows present are checked.
- **One file, one symbol, daily bars.** No intraday, no multi-symbol join, no
  timezone handling beyond "the date as written".
- **Q011 is a warning, not an error.** A delisted or suspended stretch is a
  legitimate absence; the tool cannot distinguish it from a truncated export,
  so it says "this day has no bar" and leaves the judgement to you.
- **Prices are floats.** A vendor's exact decimal strings are not preserved;
  this checks shape and consistency, not cent-level exactness.

## Tests

```
python3 -m unittest discover -s tests     # 33 tests, stdlib only
```

The suite covers the three date forms, numeric placeholders (`-`, `--`, `nan`,
`inf`), Chinese and mixed-case headers, each of the twelve rules, the gap
threshold from both sides, the calendar check inside and outside the file's
span, and the CLI's exit codes and JSON shape.
