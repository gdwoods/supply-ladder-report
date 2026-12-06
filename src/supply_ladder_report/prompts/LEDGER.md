# Supply ledger: schema and extraction rules

The ledger at `ledger.json` is the only model-written input to the ladder. It holds **facts with citations**. Python computes everything market-derived:
- prev close, ADV20, the sub-$1 streak and the projected 30th close;
- the 60-day-high close, the baby-shelf cap and its decay;
- the baby-shelf exit price and the market-value rule price.

Never put those numbers in the ledger.

## Fact objects
Any number may be a plain value or a fact object. Use fact objects for share counts and prices:

```json
{"value": 1234567, "accession": "0000000000-00-000000", "quote": "<verbatim words from that filing>", "fi": "fact"}
```

- `quote` is copied verbatim from the filing, at most about 25 words.
- Set `fi: "inference"` when you derived the value, for example a summed count or an average cost. Then say how in `note`.

## Top level
| Field | Type | Notes |
|---|---|---|
| ticker, name, as_of | str | as_of = report date; ignore anything filed after it |
| accessions_seen | [str] | every accession you read (the next fetch skips these) |
| shares | {os, float_hi, float_lo?, non_affiliate?} | See "Share counts" below |
| cash | {value} or {lo, hi}, + `note` | Latest balance-sheet cash. A range if raises or burn since then make it uncertain |
| burn_qtr | number | Quarterly **all-in** cash burn (operating plus investing outflows the company must fund), positive |
| cash.reported, cash.reported_date | number, date | The last balance-sheet cash and its date, cited. Needed when XBRL has no cash tag (many 6-K filers) |
| raises | [{date, net, gross, accession, quote, note}] | Money raised **after** the balance-sheet date: closing or 424B net proceeds. Not ATM program sizes. Note subscriptions already counted in reported cash. Python builds the pro forma cash bridge from these; without them it uses auto-extracted proceeds sentences |
| debt_notes | [str] | One line per debt item that matters: "Bank debt $1.75M due 3/23/27" |
| strip_notes | [str] | At most 2 extra top-strip lines: pending votes, shelf lapses, FD vs float |
| splits | [{ratio, date, status: effected\|approved\|pending, note, trigger_price?, trigger_closes?}] | Last effected split, then any approved or pending ones |
| compliance | [{rule, status, lane, desc, accession, line_dollars?}] | See "Compliance" below |
| lots | [lot] | Holders with a cost basis or trigger price. See below |
| capacity | [cap] | Dollar-capped issuer supply. See below |
| standstills | [{text, accession, quote}] | Only documented issuance blocks (SPA covenants "shall not issue/file") |
| catalysts | [{date\|null, when?, sort_date?, text, accession}] | Forward-looking only (on or after as_of), each with its consequence |
| annual_report | {form: 10-K\|20-F, fye: YYYY-MM-DD} | Last fiscal year end. Python computes the next due date |
| tests | [{id, price, label, desc, accession, quote}] | Documented price thresholds: warrant floors, reset triggers, where a share multiple maxes out. Never market-derived prices |
| level_overrides | {level_id: {field: value}} | Display tweaks only (label, desc, axis). Never numbers |
| table_prices, live_note | | Optional. Python has defaults |

**Share counts.** Also give `shares.authorized` from the latest charter or 10-Q/20-F cover if XBRL lacks it or is pre-split; Python computes the headroom left after warrants and converts.

**Share counts (detail).**
- `os`: the latest shares-outstanding count on or before as_of. Use the latest 424B or prospectus "outstanding after this offering", or a 10-Q cover. Then add any issuances disclosed after it.
- `float_hi`: os minus affiliate and insider holdings (10-K, DEF 14A beneficial-ownership table), **and minus issued shares that cannot trade yet**: unregistered PIPE common, locked-up blocks, unvested restricted stock. Show the subtraction in `note`.
- `float_lo`: also excludes 13G/13D holders above 5%. Give it only if it differs materially.
- `non_affiliate`: the count used for the I.B.6 baby-shelf test. Most often it's stated in the S-3/F-3 or a 424B5 ("aggregate market value of our outstanding common stock held by non-affiliates was $X based on Y shares"). Use Y.

**Compliance.**
- `rule` is one of `bid_price` | `market_value` (line ÷ OS) | `public_float_value` (Nasdaq market value of publicly held shares, line ÷ float) | `equity` | `public_shares`. `status` is `active` | `stayed` | `cured`.
- `lane`: short text such as "no compliance period (Panel Monitor to 7/24/27)" or "180-day period to 4/27/27".
- `line_dollars` applies to market-value rules (e.g. 5000000).
- Sources: 8-K Item 3.01, 6-K Nasdaq letters, and the 10-Q/20-F risk factors.

## Lot
```json
{"id": "oct_pipe", "kind": "pipe", "price": {"value": 0.51, ...}, "shares": {"value": 16666680, ...},
 "sellable_now": false, "gate": {"type": "registration", "until": "2027-04-19", "condition": "resale S-1 EFFECT or Rule 144 4/19/27"},
 "label": "Oct 2026 PIPE buyers' cost", "short": "Oct PIPE", "desc": "...", "accession": "...",
 "any_price": false, "in_table": true, "table_name": "...", "table_note": "..."}
```

