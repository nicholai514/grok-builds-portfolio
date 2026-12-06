# Campaign bot tools (DISTRO_TOOLS_V1 recreation)

`campaign_ledger.py` is a single-file Python 3 CLI that uses only the standard library. It holds Campaign bot's state and bookkeeping.
Its data sits next to the script. To use a different folder, set `DISTRO_HOME=/path`, which is handy for tests.

| File | Contents |
|---|---|
| `state.json` | setup step, product/site/audience/goal, caps, autopilot, teammates, routines |
| `metrics.jsonl` | normalized ad rows (date, platform, campaign, ad, spend, impressions, clicks, results, creative, audience, landing) |
| `playbook.jsonl` | learnings (date, kind, pattern) |
| `proposals.jsonl` | proposed changes, lane, approval words and timestamp |
| `leads.jsonl` | outbound leads, one object per lead |
| `sites/NAME.json` | saved site scans |
| `reports/report-YYYYMMDD.html` | HTML reports |

## Commands
```
campaign_ledger.py init                                   # idempotent
campaign_ledger.py status                                 # JSON summary (daily_cap = monthly_cap/30, max step 20%)
campaign_ledger.py set <key> <value...>                   # lists comma-separated; 'none' clears
campaign_ledger.py set routine "<name>" on|off
campaign_ledger.py set teammate <role> <name-or-id>       # 'none' removes
campaign_ledger.py site <url> [--save home] [--file page.html]
campaign_ledger.py ingest <file.csv|.json|.jsonl> --platform meta
campaign_ledger.py report --days 7 [--html] [--end YYYY-MM-DD]
campaign_ledger.py winners --days 7 [--min-spend 10] [--top 3] [--by ad|campaign]
campaign_ledger.py learn "<pattern>" [--kind hook|angle|offer|format|audience|channel|flop] [--evidence ...]
campaign_ledger.py playbook [--kind K] [--json]
campaign_ledger.py propose --change "<desc>" --type creative|targeting|spend|launch [--amount N --current N]
campaign_ledger.py approve <id> --words "<user's exact words>" [--amount N] [--current N]
campaign_ledger.py proposals [--status pending|approved|auto]
campaign_ledger.py lead add <email> [--name --company --source --status --touch --next --note]
campaign_ledger.py lead update <email> [same flags]
campaign_ledger.py lead due | stats | list [--status S]
```
Keys you can `set` are setup, product, site, audience, goal, conversion, keywords, competitors, ad_platforms,
monthly_cap, currency, autopilot (on/off), media, creative_cap (default 2), send_cap (default 20), routine, and teammate.

## Rules
- **Lanes:** a proposal lands in `autopilot` only when its type is creative or targeting and autopilot is on. Every other proposal lands in `ask`, and spend and launch proposals are always `ask`.
- **Approve:** this command needs the user's exact words. It refuses a spend change while monthly_cap is unset. When an `--amount` is given (a daily budget), it also refuses the change if the amount is above daily_cap, or if it's more than 20% above `--current`.
- **Ingest:** column names from Meta and Google Ads exports are recognized automatically, for example "Amount spent (CAD)", "Cost", "Impr.", "Conversions" and "Reporting starts". Rows without a date are skipped, and an identical row is never ingested twice unless you pass `--allow-dupes`.
- **Report:** a report covers the last N days ending today, compared with the N days before that.
- **Winners:** results are ranked by cost per result. Ads that spent at least the minimum but got zero results are ranked worst.
- **Lead stats:** reply_rate = (replied + won) / (contacted + replied + won + lost). `lead due` lists leads whose follow-up date is today or earlier and whose status isn't won or lost.
- **Site:** `--save` merges any detected pixels into state `ad_platforms`. If the saved name is `home` and `site` is empty, it also sets `site`.

## Limitations
- `site` fetches only the raw HTML; it doesn't run JavaScript. Pixels that load only through a tag manager, such as GTM, won't be detected, and pages that render on the client produce little text. `gtag` with no `AW-` id is flagged as possibly analytics-only. Sites that block bots may return 403; in that case save the page and use `--file`.
- Nothing here talks to ad platforms or sends email. The script only does bookkeeping.
- Metrics are kept in the currency they were exported in; nothing is converted.
