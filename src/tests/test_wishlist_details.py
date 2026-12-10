"""The Steam wishlist and the Steam store details on a game's page.

Steam's answers are scripted, so these run offline. Run from the ``src``
folder::

    python -m unittest discover -s tests
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

TEMP = tempfile.mkdtemp(prefix="nsgm-wishlist-test-")
os.environ["XDG_CONFIG_HOME"] = TEMP
os.environ["APPDATA"] = TEMP

from nsgm import library, steamstore, store  # noqa: E402


def steam(answers: dict):
    """A stand-in for Steam: the first key found in a requested URL decides the answer."""
    asked = []

    def get(url, timeout=steamstore.TIMEOUT):
        asked.append(url)
        for part, answer in answers.items():
            if part in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise steamstore.SteamStoreError("not scripted: " + url)
    return get, asked


WISHLIST = {"response": {"items": [
    {"appid": 1245620, "priority": 2, "date_added": 1700000000},
    {"appid": 1337520, "priority": 1, "date_added": 1710000000},
    {"appid": 999999, "priority": 0, "date_added": 1720000000},
]}}
NAMES = {"response": {"store_items": [
    {"appid": 1245620, "name": "ELDEN RING"},
    {"appid": 1337520, "name": "Risk of Rain Returns"},
    {"appid": 999999, "name": "Some Game Nobody Repacked"},
]}}
APPDETAILS = {"1337520": {"success": True, "data": {
    "name": "Risk of Rain Returns",
    "short_description": "Carefully designed &amp; remastered.",
    "about_the_game": "<p>Risk of Rain is back.</p><ul><li>New Survivors</li></ul>" + "x " * 900,
    "developers": ["Hopoo Games"], "publishers": ["Gearbox Publishing"],
    "genres": [{"description": "Action"}, {"description": "Indie"}],
    "categories": [{"id": 2, "description": "Single-player"}, {"id": 38, "description": "Online Co-op"},
                   {"id": 22, "description": "Steam Achievements"}],
    "controller_support": "full",
    "release_date": {"coming_soon": False, "date": "8 Nov, 2023"},
    "metacritic": {"score": 84},
    "screenshots": [{"id": i, "path_thumbnail": f"https://cdn/t{i}.jpg", "path_full": f"https://cdn/f{i}.jpg"}
                    for i in range(12)],
    "movies": [{"id": 1, "name": "Trailer", "thumbnail": "https://cdn/m.jpg",
                "mp4": {"480": "https://cdn/m480.mp4", "max": "https://cdn/mmax.mp4"}}],
    "pc_requirements": {
        "minimum": "<strong>Minimum:</strong><br><ul class=\"bb_ul\"><li><strong>OS:</strong> Windows 10<br></li>"
                   "<li><strong>Memory:</strong> 4 GB RAM</li></ul>",
        "recommended": "<strong>Recommended:</strong><br><ul><li><strong>Memory:</strong> 8 GB RAM</li></ul>"},
}}}
REVIEWS = {"success": 1, "query_summary": {"review_score_desc": "Very Positive", "total_positive": 940,
                                           "total_negative": 60, "total_reviews": 1000}}


class SteamStoreTests(unittest.TestCase):
    def test_wishlist_named_in_priority_order(self):
        get, asked = steam({"GetWishlist": WISHLIST, "GetItems": NAMES})
        with mock.patch.object(steamstore, "_get_json", get):
            items = steamstore.wishlist(76561198000000000)
        self.assertEqual([i["name"] for i in items],
                         ["Risk of Rain Returns", "ELDEN RING", "Some Game Nobody Repacked"])
        self.assertIn("steamid=76561198000000000", asked[0])
        self.assertEqual(sum("GetItems" in url for url in asked), 1)     # one request names them all

    def test_private_or_empty_is_an_empty_list(self):
        get, _ = steam({"GetWishlist": {"response": {}}})
        with mock.patch.object(steamstore, "_get_json", get):
            self.assertEqual(steamstore.wishlist(1), [])

    def test_names_failing_keeps_the_ids(self):
        get, _ = steam({"GetWishlist": WISHLIST, "GetItems": steamstore.SteamStoreError("down")})
        with mock.patch.object(steamstore, "_get_json", get):
            items = steamstore.wishlist(1)
        self.assertEqual(len(items), 3)
        self.assertTrue(all(i["name"] == "" for i in items))

    def test_details_are_trimmed(self):
        get, _ = steam({"appdetails": APPDETAILS, "appreviews": REVIEWS})
        with mock.patch.object(steamstore, "_get_json", get):
            page = steamstore.details(1337520)
        self.assertEqual(page["short"], "Carefully designed & remastered.")
        self.assertEqual(page["controller"], "full")
        self.assertEqual(page["features"], ["Single-player", "Online co-op"])
        self.assertEqual(len(page["shots"]), 8)
        self.assertEqual(page["movie"]["url"], "https://cdn/mmax.mp4")
        self.assertEqual(page["minimum"], ["OS: Windows 10", "Memory: 4 GB RAM"])
        self.assertEqual(page["recommended"], ["Memory: 8 GB RAM"])
        self.assertLessEqual(len(page["about"]), 1201)
        self.assertTrue(page["about"].startswith("Risk of Rain is back. New Survivors"))
        self.assertEqual(page["reviews"], {"label": "Very Positive", "total": 1000, "percent": 94})
        import json
        self.assertLess(len(json.dumps(page)), 6000, "a page's details stay a few KB")

    def test_find_app_only_takes_a_clear_match(self):
        search = {"items": [{"type": "app", "name": "DOOM Eternal", "id": 782330},
                            {"type": "app", "name": "DOOM", "id": 379720}]}
        get, _ = steam({"storesearch": search})
        with mock.patch.object(steamstore, "_get_json", get):
            self.assertEqual(steamstore.find_app("DOOM"), 379720)
            self.assertEqual(steamstore.find_app("Doom: The Dark Ages"), 0)

    def test_pages_are_remembered_in_memory_only(self):
        steamstore.PAGES.clear()
        get, asked = steam({"storesearch": {"items": [{"type": "app", "name": "Risk of Rain Returns",
                                                        "id": 1337520}]},
                            "appdetails": APPDETAILS, "appreviews": REVIEWS})
        with mock.patch.object(steamstore, "_get_json", get):
            first = steamstore.page_for("Risk of Rain Returns – v1.1.0".split(" –")[0])
            again = steamstore.page_for("Risk of Rain Returns")
        self.assertEqual(first, again)
        self.assertEqual(len(asked), 3)            # search, details, reviews: once
        cache = steamstore.MemoryCache(size=2)
        for key in "abc":
            cache.put(key, {"k": key})
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("c"), {"k": "c"})

    def test_a_steam_hiccup_is_not_remembered(self):
        steamstore.PAGES.clear()
        get, asked = steam({"storesearch": steamstore.SteamStoreError("Steam asks to slow down")})
        with mock.patch.object(steamstore, "_get_json", get):
            with self.assertRaises(steamstore.SteamStoreError):
                steamstore.page_for("Some Game")
            with self.assertRaises(steamstore.SteamStoreError):
                steamstore.page_for("Some Game")
        self.assertEqual(len(asked), 2)            # asked again, not cached as "nothing"


class StoreWishlistTests(unittest.TestCase):
    def setUp(self):
        library.save_settings({"store_wishlist": True, "store_steam_details": True})
        for path in (store._wishlist_path(), store._state_path()):
            try:
                path.unlink()
            except OSError:
                pass
        user = mock.Mock(id64=76561198000000000)
        user.name = "Tia"
        patch = mock.patch.object(store, "_steam_user", return_value=user)
        patch.start()
        self.addCleanup(patch.stop)

    def games(self):
        return [{"id": "g1", "name": "ELDEN RING: Deluxe Edition"}, {"id": "g2", "name": "Risk of Rain Returns"},
                {"id": "g3", "name": "DOOM Eternal"}]

    def sync(self, items):
        with mock.patch.object(steamstore, "wishlist", return_value=items):
            return store.sync_wishlist(force=True)

    def test_wished_games_are_marked_and_news_comes_once(self):
        data = self.sync([{"appid": 1245620, "name": "ELDEN RING", "added": 1, "priority": 1}])
        self.assertEqual(data["account"], "Tia")
        games = self.games()
        self.assertEqual(store._mark_wishes(games), [])      # the first look is not news
        self.assertEqual(games[0]["wish"], "steam")
        self.assertEqual(games[0]["steam_appid"], 1245620)
        self.assertNotIn("wish", games[2])
        # Later Risk of Rain Returns goes on the wishlist: that is news, once.
        self.sync([{"appid": 1245620, "name": "ELDEN RING", "added": 1, "priority": 1},
                   {"appid": 1337520, "name": "Risk of Rain Returns", "added": 2, "priority": 2}])
        self.assertEqual(store._mark_wishes(self.games()), ["Risk of Rain Returns"])
        self.assertEqual(store._mark_wishes(self.games()), [])
        summary = store.wishlist_summary([dict(g, wish="steam", wish_key=k) for g, k in
                                          [(self.games()[0], "elden ring"), (self.games()[1], "risk of rain returns")]])
        self.assertEqual((summary["count"], summary["available"], summary["missing"]), (2, 2, []))

    def test_wishing_here_and_unwishing(self):
        games = self.games()
        with mock.patch.object(store, "find_game", side_effect=lambda gid: next(g for g in games if g["id"] == gid)):
            self.assertEqual(store.toggle_wish("g3"), {"wished": True})
            marked = self.games()
            store._mark_wishes(marked)
            self.assertEqual(marked[2]["wish"], "here")
            self.assertEqual(store.toggle_wish("g3"), {"wished": False})
        marked = self.games()
        store._mark_wishes(marked)
        self.assertNotIn("wish", marked[2])

    def test_turned_off_marks_nothing_and_reads_nothing(self):
        library.save_settings({"store_wishlist": False})
        with mock.patch.object(steamstore, "wishlist") as read:
            store.sync_wishlist(force=True)
        read.assert_not_called()
        games = self.games()
        store._mark_wishes(games)
        self.assertFalse(any(g.get("wish") for g in games))

    def test_a_private_wishlist_is_explained_by_the_page(self):
        data = self.sync([])
        self.assertEqual(data["items"], [])
        self.assertEqual(data["error"], "")
        self.assertEqual(store.wishlist_summary([])["count"], 0)

    def test_game_page_uses_the_wishlist_app_id(self):
        self.sync([{"appid": 1337520, "name": "Risk of Rain Returns", "added": 1, "priority": 1}])
        with mock.patch.object(store, "find_game", return_value={"id": "g2", "name": "Risk of Rain Returns"}), \
                mock.patch.object(steamstore, "page_for", return_value={"appid": 1337520}) as page:
            self.assertEqual(store.game_more("g2"), {"appid": 1337520})
        page.assert_called_once_with("Risk of Rain Returns", 1337520)
        library.save_settings({"store_steam_details": False})
        with mock.patch.object(store, "find_game", return_value={"id": "g2", "name": "Risk of Rain Returns"}):
            self.assertEqual(store.game_more("g2"), {"off": True})


if __name__ == "__main__":
    unittest.main()
