"""The morning brief: market snapshot, this week's events and earnings, overnight news, buzz."""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta

import yaml

from . import sources
from .core import REPORTS, ROOT, Config, Store
from .scorer import _client

RANK = {"high": 0, "medium": 1, "low": 2}


def gather(cfg: Config, store: Store) -> dict:
    today = cfg.now().date()
    week = today + timedelta(days=7)

    events = []
    ev_file = ROOT / "events.yaml"
    if ev_file.exists():
        for e in yaml.safe_load(ev_file.read_text()) or []:
            d = e["date"] if isinstance(e["date"], date) else date.fromisoformat(str(e["date"]))
            if today <= d <= week:
                events.append({"date": d.strftime("%a %b %d"), "time_pt": e.get("time", ""),
                               "event": e["event"], "impact": e.get("impact", "")})

    earnings = []
    for t, d, est in store.db.execute("SELECT ticker, date, eps_est FROM earnings ORDER BY date"):
        dd = date.fromisoformat(d)
        if today <= dd <= week:
            earnings.append({"ticker": t, "tier": cfg.tier(t), "date": dd.strftime("%a %b %d"),
                             "eps_estimate": round(est, 2) if est else None})

    try:
        snapshot = {k: {"last": round(p, 2), "chg_pct": round(c, 2)}
                    for k, (p, c) in sources.price_changes(cfg, cfg["snapshot"]).items()}
        movers = sources.price_changes(cfg, {t: cfg.yahoo(t) for t in cfg.tier_a})
        movers = [{"ticker": t, "chg_pct": round(c, 2)} for t, (p, c) in
                  sorted(movers.items(), key=lambda kv: -abs(kv[1][1]))[:6]]
    except Exception as e:
        print(f"[brief] prices unavailable: {e}", file=sys.stderr)
        snapshot, movers = {}, []

    news = [n for n in store.recent(hours=20) if n["importance"] in RANK]
    news.sort(key=lambda n: (RANK[n["importance"]], n["seen_at"]))
    news = [{"importance": n["importance"], "tickers": n["tickers"], "themes": n["themes"],
             "source": n["source"], "headline": n["title"], "summary": n["blurb"],
             "direction": n.get("direction") or "", "why": n.get("why") or ""} for n in news[:30]]

    buzz = [{"ticker": r["ticker"], "mentions": r["mentions"], "day_ago": r.get("mentions_24h_ago"),
             "on_watchlist": r["ticker"] in cfg.watchlist} for r in sources.reddit_top(10)]

    return {"date": today.strftime("%A %b %d, %Y"), "tilt": tilt(snapshot, news, cfg["snapshot"]),
            "snapshot_prev_close_vs_last": snapshot,
            "tier_a_biggest_moves": movers, "events_next_7_days": events,
            "earnings_next_7_days": earnings, "news_last_20h": news, "reddit_most_mentioned": buzz}


def tilt(snapshot: dict, news: list[dict], names: dict) -> dict:
    """Rule-of-thumb market tone plus which tickers/themes the news leans on, either way."""
    by_symbol = {sym: name for name, sym in names.items()}
    chg = lambda sym: snapshot.get(by_symbol.get(sym, sym), {}).get("chg_pct")
    idx = [c for c in (chg("SPY"), chg("QQQ")) if c is not None]
    avg, vix = (sum(idx) / len(idx) if idx else None), chg("^VIX")
    if avg is None:
        tone = "unknown"
    elif avg <= -0.5 or (vix or 0) >= 6:
        tone = "risk-off"
    elif avg >= 0.5 and (vix or 0) <= 0:
        tone = "risk-on"
    else:
        tone = "mixed / flat"

    score: dict[str, int] = {}
    for n in news:
        if n["importance"] not in ("high", "medium"):
            continue
        v = {"bullish": 1, "bearish": -1}.get(n.get("direction"), 0)
        w = 2 if n["importance"] == "high" else 1
        for k in (n["tickers"][:3] or [t.upper() for t in n["themes"][:1]]):
            score[k] = score.get(k, 0) + v * w
    bull = [k for k, v in sorted(score.items(), key=lambda kv: -kv[1]) if v > 0][:5]
    bear = [k for k, v in sorted(score.items(), key=lambda kv: kv[1]) if v < 0][:5]
    return {"market_tone": tone, "index_avg_chg_pct": round(avg, 2) if avg is not None else None,
            "vix_chg_pct": vix, "news_leans_bullish": bull, "news_leans_bearish": bear}


