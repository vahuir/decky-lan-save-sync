"""Detection of installed Steam games that have no Steam Cloud support."""

import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import appinfo, paths  # noqa: E402
from savesync.appinfo import AppInfoReader, parse_shard, parse_single, supports_cloud  # noqa: E402
from savesync.gamedb import GameDB  # noqa: E402
from savesync.identity import STEAM64_BASE  # noqa: E402
from savesync.provider import GameProvider  # noqa: E402
from savesync.shortcuts import Shortcut  # noqa: E402
from savesync.state import Store  # noqa: E402
from savesync.steamapps import load_cloudless_games, load_launch_options  # noqa: E402

CLOUD_UFS = {"quota": 1000000, "maxnumfiles": 10}


def app(app_id, name, app_type="Game", advertised=False, ufs=None, oslist="windows"):
    common = {"name": name, "type": app_type, "oslist": oslist}
    if advertised:
        common["category"] = {"category_2": 1, "category_23": 1}
    tree = {"appid": app_id, "common": common}
    if ufs is not None:
        tree["ufs"] = ufs
    return {"appinfo": tree}


APPS = {
    10: app(10, "Cloudless"),
    20: app(20, "Cloudy", advertised=True, ufs=CLOUD_UFS),
    30: app(30, "Quiet Cloud", ufs={"quota": "100000000000", "maxnumfiles": 10}),
    40: app(40, "Proton", app_type="Tool"),
    50: app(50, "Native", app_type="game", oslist="windows,linux"),
}


def encode(tree, strings=None):
    out = b""
    for key, value in tree.items():
        if strings is None:
            name = key.encode() + b"\0"
        else:
            if key not in strings:
                strings.append(key)
            name = struct.pack("<I", strings.index(key))
        if isinstance(value, dict):
            out += b"\x00" + name + encode(value, strings)
        elif isinstance(value, str):
            out += b"\x01" + name + value.encode() + b"\0"
        else:
            out += b"\x02" + name + struct.pack("<i", value)
    return out + b"\x08"


def build_single(apps, magic):
    strings = [] if magic == appinfo.MAGIC_V29 else None
    body = b""
    for app_id, tree in apps.items():
        record = b"\0" * 40
        if magic != appinfo.MAGIC_V27:
            record += b"\0" * 20
        record += encode(tree, strings)
        body += struct.pack("<II", app_id, len(record)) + record
    body += struct.pack("<I", 0)
    header = struct.pack("<II", magic, 1)
    if strings is None:
        return header + body
    table = struct.pack("<I", len(strings)) + b"".join(s.encode() + b"\0" for s in strings)
    return header + struct.pack("<q", len(header) + 8 + len(body)) + body + table


def build_shard(apps, suffixes=None):
    strings, index, data = [], b"", b""
    for app_id, tree in apps.items():
        blob = b"\0" * 20 + encode(tree, strings)
        index += struct.pack("<4I", app_id, len(data), len(blob), 0x40) + b"\0" * 62
        # Seen on a live install: one record in 5518 carried a country code.
        index += (suffixes or {}).get(app_id, b"") + b"\0" + b"\0"
        data += blob
    table = b"".join(s.encode() + b"\0" for s in strings)
    header = struct.pack(
        "<11I", appinfo.MAGIC_SHARDED, 1, 0, 256, len(apps),
        len(index), len(strings), len(table), len(data), 0, 0,
    )
    return header + index + table + data


class CloudRuleTests(unittest.TestCase):
    def check(self, tree):
        return supports_cloud(tree["appinfo"])

    def test_advertised_or_provisioned_counts_as_cloud(self):
        self.assertTrue(self.check(APPS[20]))
        self.assertTrue(self.check(APPS[30]))

    def test_no_cloud_section(self):
        self.assertFalse(self.check(APPS[10]))

    def test_leftover_section_without_storage_is_not_cloud(self):
        self.assertFalse(self.check(app(1, "X", ufs={"hidecloudui": 1})))
        self.assertFalse(self.check(app(1, "X", ufs={"quota": 0, "maxnumfiles": 5})))


