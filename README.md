# Supply Ladder Report

For a microcap stock, who can sell shares, at what price, and when. Built from SEC filings alone: offerings, warrants, convertibles, shelves, lock-ups, reverse splits and listing-rule clocks, drawn against the live price.

Each run produces two PNGs:

- **Trader view:** a plain-English bottom line, the price levels near the stock, and short cards (can sell now, locked, can the company sell new shares, dates to watch).
- **Detailed view:** every holder, rule and source.

Bring your own keys. You pay Anthropic for the model passes (a typical run is a few dollars at most). Prices come from yfinance; filings come from SEC EDGAR.

## Install

Needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/gdwoods/supply-ladder-report.git
cd supply-ladder-report
uv tool install .
ladder init
```

`ladder init` asks for three things:

1. An **Anthropic API key** from console.anthropic.com. Stored in `~/.config/supply-ladder-report/config.json` (mode 600), or set `ANTHROPIC_API_KEY`.
2. An **SEC contact string**, like `Jane Doe jane@example.com`. The SEC requires every automated client to identify itself. Or set `SEC_USER_AGENT`.
3. A **folder for reports** (default `~/supply-ladder`).

## Use

```bash
ladder run TICKER                 # fetch -> extract -> check -> verify -> render
ladder run TICKER --as-of 2026-11-03
ladder run TICKER --themes light,dark
```

Charts land in `~/supply-ladder/TICKER/charts/`; the cited ledger and everything it was built from are in `~/supply-ladder/TICKER/ladder/`.

Each step also runs alone, so you can inspect or hand-edit between them:

| Command | What it does |
|---|---|
| `ladder fetch T` | Downloads supply filings, XBRL cover data, Form 4s and price bars; writes `passages.md` |
| `ladder extract T` | Model pass 1 (Haiku): writes the cited `ledger.json` |
| `ladder check T` | Writes `verify.md`, a checklist of where extraction usually goes wrong |
| `ladder verify T` | Model pass 2 (Sonnet): resolves the checklist against the filings and fixes the ledger |
| `ladder validate T` | Schema check on the ledger (errors stop `render`) |
| `ladder render T` | Computes everything market-derived in Python and draws both PNGs |

Models are configurable with `LADDER_EXTRACT_MODEL` and `LADDER_VERIFY_MODEL`.

## How it works

The models only write **facts with citations** (share counts, lots, warrant terms, dates) into `ledger.json`. They never do arithmetic on the market: Python rebases figures across reverse splits and ADS ratios, computes volume, 60-day highs, baby-shelf room and listing-rule clocks, and decides what is sellable. Figures enter the ledger as filed and tagged (`basis_date`, `unit`); Python converts them and logs each conversion to `rebase.md`. A validator rejects a malformed ledger before anything is drawn.

The prompts the models follow are in `src/supply_ladder_report/prompts/` (`LEDGER.md`, `VERIFY.md`). Edit them to change what gets extracted.

## Limits

- Open-market buyers' cost basis is not in any filing; the report only knows issuance prices (a volume-weighted tape band approximates the rest).
- Float versus shares outstanding depends on proxy and 13G tables that can be months old.
- Reg S and non-US counterparty flows show up in filings only as summaries.
- Treat the output as a second opinion. Every figure is cited to an accession; check the ones that matter against the filing.

## Develop

```bash
uv sync
uv run pytest -q
```