BRIEF_PROMPT = """Write this trader's morning brief from the JSON data. It's read on a phone
notification, so it must be short and scannable: plain text, no markdown tables, no ** bold.

Use these sections with emoji headers, skipping any that are empty:
🧭 Verdict (always first, 2-4 lines): the overall tone today (risk-on / risk-off / mixed) and why
   in a few words; which themes and Tier A names the news tilts bullish or bearish, with the
   reason. Use "tilt" plus the news "direction"/"why" fields, and include the day's biggest
   scheduled risk (FOMC, CPI, a Tier A earnings print). Say "no clear lean" when that's true.
   This is a read of the news flow, not buy/sell advice; don't predict exact prices.
📊 Market: one line on index/VIX/yield/BTC moves.
📅 Today & this week: events and earnings (Tier A first), with PT times.
📰 Overnight news: the 3-6 most important items, one line each, tickers first.
🔥 Themes & buzz: 1-3 lines on what's heating up (AI, memory, biotech, crypto…), including Reddit.

Hard limit 2000 characters. Facts only from the data; no buy/sell advice; no filler."""


def write(cfg: Config, data: dict) -> tuple[str, str]:
    client = _client()
    if client:
        try:
            resp = client.messages.create(
                model=cfg["models"]["brief"], max_tokens=4000, system=BRIEF_PROMPT,
                messages=[{"role": "user", "content": json.dumps(data, ensure_ascii=False, default=str)}],
                output_config={"effort": "low"},
            )
            if resp.stop_reason == "end_turn":
                return "".join(b.text for b in resp.content if b.type == "text").strip(), "claude"
            print(f"[brief] stop_reason={resp.stop_reason}; using template", file=sys.stderr)
        except Exception as e:
            print(f"[brief] Claude failed ({type(e).__name__}: {e}); using template", file=sys.stderr)
    return template(data), "template"


ARROW = {"bullish": "📈", "bearish": "📉", "mixed": "↔️"}


def template(d: dict) -> str:
    out = []
    t = d.get("tilt") or {}
    if t:
        line = f"🧭 Tone: {t['market_tone']}"
        if t.get("index_avg_chg_pct") is not None:
            line += f" (SPY/QQQ {t['index_avg_chg_pct']:+.1f}%"
            line += f", VIX {t['vix_chg_pct']:+.1f}%)" if t.get("vix_chg_pct") is not None else ")"
        out.append(line)
        if t["news_leans_bullish"]:
            out.append("📈 News leans bullish: " + ", ".join(t["news_leans_bullish"]))
        if t["news_leans_bearish"]:
            out.append("📉 News leans bearish: " + ", ".join(t["news_leans_bearish"]))
        if not (t["news_leans_bullish"] or t["news_leans_bearish"]):
            out.append("No clear lean in the news.")
        out.append("")
    snap = d["snapshot_prev_close_vs_last"]
    if snap:
        out.append("📊 " + " | ".join(f"{k} {v['chg_pct']:+.1f}%" for k, v in snap.items()))
    if d["tier_a_biggest_moves"]:
        out.append("Movers: " + ", ".join(f"{m['ticker']} {m['chg_pct']:+.1f}%" for m in d["tier_a_biggest_moves"]))
    if d["events_next_7_days"] or d["earnings_next_7_days"]:
        out.append("\n📅 This week")
        out += [f"• {e['date']} {e['time_pt']} — {e['event']}" for e in d["events_next_7_days"]]
        er = sorted(d["earnings_next_7_days"], key=lambda e: e["tier"] or "C")
        out += [f"• {e['date']} — {e['ticker']} earnings" for e in er]
    if d["news_last_20h"]:
        out.append("\n📰 News")
        for n in d["news_last_20h"][:8]:
            tick = ",".join(n["tickers"][:3])
            arrow = ARROW.get(n.get("direction"), "•")
            out.append(f"{arrow} {tick + ': ' if tick else ''}{n['summary'] or n['headline']}"[:160])
    hot = [b for b in d["reddit_most_mentioned"][:6]]
    if hot:
        out.append("\n🔥 Reddit: " + ", ".join(f"{b['ticker']} ({b['mentions']})" for b in hot))
    return "\n".join(out)


def run(cfg: Config, store: Store, dry_run: bool = False) -> str:
    from .notify import push
    data = gather(cfg, store)
    text, how = write(cfg, data)
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / f"brief-{cfg.now():%Y-%m-%d}.md").write_text(text + "\n")
    push(cfg, f"☀️ Morning brief · {cfg.now():%a %b %d}", text, priority=3, tags=["sunny"], dry_run=dry_run)
    if not dry_run:
        store.put("brief_day", cfg.now().date().isoformat())
    return how
