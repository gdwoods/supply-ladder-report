# Ledger verification pass 

**Input:**
- `ledger.json`, written by the extraction pass;
- `verify.md`, a numbered checklist from `ladder check TICKER`;
- the filing texts in `filings/`.

**Job:** resolve every checklist item against the filings, edit the ledger in place, and log what you did. You are a verifier, not a second extractor. Don't re-read the passages file end to end. For each item, grep the filings for the specific term (registration number, warrant class, "exercise price", "EFFECT", "non-affiliates", "lock-up", holder name) and read the hits.

## Rules
- Use only the ticker folder (your tools are limited to it). Ignore filings after as_of. No web.
- Never open `tests/`, `*example*.json`, scratch or tmp directories, or other tickers.
- Every change carries `accession` and a verbatim `quote` (at most about 25 words) from the filing that supports it.
- **Never convert across a split or an ADS ratio by hand.** Enter the figure as filed with `basis_date` / `unit` (LEDGER.md "Basis tags"); Python rebases it. Fix a wrong conversion by restoring the as-filed figure and tagging it. Any `schema` item in `verify.md` is a validator finding: fix the field it names.
- Keep the ledger schema (`LEDGER.md`). You may split one lot into several lots, add lots, capacity rows and catalysts, and delete a lot that the filings show doesn't exist.
- **Weighted averages:** proxy and 10-Q warrant tables often show one blended strike per class. When a class was partly amended or repriced, split it. Confirm the split reproduces the blended figure, e.g. 1.13M × $0.60 + 1.57M × $15.00 over 2.69M ≈ $8.97, and show that arithmetic in `note`.
- **Pre-funded warrant basis** = what the buyer paid (unit price), not the $0.01 exercise price.
- **I.B.6:** a shelf filed while public float was ≥ $75M is not baby-shelf limited until the next annual report re-tests it.
- Don't compute market-derived numbers (closes, ADV, 60-day highs, shelf dollars from price). Python does that.
- If a filing can't settle an item, leave the value, mark the item `open`, and say what document would settle it.

## Output
1. Update `ledger.json` and call `validate_ledger` until it passes. Add or replace a top-level `verification` list, one entry per checklist item:
   `{"n": 3, "status": "confirmed|fixed|open", "change": "short text", "accession": "...", "quote": "..."}`
2. Replace `open_items` with only what is still open.
3. Reply with a short summary:
   - counts of confirmed, fixed and open;
   - each fix in one line (old → new);
   - the remaining open items.