class FormatTests(unittest.TestCase):
    def check(self, found):
        self.assertEqual(set(found), set(APPS))
        self.assertEqual(found[10].name, "Cloudless")
        self.assertEqual([a for a in found if not found[a].has_cloud], [10, 40, 50])
        self.assertEqual(found[40].app_type, "tool")
        self.assertTrue(found[50].has_linux_build)

    def test_single_file_versions(self):
        for magic in (appinfo.MAGIC_V27, appinfo.MAGIC_V28, appinfo.MAGIC_V29):
            with self.subTest(hex(magic)):
                self.check(parse_single(build_single(APPS, magic), set(APPS)))

    def test_shard(self):
        self.check(parse_shard(build_shard(APPS), set(APPS)))

    def test_shard_with_variable_length_record(self):
        self.check(parse_shard(build_shard(APPS, {20: b"JP"}), set(APPS)))

    def test_only_wanted_apps_are_returned(self):
        self.assertEqual(set(parse_shard(build_shard(APPS), {10, 999})), {10})

    def test_stub_without_details_is_unknown(self):
        self.assertEqual(parse_shard(build_shard({7: {"appinfo": {"appid": 7}}}), {7}), {})

    def test_damaged_shard_is_rejected(self):
        with self.assertRaises(appinfo.AppInfoError):
            parse_shard(build_shard(APPS)[:-5], set(APPS))


