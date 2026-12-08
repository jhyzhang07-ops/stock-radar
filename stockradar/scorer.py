"""Rates each news item: high / medium / low / skip, plus a direction read
(bullish / bearish / mixed / neutral) for the tickers it affects.

With a Claude API key, Claude Haiku reads the headlines in batches and judges them.
Without one, simple keyword rules do the job (free, but cruder).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from .core import Config, Item

BATCH = 25

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "importance": {"type": "string", "enum": ["high", "medium", "low", "skip"]},
                    "tickers": {"type": "array", "items": {"type": "string"}},
                    "summary": {"type": "string"},
                    "direction": {"type": "string", "enum": ["bullish", "bearish", "mixed", "neutral"]},
                    "why": {"type": "string"},
                },
                "required": ["id", "importance", "tickers", "summary", "direction", "why"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def _system(cfg: Config) -> str:
    return f"""You screen market news for a short-term US stock trader (day trades to a few days).
They want to hear about news early, before it's widely known, but hate noise.

Tier A (care most): {", ".join(cfg.tier_a)}
Tier B (care somewhat): {", ".join(cfg.tier_b)}
Themes they follow: {", ".join(cfg.themes)}

Rate every item:
- high: likely to move a Tier A stock 3%+ or the whole market/sector today. Earnings surprises, guidance
  changes, big deals/contracts, M&A, FDA decisions for a watched company, major regulatory or macro
  shocks, CEO exits, large price moves with a clear catalyst.
- medium: worth a look. Real company-specific news on the watchlist, analyst up/downgrades of Tier A
  names, notable theme news (AI spending, memory prices, crypto regulation, big drug approvals).
- low: background context for the morning brief only. Opinion pieces, recaps, "stocks to buy" lists,
  minor product news.
- skip: irrelevant, promotional, a ticker false match, or duplicates another item in the batch.

For each item return the tickers it actually affects (watchlist tickers when possible) and a
plain-English summary of at most 25 words saying what happened and why it matters.

Also give a direction: your read of how the market is likely to take this news for those tickers
over the next day or so (or for the market/theme if no ticker).
- bullish / bearish: the news clearly points one way (beat-and-raise, approval, big contract /
  miss, guidance cut, rejection, probe, dilutive offering).
