"""Push notifications through ntfy (https://ntfy.sh)."""
from __future__ import annotations

import requests

from .core import Config


def push(cfg: Config, title: str, message: str, priority: int = 3, tags: list[str] | None = None,
         click: str = "", dry_run: bool = False) -> bool:
    """priority: 5 = loud/urgent, 4 = high, 3 = normal, 2 = quiet, 1 = silent."""
    message = message.strip()
    if len(message.encode()) > 3900:                      # ntfy turns longer text into an attachment
        message = message.encode()[:3880].decode(errors="ignore") + "\n…"
    if dry_run:
        print(f"\n[ntfy p{priority}] {title}\n{message}\n{click}")
        return True
    if not cfg["ntfy"].get("topic"):
        print("[ntfy] no topic set: put NTFY_TOPIC=... in .env (or the GitHub secret)")
        return False
    body = {"topic": cfg["ntfy"]["topic"], "title": title, "message": message, "priority": priority}
    if tags:
        body["tags"] = tags
    if click:
        body["click"] = click
    try:
        r = requests.post(cfg["ntfy"]["server"].rstrip("/"), json=body, timeout=15)
        r.raise_for_status()
        return True
    except Exception as e:
        print(f"[ntfy] send failed: {e}")
        return False
