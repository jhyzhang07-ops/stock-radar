"""Shared pieces: settings, the local database, and ticker/theme matching."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REPORTS = ROOT / "reports"


# ── settings ─────────────────────────────────────────────────────────────

def load_env() -> None:
    """Read KEY=value lines from .env (if present) into the environment."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class Config:
    def __init__(self, path: Path = ROOT / "config.yaml"):
        self.raw = yaml.safe_load(path.read_text())
        ntfy = self.raw.setdefault("ntfy", {})
        if os.environ.get("NTFY_TOPIC"):               # secret topic from .env / GitHub secret
            ntfy["topic"] = os.environ["NTFY_TOPIC"]
        self.tz = ZoneInfo(self.raw.get("timezone", "America/Los_Angeles"))
        self.tier_a: dict[str, list[str]] = self.raw.get("tier_a") or {}
        self.tier_b: dict[str, list[str]] = self.raw.get("tier_b") or {}
        self.themes: dict[str, list[str]] = self.raw.get("themes") or {}
        self.yahoo_map: dict[str, str] = self.raw.get("yahoo_symbols") or {}

    def __getitem__(self, k):
        return self.raw[k]

    def get(self, k, default=None):
        return self.raw.get(k, default)

    @property
    def watchlist(self) -> dict[str, list[str]]:
        return {**self.tier_b, **self.tier_a}

    def tier(self, ticker: str) -> str | None:
        if ticker in self.tier_a:
            return "A"
        if ticker in self.tier_b:
            return "B"
        return None

    def yahoo(self, ticker: str) -> str:
        return self.yahoo_map.get(ticker, ticker)

    def now(self) -> datetime:
        return datetime.now(self.tz)


# ── news item ────────────────────────────────────────────────────────────

@dataclass
class Item:
    source: str
    title: str
    link: str = ""
    summary: str = ""
    published: str = ""
    tickers: list[str] = field(default_factory=list)
    themes: list[str] = field(default_factory=list)
    key: str = ""                 # dedupe key; defaults to the link or title
    hint: str = ""                # extra context for the scorer (e.g. price move)
    importance: str = ""          # high / medium / low / skip
    blurb: str = ""               # one-line summary written by the scorer
    direction: str = ""           # bullish / bearish / mixed / neutral: likely near-term read
    why: str = ""                 # short reason for the direction

    @property
    def id(self) -> str:
        basis = self.key or self.link or self.title
        return hashlib.sha1(f"{self.source}|{basis}".encode()).hexdigest()[:16]


# ── matching ─────────────────────────────────────────────────────────────

class Matcher:
    """Finds watchlist tickers and theme keywords mentioned in a piece of text."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.alias: list[tuple[re.Pattern, str]] = []
        word = lambda s: rf"(?<![A-Za-z]){re.escape(s)}(?![A-Za-z])"
        for t, names in cfg.watchlist.items():
            # Ticker symbols: case-sensitive. $NVDA and "(NASDAQ: NVDA)" always count;
            # a bare symbol only when 3+ letters and not an everyday word.
            pats = [rf"\${re.escape(t)}\b", rf"(?:NASDAQ|NYSE|Nasdaq|Cboe)[A-Za-z ]*:\s*{re.escape(t)}\b"]
            if len(t) >= 3 and t not in {"ARM", "CME", "VST", "STX", "BTC"}:
                pats.append(word(t))
            self.alias.append((re.compile("|".join(pats)), t))
            # Company names: any case.
            if names:
                self.alias.append((re.compile("|".join(word(n) for n in names), re.I), t))
        self.theme_pats = {
            th: re.compile("|".join(word(w) for w in words), re.I)
            for th, words in cfg.themes.items() if words
        }

    def tickers(self, text: str) -> list[str]:
        found = []
        for pat, t in self.alias:
            if t not in found and pat.search(text):
                found.append(t)
        return found

    def themes(self, text: str) -> list[str]:
        return [th for th, p in self.theme_pats.items() if p.search(text)]

    def tag(self, item: Item) -> Item:
        text = f"{item.title}\n{item.summary}"
        for t in self.tickers(text):
            if t not in item.tickers:
                item.tickers.append(t)
        for th in self.themes(text):
            if th not in item.themes:
                item.themes.append(th)
        return item


# ── local database ───────────────────────────────────────────────────────

class Store:
    def __init__(self, path: Path = DATA / "radar.db"):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS items(
            id TEXT PRIMARY KEY, source TEXT, title TEXT, link TEXT, summary TEXT,
            published TEXT, tickers TEXT, themes TEXT, importance TEXT, blurb TEXT,
            alerted INTEGER DEFAULT 0, seen_at TEXT);
        CREATE TABLE IF NOT EXISTS earnings(ticker TEXT PRIMARY KEY, date TEXT, eps_est REAL, fetched TEXT);
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        """)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(items)")}
        for col in ("direction", "why"):
            if col not in cols:
                self.db.execute(f"ALTER TABLE items ADD COLUMN {col} TEXT DEFAULT ''")

    def is_new(self, item: Item) -> bool:
        return self.db.execute("SELECT 1 FROM items WHERE id=?", (item.id,)).fetchone() is None

    def save(self, item: Item, alerted: bool) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO items(id, source, title, link, summary, published, tickers, themes,"
            " importance, blurb, alerted, seen_at, direction, why) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item.id, item.source, item.title, item.link, item.summary[:2000], item.published,
             json.dumps(item.tickers), json.dumps(item.themes), item.importance, item.blurb,
             int(alerted), datetime.now(timezone.utc).isoformat(), item.direction, item.why))
        self.db.commit()

    def recent(self, hours: float) -> list[dict]:
        cutoff = datetime.now(timezone.utc).timestamp() - hours * 3600
        rows = self.db.execute("SELECT * FROM items ORDER BY seen_at DESC").fetchall()
        cols = [d[0] for d in self.db.execute("SELECT * FROM items LIMIT 0").description]
        out = []
        for r in rows:
            d = dict(zip(cols, r))
            if datetime.fromisoformat(d["seen_at"]).timestamp() < cutoff:
                break
            d["tickers"], d["themes"] = json.loads(d["tickers"]), json.loads(d["themes"])
            out.append(d)
        return out

    def alerts_since(self, seconds: float) -> int:
        cutoff = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - seconds, timezone.utc).isoformat()
        return self.db.execute("SELECT COUNT(*) FROM items WHERE alerted=1 AND seen_at>=?", (cutoff,)).fetchone()[0]

    def get(self, k: str) -> str | None:
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    def put(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
        self.db.commit()

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
