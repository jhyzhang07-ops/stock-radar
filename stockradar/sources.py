"""Free news sources. Each function returns a list of Items; failures are logged, never fatal."""
from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime, timezone

import feedparser
import requests

from .core import DATA, Config, Item, Store

TIMEOUT = 20
BROWSERISH = {"User-Agent": "Mozilla/5.0 (StockRadar personal news reader)"}


def _clean(text: str, limit: int = 600) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _feed(url: str, headers=None) -> list:
    r = requests.get(url, headers=headers or BROWSERISH, timeout=TIMEOUT)
    r.raise_for_status()
    return feedparser.parse(r.content).entries


# ── SEC EDGAR: 8-K filings (material company events) ─────────────────────

EIGHT_K_ITEMS = {
    "1.01": "material agreement", "1.02": "agreement terminated", "2.01": "acquisition/disposal completed",
    "2.02": "earnings results", "2.05": "restructuring/layoffs", "2.06": "impairment",
    "3.01": "delisting notice", "5.02": "executive/director change", "7.01": "Reg FD disclosure",
    "8.01": "other material event",
}


def _cik_map(cfg: Config) -> dict[str, str]:
    """CIK → ticker for the watchlist, cached for a week."""
    cache = DATA / "sec_tickers.json"
    DATA.mkdir(parents=True, exist_ok=True)
    if not cache.exists() or time.time() - cache.stat().st_mtime > 7 * 86400:
        r = requests.get("https://www.sec.gov/files/company_tickers.json",
                         headers={"User-Agent": cfg["sec_user_agent"]}, timeout=TIMEOUT)
        r.raise_for_status()
        cache.write_text(r.text)
    rows = json.loads(cache.read_text()).values()
    want = set(cfg.watchlist)
    return {str(r["cik_str"]).zfill(10): r["ticker"] for r in rows if r["ticker"] in want}


def edgar_8k(cfg: Config) -> list[Item]:
    ciks = _cik_map(cfg)
    url = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K"
           "&company=&dateb=&owner=include&start=0&count=100&output=atom")
    out = []
    for e in _feed(url, {"User-Agent": cfg["sec_user_agent"]}):
        m = re.search(r"\((\d{10})\)", e.title)
        if not m or m.group(1) not in ciks:
            continue
        ticker = ciks[m.group(1)]
        summary = _clean(e.get("summary", ""))
        items = [f"{k} {v}" for k, v in EIGHT_K_ITEMS.items() if f"Item {k}" in summary]
        what = "; ".join(items) or "see filing"
        out.append(Item(source="SEC 8-K", title=f"{ticker} filed an 8-K: {what}", link=e.link,
                        summary=summary, published=e.get("updated", ""), tickers=[ticker],
                        key=e.get("id", e.link)))
    return out


# ── Yahoo Finance headlines for the watchlist ────────────────────────────

def yahoo_news(cfg: Config) -> list[Item]:
    symbols = [cfg.yahoo(t) for t in cfg.watchlist]
    out = []
    for i in range(0, len(symbols), 10):
        chunk = ",".join(symbols[i:i + 10])
        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={chunk}&region=US&lang=en-US"
        for e in _feed(url):
            out.append(Item(source="Yahoo Finance", title=e.title, link=e.link,
                            summary=_clean(e.get("summary", "")), published=e.get("published", "")))
        time.sleep(0.5)
    return out


# ── Press release wire (companies announce here first) ───────────────────

def press_releases(cfg: Config) -> list[Item]:
    out = []
    for e in _feed("https://www.prnewswire.com/rss/news-releases-list.rss"):
        if "/news-releases/" not in e.link:          # skips non-English editions
            continue
        out.append(Item(source="PR Newswire", title=e.title, link=e.link,
                        summary=_clean(e.get("summary", "")), published=e.get("published", "")))
    return out


# ── FDA press announcements ──────────────────────────────────────────────

BIOTECH_FEEDS = {
    "BioPharma Dive": "https://www.biopharmadive.com/feeds/news/",
    "Endpoints": "https://endpts.com/feed/",
    "STAT": "https://www.statnews.com/feed/",
    "PR Newswire health": "https://www.prnewswire.com/rss/health-latest-news/health-latest-news-list.rss",
}
# Drug catalysts worth knowing about: FDA decisions, pivotal trial readouts, big pharma deals.
DRUG = re.compile(r"\b(FDA|PDUFA|approv\w*|complete response|CRL|advisory committee|adcomm|"
                  r"phase (2|3|II|III)|pivotal|topline|primary endpoint|trial (data|results)|"
                  r"breakthrough therapy|label expansion|acquir\w*|buyout|licens\w*)\b", re.I)


