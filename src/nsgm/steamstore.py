"""Steam's public store data: a wishlist, and what a game's store page shows.

Everything here works without a Steam login or Web API key:

- ``IWishlistService/GetWishlist`` gives the app ids on a wishlist, for any
  SteamID whose profile shows "Game details" publicly. A private profile
  and an empty wishlist look the same: an empty list.
- ``IStoreBrowseService/GetItems`` names those app ids, fifty at a time.
- ``store.steampowered.com/api/storesearch`` finds a game's app id by name,
  ``api/appdetails`` and ``appreviews`` give its store page.

Store details are trimmed to what the game page shows (a few KB) and kept
only in memory: a small, bounded cache, nothing written to disk. The
pictures and trailer are loaded by the page straight from Steam's servers;
the app's window runs in private mode, so its cache lives in memory too.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from functools import lru_cache
from html.parser import HTMLParser

API = "https://api.steampowered.com"
STORE = "https://store.steampowered.com"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) nsgm"
TIMEOUT = 12


class SteamStoreError(RuntimeError):
    pass


def _get_json(url: str, timeout: float = TIMEOUT):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            body = reply.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise SteamStoreError("Steam asks to slow down; trying again later.") from exc
        raise SteamStoreError(f"Steam answered {exc.code}.") from exc
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise SteamStoreError(f"Steam could not be reached ({exc}).") from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except ValueError as exc:
        raise SteamStoreError("Steam sent something that is not JSON.") from exc


# --------------------------------------------------------------------------
# telling whether two titles are the same game
# --------------------------------------------------------------------------

# Words that name an edition rather than a game: a repack of "Some Game
# Deluxe Edition" is the "Some Game" on a wishlist.
EDITION = re.compile(
    r"\b(?:digital\s+)?(?:deluxe|ultimate|complete|definitive|gold|premium|standard|special|"
    r"collectors|enhanced|anniversary|legendary|royal|launch|game of the year|goty)"
    r"\s+(?:edition|cut|version|bundle)\b"
    r"|\b(?:goty|game of the year|directors cut|final cut|deluxe)\b")


@lru_cache(maxsize=20000)
def title_key(name: str) -> str:
    """A title reduced to lowercase letters and digits, for comparing."""
    # Trade marks go first: NFKD would spell "™" out as "TM".
    text = re.sub("[\u2122\u00ae\u00a9\u2120]", "", name or "")
    # Every kind of apostrophe joins its word: "Assassin’s" is "Assassin's".
    text = re.sub("['`\u2018\u2019\u02bc]", "", text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@lru_cache(maxsize=20000)
def base_key(name: str) -> str:
    """``title_key`` without edition words ("Deluxe Edition", "GOTY", ...)."""
    key = EDITION.sub(" ", title_key(name))
    key = re.sub(r"\bedition\b\s*$", " ", key)
    return re.sub(r"\s+", " ", key).strip()


def keys_for(name: str) -> set[str]:
    """Every key a catalogue title answers to: its own, and without "+ extras".

    "Some Game + 3 DLCs + Bonus Soundtrack" is "Some Game". The part before
    a colon is not used: "Doom: The Dark Ages" is not the "Doom" on a
    wishlist, nor "Batman: Arkham Knight" a wished "Batman".
    """
    keys = {base_key(name), base_key(re.split(r"\s+\+\s+", name or "", maxsplit=1)[0])}
    keys.discard("")
    return keys


def same_game(wished: str, title: str) -> bool:
    return bool(base_key(wished)) and base_key(wished) in keys_for(title)


def match_names(names: list[str], wanted: dict[str, object]) -> dict[str, object]:
    """For each catalogue name, what in ``wanted`` (keyed by ``base_key``) it is."""
    out = {}
    for name in names:
        for key in keys_for(name):
            if key in wanted:
                out[name] = wanted[key]
                break
    return out


# --------------------------------------------------------------------------
# a wishlist
# --------------------------------------------------------------------------

def wishlist(steamid64: int) -> list[dict]:
    """The app ids on a public wishlist, highest priority first, with their names.

    ``[{"appid", "name", "added", "priority"}]``. Empty for an empty or a
    private wishlist: Steam does not say which.
    """
    data = _get_json(f"{API}/IWishlistService/GetWishlist/v1/?steamid={int(steamid64)}")
    items = (data.get("response") or {}).get("items") or []
    entries = []
    for item in items:
        try:
            appid = int(item.get("appid"))
        except (TypeError, ValueError):
            continue
        entries.append({"appid": appid, "name": "", "added": int(item.get("date_added") or 0),
                        "priority": int(item.get("priority") or 0)})
    entries.sort(key=lambda e: (e["priority"] or 1 << 30, -e["added"]))
    names = app_names([e["appid"] for e in entries])
    for entry in entries:
        entry["name"] = names.get(entry["appid"], "")
    return entries


def app_names(appids: list[int]) -> dict[int, str]:
    """Store names for app ids, fifty per request."""
    names: dict[int, str] = {}
    for start in range(0, len(appids), 50):
        batch = appids[start:start + 50]
        query = {"ids": [{"appid": a} for a in batch],
                 "context": {"language": "english", "country_code": "US", "steam_realm": 1},
                 "data_request": {"include_basic_info": False}}
        url = f"{API}/IStoreBrowseService/GetItems/v1/?input_json=" + urllib.parse.quote(
            json.dumps(query, separators=(",", ":")))
        try:
            data = _get_json(url)
        except SteamStoreError:
            continue                     # unnamed for now; named on the next check
        for item in (data.get("response") or {}).get("store_items") or []:
            try:
                appid = int(item.get("appid") or item.get("id"))
            except (TypeError, ValueError):
                continue
            if item.get("name"):
                names[appid] = str(item["name"])
    return names


# --------------------------------------------------------------------------
# a game's store page
# --------------------------------------------------------------------------

def find_app(name: str) -> int:
    """The app id of the Steam game with this title, or 0 when none is clearly it."""
    term = urllib.parse.quote(base_key(name) or name)
    data = _get_json(f"{STORE}/api/storesearch/?term={term}&l=english&cc=US")
    for item in data.get("items") or []:
        if item.get("type", "app") == "app" and same_game(str(item.get("name", "")), name):
            try:
                return int(item["id"])
            except (KeyError, TypeError, ValueError):
                continue
    return 0


class _Text(HTMLParser):
    """Store HTML (descriptions, requirements) as plain lines."""

    BREAKS = {"br", "p", "li", "ul", "ol", "div", "h1", "h2", "h3", "h4", "h5", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BREAKS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def plain_lines(markup: str) -> list[str]:
    parser = _Text()
    try:
        parser.feed(markup or "")
        parser.close()
    except Exception:
        return []
    text = html.unescape("".join(parser.parts))
    return [re.sub(r"\s+", " ", line).strip() for line in text.split("\n")
            if re.sub(r"\s+", " ", line).strip()]


def _requirements(block) -> list[str]:
    if not isinstance(block, str):
        return []
    lines = plain_lines(block)
    return [line for line in lines if line.rstrip(":").lower() not in ("minimum", "recommended")][:14]


FEATURES = {          # Steam category id -> what the page shows
    2: "Single-player", 1: "Multi-player", 49: "PvP", 36: "Online PvP", 47: "LAN PvP",
    9: "Co-op", 38: "Online co-op", 48: "LAN co-op", 24: "Split screen", 37: "Shared/split screen PvP",
    39: "Shared/split screen co-op", 31: "VR support",
}


def details(appid: int) -> dict:
    """What the game page shows from a Steam store page, a few KB in all."""
    data = _get_json(f"{STORE}/api/appdetails?appids={int(appid)}&l=english&cc=US")
    entry = (data or {}).get(str(appid)) or {}
    if not entry.get("success"):
        return {}
    app = entry.get("data") or {}
    shots = [{"thumb": s.get("path_thumbnail", ""), "full": s.get("path_full", "")}
             for s in (app.get("screenshots") or [])[:8] if s.get("path_full")]
    movie = {}
    for item in app.get("movies") or []:
        sources = item.get("mp4") or item.get("webm") or {}
        url = sources.get("max") or sources.get("480")
        if url:
            movie = {"thumb": item.get("thumbnail", ""), "url": url, "name": item.get("name", "")}
            break
    about = " ".join(plain_lines(app.get("about_the_game") or app.get("detailed_description") or ""))
    if len(about) > 1200:
        about = about[:1200].rsplit(" ", 1)[0] + "…"
    features = []
    for category in app.get("categories") or []:
        label = FEATURES.get(category.get("id"))
        if label and label not in features:
            features.append(label)
    pc = app.get("pc_requirements") or {}
    result = {
        "appid": int(appid),
        "name": app.get("name", ""),
        "short": html.unescape(app.get("short_description") or ""),
        "about": about,
        "developers": list(app.get("developers") or [])[:3],
        "publishers": list(app.get("publishers") or [])[:3],
        "genres": [g.get("description", "") for g in (app.get("genres") or [])][:5],
        "features": features,
        "controller": app.get("controller_support", "") or "",
        "released": ((app.get("release_date") or {}).get("date") or ""),
        "metacritic": int(((app.get("metacritic") or {}).get("score")) or 0),
        "shots": shots,
        "movie": movie,
        "minimum": _requirements(pc.get("minimum")) if isinstance(pc, dict) else [],
        "recommended": _requirements(pc.get("recommended")) if isinstance(pc, dict) else [],
        "reviews": {},
    }
    try:
        result["reviews"] = reviews(appid)
    except SteamStoreError:
        pass
    return result


def reviews(appid: int) -> dict:
    data = _get_json(f"{STORE}/appreviews/{int(appid)}?json=1&language=all&purchase_type=all"
                     "&num_per_page=0&filter=summary")
    summary = (data or {}).get("query_summary") or {}
    total = int(summary.get("total_reviews") or 0)
    positive = int(summary.get("total_positive") or 0)
    if not total:
        return {}
    return {"label": summary.get("review_score_desc", ""), "total": total,
            "percent": round(positive * 100 / total)}


class MemoryCache:
    """At most ``size`` entries, the least recently used dropped first. RAM only."""

    def __init__(self, size: int = 48, keep_misses: float = 600.0):
        self.size = size
        self.keep_misses = keep_misses
        self.items: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key: str):
        with self.lock:
            hit = self.items.get(key)
            if hit is None:
                return None
            when, value = hit
            if not value and time.time() - when > self.keep_misses:
                self.items.pop(key, None)      # a miss is looked up again after a while
                return None
            self.items.move_to_end(key)
            return value

    def put(self, key: str, value: dict) -> None:
        with self.lock:
            self.items[key] = (time.time(), value)
            self.items.move_to_end(key)
            while len(self.items) > self.size:
                self.items.popitem(last=False)

    def clear(self) -> None:
        with self.lock:
            self.items.clear()


PAGES = MemoryCache()


def page_for(name: str, appid: int = 0) -> dict:
    """Store details for a catalogue title, from memory when it was opened lately."""
    key = f"{appid}" if appid else base_key(name)
    cached = PAGES.get(key)
    if cached is not None:
        return cached
    found = appid or find_app(name)
    result = details(found) if found else {}
    PAGES.put(key, result)
    return result
