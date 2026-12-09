# Stock Radar

Watches market news for your watchlist and pings your phone through **ntfy**.
It's an information tool only: it never trades and never says buy or sell.

## What you get
- **🔴 Loud alert**: big news on a Tier A stock (earnings, deals, 8-K filings, 4%+ moves).
- **🟡 Quiet alert**: worth a look (analyst calls, theme news). Max 6/hour, none 9pm–5am.
- Each alert carries a **verdict**: 📈 bullish, 📉 bearish, ↔️ mixed or ➖ neutral, with the reason.
  It's a read of the news, not a trade signal.
- **☀️ Morning brief** (weekdays 6:00am PT): 🧭 market tone and which names the news leans on,
  market snapshot, this week's events and earnings, overnight news, Reddit buzz.

## How it runs
GitHub Actions runs it in the cloud, so it works whether or not your laptop is on. Its memory
(headlines already seen, alert history) is saved on the `state` branch after each run.

**What starts each run:** GitHub's own timer proved unreliable (it never started this repo's
schedule), so an outside timer at cron-job.org asks GitHub to run the workflow every 10 minutes.
The GitHub schedule stays in the workflow as a backup; overlapping runs simply queue.

The timer job sends:
- `POST https://api.github.com/repos/<owner>/stock-radar/actions/workflows/radar.yml/dispatches`
- Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
  `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`
- Body: `{"ref":"main"}` (GitHub answers `204` when it works)

The token is a fine-grained GitHub token limited to this repo with **Actions: read and write**
only. It expires; when it does, runs stop and cron-job.org emails you. Create a new one and paste
it into the timer job.

- **Run it now:** Actions tab → *radar* → *Run workflow*.
- **Pause it:** Actions tab → *radar* → ⋯ → *Disable workflow*.
- **Logs:** Actions tab → click any run → *Check news*.

## Secrets (repo Settings → Secrets and variables → Actions)
| Secret | What |
|---|---|
| `NTFY_TOPIC` | Your private ntfy topic. Subscribe to the same name in the ntfy app. |
| `ANTHROPIC_API_KEY` | Optional. Claude writes summaries, verdicts and the brief (~$2–5/month). |

Without an API key the radar uses free keyword rules: it works, but it's noisier and the
verdicts are crude. To get a key: sign up at console.anthropic.com (separate from a claude.ai
plan), add $5 credit, set a monthly spend limit, create a key, and add it as the secret above.

## Running on a laptop instead
Create `.env` with `NTFY_TOPIC=...` (and optionally `ANTHROPIC_API_KEY=...`), then:
```bash
caffeinate -i .venv/bin/python radar.py loop
```
Don't run the laptop loop and the cloud at the same time, or you'll get duplicate alerts.

## Other commands
| Command | What it does |
|---|---|
| `.venv/bin/python radar.py test` | Send a test notification |
| `.venv/bin/python radar.py check` | Look for news once |
| `.venv/bin/python radar.py check --dry-run` | Print alerts instead of sending them |
| `.venv/bin/python radar.py brief` | Send the morning brief now |
| `.venv/bin/python radar.py once` | One round of checks, then exit (what the cloud runs) |

## Customizing (`config.yaml`)
- **tier_a / tier_b**: your watchlist. Add a ticker plus the company names to look for in headlines.
- **themes**: keywords that count even when no ticker is named.
- **price_move_alert_pct**: size of move that triggers an alert (Tier B needs double).
- **schedule**: check frequency, brief time, quiet hours, alert cap.

`events.yaml` holds macro dates (FOMC, CPI, holidays). Earnings dates update automatically.

## Sources (all free)
SEC EDGAR 8-K filings · Yahoo Finance headlines · PR Newswire · FDA press releases ·
Hacker News · Reddit mention counts (ApeWisdom) · Yahoo prices and earnings calendar.

## Files
- `radar.py`: main program
- `stockradar/`: sources, scorer, alerts, brief
- `data/radar.db`: what it has already seen (delete it to start fresh)
- `reports/`: copies of each morning brief