def biotech_news(cfg: Config) -> list[Item]:
    """Drug-catalyst headlines from biotech news sites and company press releases.
    (FDA's own feed blocks cloud servers, so this replaces it.)"""
    out = []
    for name, url in BIOTECH_FEEDS.items():
        try:
            entries = _feed(url, BROWSERISH)
        except Exception as e:
            print(f"  ! {name}: {type(e).__name__}: {e}")
            continue
        for e in entries:
            title, summary = e.title, _clean(e.get("summary", ""))
            if not DRUG.search(title):
                continue
            out.append(Item(source="Biotech news", title=title, link=e.link, summary=summary,
                            published=e.get("published", ""), themes=["biotech"], hint=f"via {name}"))
    return out


# ── Hacker News front page (tech/AI buzz) ────────────────────────────────

def hacker_news(cfg: Config) -> list[Item]:
    r = requests.get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=40", timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for h in r.json()["hits"]:
        link = h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}"
        out.append(Item(source="Hacker News", title=h.get("title") or "", link=link,
                        summary=f"{h.get('points', 0)} points, {h.get('num_comments', 0)} comments",
                        key=h["objectID"]))
    return out


# ── Reddit buzz (via ApeWisdom, which counts ticker mentions across stock subreddits) ──

def reddit_buzz(cfg: Config) -> list[Item]:
    r = requests.get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/1", timeout=TIMEOUT)
    r.raise_for_status()
    today = datetime.now(cfg.tz).date().isoformat()
    out = []
    for x in r.json()["results"]:
        t = x["ticker"]
        if t not in cfg.watchlist:
            continue
        now, before = int(x["mentions"]), int(x.get("mentions_24h_ago") or 0)
        if now >= 40 and now >= 3 * max(before, 1):
            out.append(Item(source="Reddit buzz", tickers=[t], key=f"{t}-{today}",
                            title=f"{t} Reddit mentions spiking: {now} today vs {before} a day ago ({now / max(before, 1):.1f}x)",
                            link=f"https://apewisdom.io/stocks/{t}/",
                            hint="Retail chatter spike; matters only if paired with news or a price move."))
    return out


def reddit_top(limit: int = 10) -> list[dict]:
    """Most-mentioned tickers on stock subreddits right now (for the morning brief)."""
    try:
        r = requests.get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/1", timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()["results"][:limit]
    except Exception:
        return []


# ── Big price moves on the watchlist ─────────────────────────────────────

def price_changes(cfg: Config, symbols: dict[str, str]) -> dict[str, tuple[float, float]]:
    """{label: (last price, % change vs previous close)}"""
    import yfinance as yf
    ys = list(dict.fromkeys(symbols.values()))
    df = yf.download(ys, period="7d", interval="1d", progress=False, auto_adjust=False)["Close"]
    out = {}
    for label, y in symbols.items():
        try:
            s = (df[y] if len(ys) > 1 else df).dropna()
            if len(s) >= 2:
                out[label] = (float(s.iloc[-1]), (float(s.iloc[-1]) / float(s.iloc[-2]) - 1) * 100)
        except Exception:
            pass
    return out


def price_moves(cfg: Config) -> list[Item]:
    th = float(cfg.get("price_move_alert_pct", 4))
    moves = price_changes(cfg, {t: cfg.yahoo(t) for t in cfg.watchlist})
    today = datetime.now(cfg.tz).date().isoformat()
    out = []
    for t, (px, pct) in moves.items():
        need = th if cfg.tier(t) == "A" else th * 2
        if abs(pct) < need:
            continue
        bucket = int(abs(pct) // need) * (1 if pct > 0 else -1)   # alerts again if the move doubles
        word = "up" if pct > 0 else "down"
        out.append(Item(source="Price move", tickers=[t], key=f"{t}-{today}-{bucket}",
                        title=f"{t} is {word} {abs(pct):.1f}% today (${px:,.2f})",
                        link=f"https://finance.yahoo.com/quote/{cfg.yahoo(t)}",
                        hint=f"Price move {pct:+.1f}% vs previous close."))
    return out


# ── Earnings calendar (refreshed once a day) ─────────────────────────────

NO_EARNINGS = {"QQQ", "SPY", "SMH", "XBI", "IWM", "IBIT", "BTC"}   # ETFs / crypto


def refresh_earnings(cfg: Config, store: Store) -> int:
    import logging
    import yfinance as yf
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    n = 0
    for t in cfg.watchlist:
        if t in NO_EARNINGS:
            continue
        try:
            cal = yf.Ticker(cfg.yahoo(t)).calendar or {}
            dates = cal.get("Earnings Date") or []
            if dates:
                store.db.execute("INSERT OR REPLACE INTO earnings VALUES(?,?,?,?)",
                                 (t, dates[0].isoformat(), cal.get("Earnings Average"),
                                  datetime.now(timezone.utc).isoformat()))
                n += 1
        except Exception:
            pass
        time.sleep(0.3)
    store.db.commit()
    return n


ALL_SOURCES = {
    "SEC 8-K": edgar_8k,
    "Yahoo Finance": yahoo_news,
    "PR Newswire": press_releases,
    "Biotech news": biotech_news,
    "Hacker News": hacker_news,
    "Reddit buzz": reddit_buzz,
    "Price move": price_moves,
}
