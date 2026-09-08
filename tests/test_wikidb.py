"""The PCGamingWiki fallback: parsing, caching and the resolution chain.

Nothing here touches the network - the client is stubbed - so the suite stays
runnable offline and does not hammer someone else's wiki on every commit.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync.gamedb import GameDB, resolve_save_locations  # noqa: E402
from savesync.wikidb import (  # noqa: E402
    WikiCache,
    WikiClient,
    parse_saves,
    template_to_path,
)

# Real templates, copied from the pages they came from.
KENA = "{{Game data/saves|Windows|{{P|localappdata}}\\Kena\\Saved\\SaveGames\\}}"
LIVE_A_LIVE = (
    "{{Game data/saves|Windows|{{p|userprofile\\documents}}\\My Games\\LIVEALIVE"
    "\\Steam\\{{p|uid}}\\SaveGames\\}}"
)
EIYUDEN = (
    "{{Game data/saves|Windows|{{p|userprofile}}\\AppData\\LocalLow\\505 Games S_p_A"
    "\\EiyudenChronicle\\{{P|uid}}\\SaveData\\}}"
)
UNCHARTED = (
    "{{Game data/saves|Windows|{{p|userprofile}}\\Saved Games"
    "\\Uncharted Legacy of Thieves Collection\\users\\{{p|uid}}\\}}"
)
MS_STORE = (
    "{{Game data/saves|Microsoft Store|{{P|localappdata}}\\Packages"
    "\\39EA002F.DQXISWW_n746a19ndrrjg\\SystemAppData\\wgs\\}}"
)
STEAM_CLOUD = "{{Game data/saves|Windows|{{p|steam}}\\userdata\\{{p|uid}}\\1277400\\remote\\}}"
LINUX_ONLY = "{{Game data/saves|Linux|{{p|xdgdatahome}}/TwilitRealm/Dusklight/}}"


class ParsingTests(unittest.TestCase):
    def test_simple_windows_path(self):
        self.assertEqual(
            parse_saves(KENA), ["<winLocalAppData>/Kena/Saved/SaveGames"]
        )

    def test_user_id_segment_is_truncated_to_its_parent(self):
        # The account id differs between builds and devices, so the folder above
        # it - which is still the game's own - is what we sync.
        self.assertIn("<winMyGames>/LIVEALIVE/Steam", parse_saves(LIVE_A_LIVE))

    def test_storefront_suffix_also_offers_the_parent(self):
        # A non-Steam copy of the same game writes to a sibling of "Steam".
        self.assertEqual(
            parse_saves(LIVE_A_LIVE),
            ["<winMyGames>/LIVEALIVE/Steam", "<winMyGames>/LIVEALIVE"],
        )

    def test_paths_are_normalised_to_the_narrowest_placeholder(self):
        self.assertEqual(
            parse_saves(EIYUDEN),
            ["<winLocalAppDataLow>/505 Games S_p_A/EiyudenChronicle"],
        )
        self.assertEqual(
            parse_saves(UNCHARTED),
            ["<winSavedGames>/Uncharted Legacy of Thieves Collection/users"],
        )

    def test_microsoft_store_rows_are_skipped(self):
        # Containerised wgs storage cannot be synced as a plain folder.
        self.assertEqual(parse_saves(MS_STORE), [])

    def test_linux_rows_are_skipped(self):
        # A native Linux build has no Proton prefix to resolve against.
        self.assertEqual(parse_saves(LINUX_ONLY), [])

    def test_unresolvable_variables_are_dropped(self):
        # Steam's own userdata lives outside every prefix we can reach.
        self.assertEqual(parse_saves(STEAM_CLOUD), [])

    def test_wildcards_truncate_the_path(self):
        row = "{{Game data/saves|Windows|{{P|appdata}}\\Game\\Profile#\\slot*.sav}}"
        self.assertEqual(parse_saves(row), ["<winAppData>/Game"])

    def test_a_bare_profile_root_is_refused(self):
        # Syncing all of AppData would sweep up every game on the device.
        self.assertIsNone(template_to_path("{{P|appdata}}\\"))
        self.assertIsNone(template_to_path("{{P|userprofile}}"))

    def test_prose_and_footnotes_are_not_paths(self):
        self.assertIsNone(template_to_path("Save files are stored in the cloud"))
        self.assertIsNone(template_to_path("{{note|only on the Deluxe edition}}"))

    def test_markup_around_a_path_is_stripped(self):
        self.assertEqual(
            template_to_path("<code>{{P|appdata}}\\Balatro\\</code><ref>a source</ref>"),
            "<winAppData>/Balatro",
        )

    def test_nested_templates_do_not_end_the_row_early(self):
        # A non-greedy regex stops at the first inner "}}"; the parser must not.
        row = (
            "{{Game data/saves|Windows|{{P|localappdata}}\\A\\Saved"
            "|{{P|localappdata}}\\B\\Saved}}"
        )
        self.assertEqual(
            parse_saves(row),
            ["<winLocalAppData>/A/Saved", "<winLocalAppData>/B/Saved"],
        )

    def test_a_page_without_save_data_yields_nothing(self):
        self.assertEqual(parse_saves("{{Infobox game|developers=Someone}}"), [])

    def test_malformed_wikitext_does_not_raise(self):
        self.assertEqual(parse_saves("{{Game data/saves|Windows|{{P|appdata}}\\X"), [])


class StubClient(WikiClient):
    """A WikiClient that answers from a dict instead of the network."""

    def __init__(self, pages):
        super().__init__()
        self.pages = pages
        self.calls = []

    def find_saves(self, game_name):
        self.calls.append(game_name)
        return self.pages.get(game_name)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "wikicache.json"
        self.client = StubClient(
            {"Kena": ("Kena: Bridge of Spirits", ["<winLocalAppData>/Kena/Saved/SaveGames"])}
        )
        self.cache = WikiCache(self.path, client=self.client)

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_hit_is_stored_and_reloaded(self):
        self.assertIsNotNone(self.cache.fetch("kena", "Kena"))
        self.assertTrue(self.path.is_file())

        reopened = WikiCache(self.path, client=self.client)
        entry = reopened.entry("kena")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["saves"][0]["path"], "<winLocalAppData>/Kena/Saved/SaveGames")
        self.assertEqual(entry["page"], "Kena: Bridge of Spirits")

    def test_a_miss_is_cached_so_it_is_not_retried_every_sweep(self):
        self.assertIsNone(self.cache.fetch("nope", "Definitely Not A Game"))
        self.assertIsNone(self.cache.entry("nope"))
        self.assertFalse(self.cache.should_try("nope"))

    def test_an_expired_miss_is_tried_again(self):
        self.cache.fetch("nope", "Definitely Not A Game")
        self.cache._entries["nope"]["fetched"] = time.time() - (60 * 60 * 24 * 8)
        self.assertTrue(self.cache.should_try("nope"))

    def test_an_unseen_game_is_always_worth_a_look(self):
        self.assertTrue(self.cache.should_try("brand-new-game"))

    def test_as_db_feeds_the_resolution_chain(self):
        self.cache.fetch("kena", "Kena")
        self.assertIsNotNone(self.cache.as_db().lookup("kena"))
        self.assertEqual(len(self.cache), 1)

    def test_expired_hits_leave_the_db(self):
        self.cache.fetch("kena", "Kena")
        self.cache._entries["kena"]["fetched"] = time.time() - (60 * 60 * 24 * 40)
        self.assertIsNone(self.cache.as_db().lookup("kena"))
        self.assertIsNone(self.cache.entry("kena"))

    def test_a_corrupt_cache_file_degrades_to_empty(self):
        self.path.write_text("{ not json", encoding="utf-8")
        self.assertEqual(len(WikiCache(self.path, client=self.client)), 0)

    def test_the_cache_records_where_it_came_from(self):
        # The file must never be mistaken for part of the shipped database.
        self.cache.fetch("kena", "Kena")
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["source"], "pcgamingwiki.com")


class ResolutionChainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.roots = {"winAppData": self.root / "AppData/Roaming"}
        self.roots["winAppData"].mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _wiki_db(self, key, path):
        return GameDB({"games": {key: {"name": key, "saves": [{"path": path}]}}})

    def test_wiki_entry_is_used_when_the_curated_db_misses(self):
        save = self.roots["winAppData"] / "Whatever"
        save.mkdir()
        (save / "slot.sav").write_text("progress")

        found = resolve_save_locations(
            "Whatever", "whatever", GameDB({}), self.roots,
            wiki_db=self._wiki_db("whatever", "<winAppData>/Whatever"),
        )
        self.assertEqual(found[0].source, "wiki")
        self.assertEqual(Path(found[0].path), save)

    def test_the_curated_database_outranks_the_wiki(self):
        curated = self.roots["winAppData"] / "Curated"
        curated.mkdir()
        wiki = self.roots["winAppData"] / "FromWiki"
        wiki.mkdir()

        db = GameDB({"games": {"g": {"name": "G", "saves": [{"path": "<winAppData>/Curated"}]}}})
        found = resolve_save_locations(
            "G", "g", db, self.roots, wiki_db=self._wiki_db("g", "<winAppData>/FromWiki"),
        )
        self.assertEqual(found[0].source, "db")
        self.assertEqual(Path(found[0].path), curated)

    def test_wiki_rescues_a_curated_entry_that_no_longer_exists(self):
        wiki = self.roots["winAppData"] / "FromWiki"
        wiki.mkdir()
        (wiki / "slot.sav").write_text("progress")

        db = GameDB({"games": {"g": {"name": "G", "saves": [{"path": "<winAppData>/Gone"}]}}})
        found = resolve_save_locations(
            "G", "g", db, self.roots, wiki_db=self._wiki_db("g", "<winAppData>/FromWiki"),
        )
        self.assertEqual(found[0].source, "wiki")
        self.assertTrue(found[0].exists)

    def test_no_wiki_cache_behaves_exactly_as_before(self):
        found = resolve_save_locations("Unknown Game", "unknown-game", GameDB({}), self.roots)
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