- mixed: good and bad parts (e.g. beat but weak guidance), or the reaction hinges on details.
- neutral: no real directional content (scheduling notices, recaps, routine filings).
Judge the news, not your opinion of the stock; if a price move already happened, say whether the
news explains it. "why" is at most 12 words naming the deciding factor, e.g. "beat EPS but cut
Q1 revenue guide" or "CRL delays launch ~1 year". It's a news read, not buy/sell advice.
Return every id you were given exactly once."""


def _client():
    """Return an Anthropic client if credentials look available, else None."""
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
            or (Path.home() / ".config" / "anthropic").exists()):
        return None
    try:
        import anthropic
        return anthropic.Anthropic()
    except Exception as e:
        print(f"[scorer] Claude unavailable ({e}); using keyword rules", file=sys.stderr)
        return None


def score(cfg: Config, items: list[Item]) -> str:
    """Fill in item.importance / item.blurb. Returns which method was used."""
    if not items:
        return "none"
    client = _client()
    if client:
        try:
            for i in range(0, len(items), BATCH):
                _score_claude(cfg, client, items[i:i + BATCH])
            return "claude"
        except Exception as e:
            print(f"[scorer] Claude call failed ({type(e).__name__}: {e}); using keyword rules", file=sys.stderr)
    for it in items:
        _score_rules(cfg, it)
    return "rules"


def _score_claude(cfg: Config, client, batch: list[Item]) -> None:
    payload = [{"id": it.id, "source": it.source, "title": it.title, "summary": it.summary[:400],
                "matched_tickers": it.tickers, "matched_themes": it.themes, "note": it.hint}
               for it in batch]
    resp = client.messages.create(
        model=cfg["models"]["scorer"],
        max_tokens=8000,
        system=_system(cfg),
        messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if resp.stop_reason != "end_turn":
        raise RuntimeError(f"stop_reason={resp.stop_reason}")
    text = next(b.text for b in resp.content if b.type == "text")
    by_id = {r["id"]: r for r in json.loads(text)["items"]}
    for it in batch:
        r = by_id.get(it.id)
        if not r:
            _score_rules(cfg, it)
            continue
        it.importance, it.blurb = r["importance"], r["summary"]
        it.direction, it.why = r["direction"], r["why"]
        known = [t for t in r["tickers"] if t in cfg.watchlist]
        if known:
            it.tickers = known


# ── free fallback ────────────────────────────────────────────────────────

BIG = re.compile(r"\b(earnings|results|guidance|outlook|beats?|miss(es)?|acquir\w*|merger|buyout|"
                 r"downgrade[sd]?|upgrade[sd]?|FDA (approv|reject)\w*|halt\w*|lawsuit|probe|"
                 r"investigation|resign\w*|steps down|layoffs?|recall|contract|partnership|stake|"
                 r"8-K: (earnings|material|acquisition|executive))\b", re.I)
FLUFF = re.compile(r"\b(stocks? to (buy|watch)|should you|is it time|\d+ (reasons|stocks)|prediction|"
                   r"motley|millionaire|forever|retire)\b", re.I)


# The drug news that actually moves biotech stocks; designations, conferences etc. stay in the brief.
DRUG_BIG = re.compile(r"\b(FDA (approv\w*|reject\w*|clear\w*)|approves|approved|complete response|CRL|"
                      r"advisory committee (votes?|backs|rejects)|phase (3|III)\b.*\b(data|results|topline|"
                      r"endpoint|fail\w*|met|meets|miss\w*)|topline|primary endpoint)", re.I)


def _score_rules(cfg: Config, it: Item) -> None:
    text = f"{it.title} {it.summary}"
    tier_a = any(cfg.tier(t) == "A" for t in it.tickers)
    on_list = bool(it.tickers)
    opinion = it.title.rstrip().endswith("?") or re.match(r"(why|is|should|can|will|what|how)\b", it.title, re.I)
    if FLUFF.search(text) or (opinion and it.source not in ("Price move", "SEC 8-K")):
        it.importance = "low"
    elif it.source == "Price move":
        it.importance = "high" if tier_a else "medium"
    elif it.source == "Biotech news":
        if DRUG_BIG.search(it.title):
            it.importance = "high" if tier_a else "medium"
        else:
            it.importance = "medium" if on_list else "low"
    elif it.source == "SEC 8-K":
        it.importance = "high" if tier_a and BIG.search(text) else "medium"
    elif tier_a and BIG.search(text):
        it.importance = "high" if it.source in ("PR Newswire", "SEC 8-K") else "medium"
    elif on_list and BIG.search(text):
        it.importance = "medium"
    elif on_list or it.themes:
        it.importance = "low"
    else:
        it.importance = "skip"
    it.blurb = ""
    _direction_rules(it)


BULL = re.compile(r"\b(beats?|tops|topped|exceeds?|raise[sd]? ([\w-]+ ){0,3}(guidance|outlook|forecast)|record (revenue|sales|quarter)|"
                  r"upgrades?d?|FDA approv\w*|approval|wins?|awarded|contract|partnership|buybacks?|"
                  r"repurchase|surges?|soars?|jumps?|rall(y|ies)|spikes?|strong demand|price target raised|"
                  r"raises? price target|breakthrough|record high|all-time high|"
                  r"(met|meets|achieved?) (the |its )?(\w+ )?(primary )?endpoint|positive (topline|data|results)|"
                  r"approves|approved|clears)\b", re.I)
BEAR = re.compile(r"\b(miss(es|ed)?|falls? short|below estimates|cuts? ([\w-]+ ){0,3}(guidance|outlook|forecast)|"
                  r"lower[sd]? ([\w-]+ ){0,3}(guidance|outlook|forecast)|downgrades?d?|FDA reject\w*|complete response letter|"
                  r"CRL|recalls?|lawsuit|sued|probe|investigation|subpoena|charges|resigns?|steps down|"
                  r"layoffs?|plunges?|tumbles?|sinks?|slumps?|slides?|drops?|warns?|warning|delay(s|ed|ing)?|"
                  r"halt(s|ed)?|public offering|convertible notes|dilution|bankruptcy|export (ban|curbs|"
                  r"restrictions)|price target cut|cuts? price target|"
                  r"fail(s|ed)?|did not meet|missed (the |its )?(\w+ )?endpoint|discontinu\w*|clinical hold)\b", re.I)


def _direction_rules(it: Item) -> None:
    """Crude keyword read. Price moves just report their own direction."""
    if it.source == "Price move":
        up = " up " in it.title
        it.direction, it.why = ("bullish" if up else "bearish"), "price action; check the news for a catalyst"
        return
    text = f"{it.title} {it.summary[:300]}"
    bull = {m.group(0).lower() for m in BULL.finditer(text)}
    bear = {m.group(0).lower() for m in BEAR.finditer(text)}
    if bull and bear:
        it.direction = "mixed"
    elif bull:
        it.direction = "bullish"
    elif bear:
        it.direction = "bearish"
    else:
        it.direction = "neutral"
    words = sorted(bull) + sorted(bear)
    it.why = ("keywords: " + ", ".join(words[:4])) if words else ""