- **kind:** `offering` | `pipe` | `reg_s` | `atm_sales` | `conversion` | `warrant` | `prefunded_warrant` | `convertible` | `preferred`.
- **price:** the holder's cost basis or trigger: offering price, PIPE price, warrant exercise price, conversion price, or ATM average sale price. For a unit (share + warrant) the share's basis is the unit price.
- **shares:** shares (or share-equivalents) **still held and able to come to market**. Don't count shares already sold or converted into another lot.
- **sellable_now:** true only if registered (or 144-free) **and** exercisable or unlocked today. Otherwise false, with `gate`.
- **any_price:** true for $0.0001–$0.01 pre-funded warrants that are registered and exercisable, and for alternate-cashless warrants. Write `any_price_text` as one sentence with the count.
- **Small lots:** list every lot. Python drops lots under 5% of float into text.
- **Splits and ADS ratios:** never convert by hand. Write the figure **as filed** and tag where it came from; Python rebases it (see "Basis tags").
- **Zero-price warrants:** for units whose warrants have a zero-price or alternate-cashless option, add an extra lot for the buyers' **all-in** basis. That's unit price ÷ every share one unit can yield at the maximum multiple. Mark it `fi: "inference"` and `reference_only: true` (it is drawn as a break-even line, not as a seller), and show the arithmetic.
- **in_table:** true for gated blocks and for warrant blocks worth listing in the supply table.

## Capacity
- **kind:** `baby_shelf` | `atm` | `equity_line` | `convert_reset` | `other`.
- **When I.B.6 applies:** the test is set when the shelf is filed and re-set at each annual report (10-K/20-F).
  - If public float was ≥ $75M at the later of those dates, the shelf is **not** baby-shelf limited until the next annual report. Record it as `atm` (or `other`) with the remaining dollars.
  - Add a catalyst for the next annual-report retest.
- **baby_shelf:** the issuer's S-3/F-3 primary capacity under I.B.6.
  - Give `expires` (shelf effective date + 3 years) and `used_12m` (dollars sold under the shelf in the trailing 12 months).
  - Set `live` = can it sell today (shelf effective, not blocked by a standstill).
  - Python computes the dollars from the 60-day-high close.
  - If the company is not limited by I.B.6 (public float ≥ $75M at its last test), use `atm` with remaining dollars instead.
- **atm:** `dollars` = remaining capacity under the sales agreement or prospectus supplement, net of reported sales. Set `any_price: true` if the agreement has no floor price.
- **convert_reset:** `dollars` = principal that re-prices, `valid_below` = current conversion price, plus `assumption`.
- Every row needs `name`, `live`, `accession`, and `any_price_text` when `any_price` is true.

## Method
1. Read `passages.md` top to bottom: XBRL first, then filings newest first.
2. For any lot or capacity row, open the full text file it names and grep it with the `grep` tool (e.g. "pre-funded|exercise price|outstanding").
3. Build lots in time order: an offering creates a lot; later conversions, exercises or sales move shares between lots. Keep each lot's share count current.
4. When a filing doesn't settle a fact, leave it out and add `{"todo": "..."}` to a top-level `open_items` list. Never guess numbers.
5. Write valid JSON to `ledger.json`. Call `validate_ledger` and fix every error it reports.

## Automatic splits
A split approved to fire automatically on a price trigger (e.g. "any day Class A closes below US$1.00") is `status: "approved"` with `trigger_price: 1.0` and `trigger_closes` (closes needed, usually 1). The emitter then sets the renderer's `streak_target`.

- **`holder` (optional, per lot):** a named holder for insider or single-party lots (e.g. "Shek (controlling holder, Class B)"). The trader view uses it instead of a generic "private-placement buyers".

## Basis tags (Python converts; you never do)
Write each share count and price exactly as the filing states it, and tag the basis:
- `"basis_date": "YYYY-MM-DD"`: the date whose split basis the figure is in (the filing or measurement date).
- `"unit": "ordinary"`: the figure counts ordinary shares of an ADS issuer. Needs a top-level `"ads_ratio"` (ordinary shares per ADS as of as_of).

Put the tag on the fact object, or on its parent (a lot, a `capacity` row, a `tests` row, or the `shares` block) to cover its figures. `ladder render` converts shares ÷ R and prices × R for every `effected` split dated after `basis_date` and on or before as_of, then shares ÷ `ads_ratio` and prices × `ads_ratio` for `unit: "ordinary"`, and writes every conversion to `ladder/rebase.md`. Untagged figures are taken as already on the as_of basis.
- Record every split in `splits` with its **market effective date** (not the charter date). An ADS-ratio change is a `splits` row with `"kind": "ads_ratio"`; it rebases ADS counts but not ordinary counts.
- A figure dated the same day as a split is taken as post-split; tag the earlier date if it is pre-split.

## Validation (`ladder validate TICKER`, also run by `ladder render` and `ladder check`)
Errors stop `ladder` (a field the emitter reads is missing or misnamed: a standstill without `text`, a `convert_reset` without `assumption`, a top-level `shelf` block, a dotted key like `cash.reported`, an unknown `kind`). Warnings go into `verify.md` for the verifier:
- a `convertible`/`preferred` lot with no `convert_reset` row (set `fixed_conversion: true` on the lot if the price is fixed);
- filings that describe market-linked convertible or prepaid paper while the ledger holds none (set a top-level `no_variable_paper: "<why>"` if that is right);
- a lot larger than 8× os, or float above os (mixed units or bases).
