"""Thin client for the official AMC Theatres API (https://developers.amctheatres.com).

Requires a vendor key, sent in the ``X-AMC-Vendor-Key`` header.
Collections use a HAL-style envelope: ``_embedded`` holds the items and
``_links.next.href`` points to the next page.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import requests

BASE_URL = "https://api.amctheatres.com"


class AMCAPIError(RuntimeError):
    pass


class AMCClient:
    def __init__(self, vendor_key: str, timeout: float = 20.0):
        if not vendor_key:
            raise ValueError("An AMC vendor key is required for live data.")
        self.session = requests.Session()
        # strip whitespace/quotes that often sneak in when pasting into secrets or a shell
        vendor_key = vendor_key.strip().strip('"').strip("'").strip()
        self.session.headers.update({
            "X-AMC-Vendor-Key": vendor_key,
            "Accept": "application/json",
            "User-Agent": "amc-alist-planner/1.0 (+streamlit)",
        })
        self.timeout = timeout

    def _get(self, url: str, params: dict | None = None) -> dict[str, Any] | None:
        if url.startswith("/"):
            url = BASE_URL + url
        resp = self.session.get(url, params=params, timeout=self.timeout)
        if resp.status_code == 404:
            return None  # e.g. no showtimes for that theatre/date
        if resp.status_code in (401, 403):
            body = " ".join(resp.text.split())[:400] or "(empty response)"
            looks_like_html = "<html" in resp.text[:500].lower()
            hint = (
                "This looks like a firewall/bot block page, not an API answer — try from a "
                "different network, or ask AMC whether your key is restricted by IP."
                if looks_like_html else
                "Common causes: the key hasn't been approved/activated yet, it was copied with "
                "extra characters, or it isn't enabled for this endpoint."
            )
            raise AMCAPIError(
                f"AMC refused the request (HTTP {resp.status_code}) for {resp.url}.\n\n"
                f"AMC's response: {body}\n\n{hint}"
            )
        if not resp.ok:
            raise AMCAPIError(f"AMC API error {resp.status_code}: {resp.text[:300]}")
        return resp.json()

    def _get_all(self, path: str, embedded_key: str, page_size: int = 100) -> list[dict]:
        items: list[dict] = []
        data = self._get(path, params={"page-size": page_size, "page-number": 1})
        while data:
            items.extend((data.get("_embedded") or {}).get(embedded_key, []))
            nxt = ((data.get("_links") or {}).get("next") or {}).get("href")
            data = self._get(nxt) if nxt else None
        return items

    def theatres(self) -> list[dict]:
        """All active AMC theatres (a few hundred records)."""
        return self._get_all("/v2/theatres", "theatres")

    def showtimes(self, theatre_id: int | str, day: date) -> list[dict]:
        """All showtimes for a theatre on a date. AMC's date format is M-D-YYYY."""
        d = f"{day.month}-{day.day}-{day.year}"
        return self._get_all(f"/v2/theatres/{theatre_id}/showtimes/{d}", "showtimes")