class SteamTree(unittest.TestCase):
    """A fake Steam install with every app in APPS installed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.steam = self.root / "steam"
        self.steamapps = self.steam / "steamapps"
        self.steamapps.mkdir(parents=True)
        for app_id, tree in APPS.items():
            self.install(app_id, tree["appinfo"]["common"]["name"])
        self.shard = self.steam / "appcache" / "appinfo" / "appinfo_00.vdf"
        self.shard.parent.mkdir(parents=True)
        self.shard.write_bytes(build_shard(APPS))
        self.logs = []

    def install(self, app_id, name):
        (self.steamapps / f"appmanifest_{app_id}.acf").write_text(
            f'"AppState"\n{{\n"appid" "{app_id}"\n"name" "{name}"\n'
            f'"installdir" "{name}"\n"LastPlayed" "5"\n}}\n',
            encoding="utf-8",
        )

    def write_launch_options(self, user, app_id, options, played):
        config = self.steam / "userdata" / user / "config"
        config.mkdir(parents=True, exist_ok=True)
        escaped = options.replace("\\", "\\\\").replace('"', '\\"')
        (config / "localconfig.vdf").write_text(
            '"UserLocalConfigStore" { "Software" { "Valve" { "Steam" { "apps" { '
            f'"{app_id}" {{ "LastPlayed" "{played}" "LaunchOptions" "{escaped}" }}'
            " } } } } }",
            encoding="utf-8",
        )

    def games(self, reader=None):
        reader = reader or AppInfoReader(self.logs.append)
        return load_cloudless_games(self.steam, [self.steam], reader, self.logs.append)


class EnumerationTests(SteamTree):
    def test_only_games_without_cloud(self):
        games = self.games()
        self.assertEqual([g.app_id for g in games], [10, 50])
        self.assertEqual(games[0].install_dir, self.steamapps / "common" / "Cloudless")

    def test_unknown_app_is_left_alone(self):
        self.install(99, "Mystery")
        self.assertNotIn(99, [g.app_id for g in self.games()])
        self.assertTrue(any("Mystery" in line for line in self.logs))

    def test_missing_or_corrupt_metadata_yields_nothing(self):
        self.shard.write_bytes(b"garbage")
        self.assertEqual(self.games(), [])
        self.shard.unlink()
        self.assertEqual(self.games(), [])

    def test_old_single_file(self):
        self.shard.unlink()
        (self.steam / "appcache" / "appinfo.vdf").write_bytes(
            build_single(APPS, appinfo.MAGIC_V29)
        )
        self.assertEqual([g.app_id for g in self.games()], [10, 50])

    def test_reader_notices_changes(self):
        reader = AppInfoReader()
        self.assertEqual(len(self.games(reader)), 2)
        self.shard.write_bytes(build_shard({**APPS, 10: app(10, "Cloudless", ufs=CLOUD_UFS)}))
        self.assertEqual([g.app_id for g in self.games(reader)], [50])

    def test_launch_options_of_the_latest_player_win(self):
        self.write_launch_options("111", 10, "NEW=1 %command%", played=9)
        self.write_launch_options("222", 10, "OLD=1 %command%", played=3)
        self.assertEqual(load_launch_options(self.steam), {10: "NEW=1 %command%"})


GAME, NATIVE = "111.steam-10", "111.steam-50"


class ProviderTests(SteamTree):
    """The Linux side, where a Steam game lives in its own prefix."""

    def setUp(self):
        super().setUp()
        for target in (
            mock.patch.object(paths, "IS_WINDOWS", False),
            mock.patch.object(paths, "IS_MAC", False),
            mock.patch.object(paths, "find_steam_root", lambda: self.steam),
        ):
            target.start()
            self.addCleanup(target.stop)
        (self.steam / "userdata" / "111").mkdir(parents=True)
        self.store = Store(self.root / "state.json", "linux")
        self.provider = GameProvider(self.store, GameDB(), logger=self.logs.append)

    def make_save(self, compat_dir):
        save = compat_dir / "pfx/drive_c/users/steamuser/AppData/Roaming/Cloudless"
        save.mkdir(parents=True)
        (save / "slot1.sav").write_text("x")
        return save

    def test_resolves_save_in_the_games_prefix(self):
        save = self.make_save(self.steamapps / "compatdata" / "10")
        entry = self.provider.get(GAME)
        self.assertEqual((entry.origin, entry.save_path), ("steam", str(save)))
        self.assertEqual(entry.to_dict()["origin"], "steam")

    def test_honours_a_redirected_prefix(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        moved = self.root / "moved"
        save = self.make_save(moved)
        self.write_launch_options(
            "111", 10, f'STEAM_COMPAT_DATA_PATH="{moved.as_posix()}" %command%', played=1
        )
        entry = self.provider.get(GAME)
        self.assertEqual(entry.prefix_source, "launch_options")
        self.assertEqual(Path(entry.save_path), save)

    def test_native_game_explains_itself_and_accepts_a_manual_folder(self):
        entry = self.provider.get(NATIVE)
        self.assertFalse(entry.is_resolved)
        self.assertIn("Linux version", entry.unresolved_reason)

        folder = self.root / "native-saves"
        folder.mkdir()
        self.store.set_manual_path(NATIVE, str(folder))
        entry = self.provider.get(NATIVE, refresh=True)
        self.assertEqual((entry.save_path, entry.save_source), (str(folder), "manual"))

    def test_manual_folder_is_checked_and_forgets_the_last_sync(self):
        save = self.make_save(self.steamapps / "compatdata" / "10")
        self.store.record_sync(GAME, "pc", "digest", "upload")
        for bad in (save.parent, self.steam, self.root / "missing", Path("relative")):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.provider.set_manual_path(GAME, str(bad))
        self.assertEqual(self.store.last_sync_digest(GAME, "pc"), "digest")

        other = self.root / "other"
        other.mkdir()
        self.provider.set_manual_path(GAME, str(other))
        self.assertEqual(self.provider.get(GAME).save_path, str(other))
        self.assertIsNone(self.store.last_sync_digest(GAME, "pc"))

        self.provider.set_manual_path(GAME, "")
        self.assertEqual(self.provider.get(GAME).save_path, str(save))

    def test_browsing_a_save_shows_what_is_left_out(self):
        save = self.make_save(self.steamapps / "compatdata" / "10")
        (save / "Config").mkdir()
        (save / "Config" / "video.ini").write_text("1234")
        (save / "Logs").mkdir()
        (save / "Logs" / "a.log").write_text("never synced")
        self.provider.set_rules(GAME, ["Config\\"])

        listing = self.provider.browse_save(GAME)
        self.assertEqual(
            [(i["path"], i["is_folder"], i["size"], i["rule"]) for i in listing["items"]],
            [("Config", True, 4, "Config/"), ("slot1.sav", False, 1, "")],
        )
        self.assertEqual(listing["rules"], ["Config/"])
        inside = self.provider.browse_save(GAME, "Config")
        self.assertEqual(inside["items"][0]["path"], "Config/video.ini")
        self.assertEqual(set(self.provider.manifest(GAME).files), {"slot1.sav"})
        with self.assertRaises(ValueError):
            self.provider.browse_save(GAME, "../..")

    def test_lookup_by_app_id_ignores_cloud_games(self):
        self.assertEqual(self.provider.get_steam_app(10).game_key, GAME)
        self.assertIsNone(self.provider.get_steam_app(20))

    # -- several Steam users -------------------------------------------------

    def played(self, user, at):
        self.write_launch_options(user, 10, "", played=at)

    def sign_in(self, user, name="Ana"):
        config = self.steam / "config"
        config.mkdir(exist_ok=True)
        (config / "loginusers.vdf").write_text(
            f'"users" {{ "{int(user) + STEAM64_BASE}" '
            f'{{ "PersonaName" "{name}" "timestamp" "5" }} }}',
            encoding="utf-8",
        )

    def game(self):
        return self.provider.get_steam_app(10, refresh=True)

    def test_a_save_belongs_to_the_last_user_who_played(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.played("111", 5)
        self.played("222", 9)
        self.sign_in("222", "Luis")
        entry = self.game()
        self.assertEqual((entry.game_key, entry.user_name), ("222.steam-10", "Luis"))
        self.assertTrue(entry.is_resolved)

    def test_another_users_save_is_left_alone(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.played("111", 9)
        self.played("222", 5)
        self.sign_in("222")
        entry = self.game()
        self.assertEqual(entry.game_key, GAME)
        self.assertEqual((entry.is_resolved, entry.other_user), (False, True))
        self.assertTrue(self.provider.manifest(entry.game_key).is_empty)

    def test_nobodys_save_is_left_alone(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.played("111", 0)
        self.played("222", 0)
        self.sign_in("222")
        self.assertFalse(self.game().is_resolved)
        self.assertIn("Play it once", self.game().unresolved_reason)

    def test_taking_over_a_save_forgets_what_was_synced_before(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.played("111", 9)
        self.played("222", 5)
        self.sign_in("222")
        self.store.record_sync("222.steam-10", "pc", "digest", "upload")
        # Steam has not written the new play time down yet.
        self.assertTrue(self.provider.note_opened(self.game()))
        entry = self.game()
        self.assertEqual((entry.game_key, entry.is_resolved), ("222.steam-10", True))
        self.assertIsNone(self.store.last_sync_digest("222.steam-10", "pc"))
        self.assertTrue(self.store.history_forgotten("222.steam-10", "pc"))
        self.assertFalse(self.provider.note_opened(entry))

    def test_switching_users_is_noticed_without_a_rescan(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.assertTrue(self.provider.get_steam_app(10).is_resolved)
        self.provider.users.reported = "222"
        self.assertFalse(self.provider.get_steam_app(10).is_resolved)

    # -- ids -----------------------------------------------------------------

    def test_what_was_stored_by_name_is_kept(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.store.set_game_auto_sync("cloudless", False)
        self.store.set_game_rules("cloudless", ["*.ini"])
        self.store.record_sync("cloudless", "pc", "digest", "upload")
        self.assertFalse(self.provider.get(GAME).auto_sync)
        self.assertEqual(self.provider.rules_for(GAME), ("*.ini",))
        self.assertEqual(self.store.last_sync_digest(GAME, "pc"), "digest")
        self.assertEqual(self.store.held_versions(GAME), ["digest"])
        self.assertFalse(self.store.history_forgotten(GAME, "pc"))
        # Only once: the old record must not come back over newer choices.
        self.store.set_game_auto_sync(GAME, True)
        self.assertTrue(self.provider.get(GAME, refresh=True).auto_sync)

    def test_shortcut_and_steam_install_of_one_game(self):
        save = self.make_save(self.steamapps / "compatdata" / "10")
        shortcut = Shortcut(
            app_id=77, app_name="Cloudless", exe="", start_dir="", steam_user_id="111",
            app_id_candidates=[77],
        )
        with mock.patch("savesync.provider.load_shortcuts", return_value=[shortcut]):
            keys = lambda: {g.game_key for g in self.provider.list_games(True)}  # noqa: E731
            self.assertEqual(keys(), {GAME, NATIVE, "111.shortcut-cloudless"})
            self.assertEqual(
                self.provider.find("Cloudless", 0).game_key, "111.shortcut-cloudless"
            )
            self.assertEqual(self.provider.find("Cloudless", 10).game_key, GAME)
            # Two entries for one folder would fight over it.
            self.store.set_manual_path("111.shortcut-cloudless", str(save))
            self.assertEqual(keys(), {GAME, NATIVE})

    def test_linking_with_a_game_from_another_source(self):
        self.make_save(self.steamapps / "compatdata" / "10")
        self.store.record_sync(GAME, "pc", "digest", "upload")
        self.provider.set_rules(GAME, ["*.ini"])
        self.provider.set_link(GAME, "shortcut-cloudless")
        entry = self.provider.get("111.shortcut-cloudless")
        self.assertEqual((entry.link, entry.game_id), ("shortcut-cloudless", "steam-10"))
        self.assertEqual(self.provider.rules_for(entry.game_key), ("*.ini",))
        self.assertIsNone(self.store.last_sync_digest(entry.game_key, "pc"))
        self.assertEqual(self.provider.get_steam_app(10).game_key, entry.game_key)
        for bad in ("../x", "steam-10", "Balatro"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.provider.set_link(entry.game_key, bad)
        self.provider.set_link(entry.game_key, "")
        self.assertIsNotNone(self.provider.get(GAME))

    def test_can_be_turned_off(self):
        self.store.set_setting("steam_games_enabled", False)
        self.assertEqual(self.provider.list_games(), [])

    def test_failure_does_not_hide_shortcuts(self):
        with mock.patch("savesync.provider.load_cloudless_games", side_effect=RuntimeError("x")):
            self.assertEqual(self.provider.list_games(), [])
        self.assertTrue(any("could not enumerate" in line for line in self.logs))


if __name__ == "__main__":
    unittest.main()
