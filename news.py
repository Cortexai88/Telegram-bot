"""High-impact news calendar (ForexFactory weekly JSON). News ke waqt naye orders band aur pending orders hata do.
Format: [{"title": "...", "country": "USD", "date": "2026-12-02T08:30:00-05:00", "impact": "High"}, ...]"""
import datetime as dt
import json
import logging
import os
import time
import urllib.request

from net import urlopen
from storage import save_json

log = logging.getLogger("news")
URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CACHE = "news_cache.json"
REFRESH = 3 * 3600


class News:
    def __init__(self):
        self.events = []
        self.fetched = 0.0
        self.manual_until = 0.0          # mobile se "news pause"
        self.ok_at = os.path.getmtime(CACHE) if os.path.exists(CACHE) else 0.0   # aakhri kamyab download
        if os.path.exists(CACHE):
            try:
                self.events = self._parse(json.load(open(CACHE, encoding="utf-8")))
            except Exception:
                self.events = []

    @staticmethod
    def _parse(raw):
        out = []
        for e in raw or []:
            try:
                t = dt.datetime.fromisoformat(str(e["date"]).replace("Z", "+00:00")).astimezone(dt.timezone.utc)
            except (KeyError, ValueError):
                continue
            out.append({"title": e.get("title", ""), "country": str(e.get("country", "")).upper(),
                        "impact": str(e.get("impact", "")), "time": t})
        return out

    def refresh(self, force=False):
        if not force and time.time() - self.fetched < REFRESH:
            return
        self.fetched = time.time()
        try:
            req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 FxSignalBot"})
            raw = json.loads(urlopen(req, timeout=20).read())
            self.events = self._parse(raw)
            save_json(CACHE, raw)
            self.ok_at = time.time()
            log.info("News calendar loaded: %d high-impact USD events this week.",
                     len([e for e in self.events if e["impact"] == "High" and e["country"] == "USD"]))
        except Exception as e:
            self.fetched = time.time() - REFRESH + 600      # 10 min baad dobara try
            log.warning("News calendar unavailable (%s). Using cached data.", e)
            if time.time() - self.ok_at > 12 * 3600:
                # Purani (pichle hafte ki) list se news protection chup chaap band ho jati: user ko batao
                from alerts import alert
                alert("News calendar could not be loaded for 12+ hours. News protection may not work: "
                      "use 'News pause' on the web before big news.", key="newsdown", every=6 * 3600)

    def _relevant(self, currencies, impacts):
        return [e for e in self.events if e["country"] in currencies and e["impact"] in impacts]

    def active(self, before_min=30, after_min=30, currencies=("USD",), impacts=("High",)):
        """Abhi news window chal rahi ho to news ka naam, warna None."""
        if time.time() < self.manual_until:
            return "Manual news pause"
        now = dt.datetime.now(dt.timezone.utc)
        for e in self._relevant(currencies, impacts):
            if e["time"] - dt.timedelta(minutes=before_min) <= now <= e["time"] + dt.timedelta(minutes=after_min):
                return f'{e["country"]} {e["title"]} ({e["time"]:%H:%M} UTC)'
        return None

    def upcoming(self, n=5, currencies=("USD",), impacts=("High",)):
        now = dt.datetime.now(dt.timezone.utc)
        ev = sorted((e for e in self._relevant(currencies, impacts) if e["time"] >= now - dt.timedelta(hours=1)),
                    key=lambda e: e["time"])
        return [{"title": e["title"], "country": e["country"], "time_utc": e["time"].strftime("%Y-%m-%d %H:%M")}
                for e in ev[:n]]
