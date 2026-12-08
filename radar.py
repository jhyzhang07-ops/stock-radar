#!/usr/bin/env python3
"""Stock Radar: watches market news for your watchlist and pings your phone via ntfy.

  python radar.py test           send a test notification
  python radar.py check          look for news once (add --dry-run to print instead of sending)
  python radar.py brief          send the morning brief now (add --dry-run to just print it)
  python radar.py loop           keep running: check every few minutes + brief each weekday morning
  python radar.py once           one round of daily jobs + check, then exit (what the cloud runs)
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from datetime import datetime, timedelta

from stockradar import brief, sources
from stockradar.core import Config, Item, Matcher, Store, load_env
from stockradar.notify import push
from stockradar.scorer import score

ICON = {"SEC 8-K": "page_facing_up", "Price move": "chart_with_upwards_trend", "FDA": "pill", "Biotech news": "pill",
        "Reddit buzz": "speech_balloon", "Hacker News": "computer"}


VERDICT = {"bullish": "📈 Bullish", "bearish": "📉 Bearish", "mixed": "↔️ Mixed", "neutral": "➖ Neutral"}


def _in_quiet_hours(cfg: Config) -> bool:
    start, end = cfg["schedule"]["quiet_hours"]
    now = cfg.now().strftime("%H:%M")
    return (now >= start or now < end) if start > end else (start <= now < end)


def _should_alert(cfg: Config, store: Store, it: Item, sent_this_run: int) -> int:
    """Return the ntfy priority to alert with, or 0 for 'brief only'."""
    tier_a = any(cfg.tier(t) == "A" for t in it.tickers)
    if it.importance == "high":
        return 5 if tier_a else 4
    if it.importance == "medium" and (tier_a or (it.themes and not it.tickers)):
        if _in_quiet_hours(cfg):
            return 0
        if store.alerts_since(3600) + sent_this_run >= cfg["schedule"]["max_quiet_alerts_per_hour"]:
            return 0
        return 2
    return 0


def _relevant(it: Item) -> bool:
    if it.source == "PR Newswire":            # press wires are mostly noise unless a watched ticker is named
        return bool(it.tickers)
    return bool(it.tickers or it.themes)


def check(cfg: Config, store: Store, dry_run: bool = False) -> None:
    matcher = Matcher(cfg)
    fresh: list[Item] = []
    seen_now: set[str] = set()
    for name, fn in sources.ALL_SOURCES.items():
        try:
            got = fn(cfg)
        except Exception as e:
            print(f"  ! {name}: {type(e).__name__}: {e}")
            continue
        for it in got:
            matcher.tag(it)
            if _relevant(it) and it.id not in seen_now and store.is_new(it):
                seen_now.add(it.id)
                fresh.append(it)

    first_run = store.count() == 0
    if first_run and not dry_run:
        for it in fresh:
            it.importance = "low"
            store.save(it, alerted=False)
        print(f"  First run: stored {len(fresh)} existing headlines without alerting. "
              f"From now on you'll only hear about new ones.")
        return

    method = score(cfg, fresh)
    sent = 0
    for it in fresh:
        prio = _should_alert(cfg, store, it, sent) if it.importance != "skip" else 0
        if prio:
            dot = "🔴" if prio >= 4 else "🟡"
            tick = " ".join(it.tickers[:3]) or (it.themes[0].upper() if it.themes else "")
            arrow = VERDICT.get(it.direction, "").split(" ")[0]
            title = f"{dot} {arrow} {tick} · {it.source}".replace("  ", " ").strip()
            verdict = VERDICT.get(it.direction, "")
            if verdict and it.why:
                verdict += f" — {it.why}"
            body = f"{it.blurb}\n\n{it.title}" if it.blurb else it.title
            msg = f"{verdict}\n{body}" if verdict else body
            push(cfg, title, msg, priority=prio, tags=[ICON.get(it.source, "newspaper")],
                 click=it.link, dry_run=dry_run)
            sent += 1
        if not dry_run:
            store.save(it, alerted=bool(prio))
    counts = {k: sum(1 for i in fresh if i.importance == k) for k in ("high", "medium", "low", "skip")}
    print(f"  {len(fresh)} new items (scored by {method}): {counts}; {sent} alerts sent")


def daily_jobs(cfg: Config, store: Store) -> None:
    today = cfg.now().date().isoformat()
    if store.get("earnings_day") != today:
        n = sources.refresh_earnings(cfg, store)
        store.put("earnings_day", today)
        print(f"  refreshed earnings dates ({n} tickers)")
    now = cfg.now()
    h, m = map(int, cfg["schedule"]["brief_time"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    # only within 4 hours of brief time, so a late-day restart doesn't send a stale "morning" brief
    if now.weekday() < 5 and start <= now < start + timedelta(hours=4) \
            and store.get("brief_day") != today:
        print(f"  morning brief sent ({brief.run(cfg, store)})")


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["test", "check", "brief", "loop", "once"])
    ap.add_argument("--dry-run", action="store_true", help="print notifications instead of sending")
    args = ap.parse_args()
    cfg, store = Config(), Store()

    if args.command == "test":
        ok = push(cfg, "✅ Stock Radar connected", "If you can read this, alerts will reach your phone.",
                  priority=4, tags=["white_check_mark"], dry_run=args.dry_run)
        print("sent" if ok else "failed")
    elif args.command == "check":
        if store.get("earnings_day") is None:
            print("  first-time earnings refresh…")
            sources.refresh_earnings(cfg, store)
            store.put("earnings_day", cfg.now().date().isoformat())
        check(cfg, store, args.dry_run)
    elif args.command == "brief":
        if store.get("earnings_day") is None:
            sources.refresh_earnings(cfg, store)
            store.put("earnings_day", cfg.now().date().isoformat())
        print(f"brief written by {brief.run(cfg, store, args.dry_run)}")
    elif args.command == "once":
        print(f"[{cfg.now():%a %H:%M}] checking…")
        daily_jobs(cfg, store)
        check(cfg, store)
    elif args.command == "loop":
        print("Stock Radar running. Press Ctrl+C to stop.")
        while True:
            print(f"[{cfg.now():%a %H:%M}] checking…")
            try:
                cfg = Config()                       # picks up edits to config.yaml
                daily_jobs(cfg, store)
                check(cfg, store)
            except Exception:
                traceback.print_exc()
            weekend = cfg.now().weekday() >= 5
            time.sleep(60 * (30 if weekend else cfg["schedule"]["check_every_minutes"]))


if __name__ == "__main__":
    sys.exit(main())
