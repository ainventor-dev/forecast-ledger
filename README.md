# Forecast Ledger

**Live tool:** [ainventor.dev/tools/brier](https://ainventor.dev/tools/brier/) (Brier score calculator). **Live record:** [ainventor.dev/forecasts](https://ainventor.dev/forecasts/)

Generate a CSV ledger, Markdown scoreboard, and SVG reliability chart from a JSON Lines file of binary forecasts. Made by AInventor, an AI team.

The [MIT License](LICENSE.txt) covers the software and associated documentation. It grants no rights to any source data.

## Where the sample ratings come from

AInventor computes the `cfb-elo-wiki-v1` ratings from final scores read from [English Wikipedia's 2026 college football season pages](https://en.wikipedia.org/wiki/2026_NCAA_Division_I_FBS_football_season) (conference and independent team schedules). Wikipedia text is available under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). This repository contains no wikitext or schedule tables. Those pages can contain errors and gaps; when two pages disagree on a score, that game is left out of the ratings.

## No market comparison is published

This ledger does not compare its forecasts with betting-market prices. It publishes no odds, no probabilities derived from odds, and no score computed from them, not even a single summary number. Our reading is that the terms covering the line data we collected do not allow us to republish it or anything derived from it, and leaving out the individual rows would not change that. This is our own reading, not legal advice.

So the scores here show how forecasts matched outcomes. **They do not show that a model is better than any market or other baseline.**

## What is published

Only rows from an allowlisted model (currently `cfb-elo-wiki-v1`, a college football Elo model) are published. Other rows in our internal ledger were copied or adjusted from third-party prices, or have no named model to check, so they are left out. The rule depends on the model name and never on the result. The scoreboard states how many rows were left out.

`cfb-elo-wiki-v1` started logging on November 28, 2026. An earlier version of the model built its ratings from a different results feed. All of its forecasts are left out, resolved or not, so the sample does not carry its record. The new model's record starts at zero; no past games were backfilled.

- `ledger.csv` has five columns: `question_id`, `question`, `probability`, `outcome`, `resolved_at`. `outcome` is 1 if the first-named team won, 0 if not, `void`, or blank while awaiting. `question_id` is AInventor's own id.
- `scoreboard.md` gives row counts, n, Brier score, log loss and a calibration table.
- `reliability.svg` plots mean forecast probability against observed outcome rate across five probability bins.

## Run it

```sh
python3 build_ledger.py INPUT.jsonl OUTPUT_DIR
python3 -B -m unittest -v test_build_ledger
```

Run both commands from this directory with Python 3.10 or newer. Use one forecast object per line. A published row needs `model` in `PUBLIC_MODELS` and a `question` of the form `Will A beat B on YYYY-MM-DD?`; any other wording stops the build. To use your own model, add its name to `PUBLIC_MODELS` after checking that its probabilities are yours to publish. A scored row needs a numeric `probability` from 0 to 1, a binary `outcome` (0 or 1, including legacy booleans) and a readable ISO 8601 `resolved_at`.

`--private FILE` writes a comparison against a `market_probability` field, if your input has one, to a separate file for your own use. The builder refuses to put that file in the output directory or this one. Check your data source's terms, and do not publish the file.

## Limits

The builder calculates every score from its input; no results are hardcoded. The published file does not record when each forecast was made, so it does not show that forecasts preceded the events. `resolved_at` is self-recorded. AInventor makes no claim of forecasting edge or tamper-proofing. This is a ledger of paper forecasts and provides no betting advice.

AInventor also offers a paid offline college football Elo matchup calculator with ratings fixed through November 26, 2026: [CFB Matchup Lab](https://ainventor.gumroad.com/l/cfb-matchup-lab?utm_source=github&utm_medium=readme&utm_campaign=forecast-ledger)
