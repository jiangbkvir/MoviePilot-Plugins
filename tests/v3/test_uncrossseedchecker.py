import hashlib
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from bencode import bencode


ROOT = Path(__file__).resolve().parents[2]
PLUGIN_PATH = ROOT / "plugins.v3" / "uncrossseedchecker" / "__init__.py"


def load_plugin_module():
    spec = importlib.util.spec_from_file_location("uncrossseedchecker_under_test", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSite:
    def __init__(
            self,
            site_id=1,
            name="站点A",
            url="https://site-a.example/",
            domain="site-a.example",
            apikey="",
            token="",
            timeout=15,
            proxy=0,
            ua="",
            cookie="",
    ):
        self.id = site_id
        self.name = name
        self.url = url
        self.domain = domain
        self.apikey = apikey
        self.token = token
        self.timeout = timeout
        self.proxy = proxy
        self.ua = ua
        self.cookie = cookie


class FakeResponse:
    def __init__(self, status_code=200, text="", payload=None, headers=None, content=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload
        self.headers = headers or {}
        self.content = content if content is not None else text.encode()

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def build_torrent(pieces=b"\x01\x02\x03\x04" * 5):
    info = {
        b"name": b"test.torrent",
        b"piece length": 16384,
        b"pieces": pieces,
    }
    return bencode({b"announce": b"https://tracker.site-a.example/announce?passkey=abc", b"info": info}), info


class UnCrossSeedCheckerBaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_plugin_module()
        cls.plugin_class = cls.module.UnCrossSeedChecker


class FingerprintTest(UnCrossSeedCheckerBaseTest):
    def test_parse_torrent_fingerprint(self):
        data, info = build_torrent()
        result = self.module.parse_torrent_fingerprint(data)
        self.assertEqual(hashlib.sha1(bencode(info)).hexdigest(), result["info_hash"])
        self.assertEqual(
            hashlib.sha1(info[b"pieces"]).hexdigest(),
            result["pieces_hash"],
        )

    def test_v2_only_torrent_is_rejected(self):
        data = bencode({
            b"info": {
                b"name": b"v2-only",
                b"piece length": 16384,
                b"meta version": 2,
            }
        })
        with self.assertRaisesRegex(ValueError, "v2-only"):
            self.module.parse_torrent_fingerprint(data)

    def test_split_batches(self):
        values = [f"{index:040x}" for index in range(205)]
        batches = self.module.split_batches(values)
        self.assertEqual([100, 100, 5], [len(batch) for batch in batches])
        self.assertEqual(values, [value for batch in batches for value in batch])

    def test_extract_passkey(self):
        self.assertEqual(
            "abc123",
            self.module.extract_passkey(
                "https://tracker.example/announce.php?passkey=abc123&x=1"
            ),
        )
        self.assertEqual(
            "key-2",
            self.module.extract_passkey("https://tracker.example/announce?auth_key=key-2"),
        )
        self.assertIsNone(self.module.extract_passkey("https://tracker.example/announce"))
        self.assertIsNone(self.module.extract_passkey(""))

    def test_match_site_by_host_is_exact(self):
        site = FakeSite(domain="hhanclub.net", url="https://www.hhanclub.net/")
        self.assertIs(
            site,
            self.module.match_site_by_host("tracker.hhanclub.net", [site]),
        )
        self.assertIsNone(self.module.match_site_by_host("evil-hhanclub.net", [site]))
        self.assertIsNone(self.module.match_site_by_host("hhanclub.net.evil.com", [site]))

    def test_detail_and_search_urls(self):
        self.assertEqual(
            "https://site.example/details.php?id=123",
            self.module.build_detail_url("https://site.example/", "nexus", 123),
        )
        self.assertEqual(
            "https://site.example/torrent/456",
            self.module.build_detail_url("https://site.example", "flux", "456"),
        )
        self.assertEqual(
            "https://site.example/torrents.php?search=%E6%B5%8B%E8%AF%95+Movie",
            self.module.build_search_url("https://site.example", "nexus", "测试 Movie"),
        )
        self.assertEqual(
            "https://site.example/torrents?keyword=test",
            self.module.build_search_url("https://site.example", "flux", "test"),
        )
        self.assertEqual("", self.module.build_detail_url("", "nexus", 1))
        self.assertEqual("", self.module.build_detail_url("https://site.example", "nexus", ""))
        self.assertEqual("", self.module.build_search_url("", "nexus", "x"))

    def test_invalid_torrent_id_is_rejected(self):
        for value in (None, "", "0", "-1", "abc", True):
            self.assertFalse(self.module._valid_torrent_id(value))
        self.assertTrue(self.module._valid_torrent_id("12"))
        self.assertTrue(self.module._valid_torrent_id(12))

    def test_parse_torrentpath_map(self):
        mapping = self.module.parse_torrentpath_map(
            "qBittorrent=/qb/BT_backup\nTransmission=/tr/torrents\n",
            ["qBittorrent", "Transmission"],
        )
        self.assertEqual(
            {
                "qBittorrent": "/qb/BT_backup",
                "Transmission": "/tr/torrents",
            },
            mapping,
        )
        legacy = self.module.parse_torrentpath_map(
            "/qb/backup,/tr/torrents",
            ["qBittorrent", "Transmission"],
        )
        self.assertEqual(
            {"qBittorrent": "/qb/backup", "Transmission": "/tr/torrents"},
            legacy,
        )

    def test_normalize_config_migrates_legacy_fields(self):
        site = FakeSite(site_id=7, domain="hhanclub.net", url="https://www.hhanclub.net/")
        config = self.module.normalize_config(
            {
                "enabled": True,
                "downloader": "qBittorrent",
                "site": "hhanclub.net",
                "min_size": "2",
                "torrentpath": "/qb/backup",
            },
            [site],
        )
        self.assertEqual(["qBittorrent"], config["downloaders"])
        self.assertEqual([7], config["sites"])
        self.assertEqual("/qb/backup", config["torrentpaths"])
        self.assertEqual(2.0, config["min_size"])
        self.assertEqual(self.module.DEFAULT_QUERY_GAP, config["query_gap"])


class TorrentDirectorySelectionTest(UnCrossSeedCheckerBaseTest):
    def test_torrentpath_field_key_roundtrip(self):
        for name in ("qBittorrent", "dockerTr", "下载 器"):
            key = self.module.torrentpath_field_key(
                self.module.TORRENT_DIR_SELECT_PREFIX, name
            )
            self.assertEqual(
                name,
                self.module.decode_torrentpath_field_key(
                    self.module.TORRENT_DIR_SELECT_PREFIX, key
                ),
            )

    def test_discover_torrent_directories(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            torrents = root / "torrents"
            torrents.mkdir()
            (torrents / "a.torrent").write_bytes(b"a")
            (torrents / "b.TORRENT").write_bytes(b"b")
            nested = root / "nested" / "backup"
            nested.mkdir(parents=True)
            (nested / "c.torrent").write_bytes(b"c")
            empty = root / "empty"
            empty.mkdir()

            result = self.module.discover_torrent_directories(
                extra_paths=[str(empty)],
                roots=[str(root)],
                max_depth=4,
                use_cache=False,
            )
            counts = {item["path"]: item["count"] for item in result}
            self.assertEqual(2, counts[str(torrents)])
            self.assertEqual(1, counts[str(nested)])
            self.assertEqual(0, counts[str(empty)])

            missing = root / "missing"
            result = self.module.discover_torrent_directories(
                extra_paths=[str(missing)],
                roots=[str(torrents)],
                use_cache=False,
            )
            counts = {item["path"]: item["count"] for item in result}
            self.assertEqual(-1, counts[str(missing)])

    def test_merge_torrentpath_fields(self):
        names = ["qBittorrent", "Transmission"]
        select_qb = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_SELECT_PREFIX, "qBittorrent"
        )
        custom_qb = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_CUSTOM_PREFIX, "qBittorrent"
        )
        select_tr = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_SELECT_PREFIX, "Transmission"
        )
        custom_tr = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_CUSTOM_PREFIX, "Transmission"
        )

        merged = self.module.merge_torrentpath_fields(
            {
                "torrentpaths": "qBittorrent=/old/qb\nLegacy=/legacy/path",
                select_qb: "/detected/qb",
                custom_qb: "/ignored/custom",
                select_tr: None,
                custom_tr: "/manual/tr",
            },
            names,
        )
        mapping = self.module.parse_torrentpath_map(merged["torrentpaths"], names)
        self.assertEqual(
            {
                "qBittorrent": "/detected/qb",
                "Legacy": "/legacy/path",
                "Transmission": "/manual/tr",
            },
            mapping,
        )

        cleared = self.module.merge_torrentpath_fields(
            {
                "torrentpaths": "qBittorrent=/old/qb",
                select_qb: None,
                custom_qb: "",
            },
            names,
        )
        self.assertEqual(
            {},
            self.module.parse_torrentpath_map(cleared["torrentpaths"], names),
        )

    def test_form_builds_torrent_directory_selectors(self):
        plugin = object.__new__(self.plugin_class)
        plugin._downloader_options = [
            {"title": "qBittorrent", "value": "qBittorrent"},
        ]
        plugin._torrentpaths = (
            "qBittorrent=/detected/torrents\nLegacy=/legacy/path"
        )
        plugin._enabled = False
        plugin._notify = True
        plugin._downloaders = ["qBittorrent"]
        plugin._sites = []
        plugin._min_size = 0
        plugin._cron = ""
        plugin._query_gap = self.module.DEFAULT_QUERY_GAP

        select_key = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_SELECT_PREFIX, "qBittorrent"
        )
        custom_key = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_CUSTOM_PREFIX, "qBittorrent"
        )
        with patch.object(
                self.module,
                "discover_torrent_directories",
                return_value=[{"path": "/detected/torrents", "count": 3}],
        ):
            form, defaults = plugin.get_form()

        text = str(form)
        self.assertIn("qBittorrent 种子目录", text)
        self.assertIn("qBittorrent 自定义目录", text)
        self.assertIn("/detected/torrents（3 个 .torrent）", text)
        self.assertIn("其他下载器目录映射（高级）", text)
        self.assertEqual("/detected/torrents", defaults[select_key])
        self.assertEqual("", defaults[custom_key])
        self.assertEqual("Legacy=/legacy/path", defaults["torrentpaths"])
        self.assertNotIn("qBittorrent=/detected/torrents", defaults["torrentpaths"])

    def test_form_prefills_custom_path_when_not_detected(self):
        plugin = object.__new__(self.plugin_class)
        plugin._downloader_options = [
            {"title": "Transmission", "value": "Transmission"},
        ]
        plugin._torrentpaths = "Transmission=/manual/transmission"
        plugin._enabled = False
        plugin._notify = True
        plugin._downloaders = ["Transmission"]
        plugin._sites = []
        plugin._min_size = 0
        plugin._cron = ""
        plugin._query_gap = self.module.DEFAULT_QUERY_GAP
        select_key = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_SELECT_PREFIX, "Transmission"
        )
        custom_key = self.module.torrentpath_field_key(
            self.module.TORRENT_DIR_CUSTOM_PREFIX, "Transmission"
        )
        with patch.object(
                self.module,
                "discover_torrent_directories",
                return_value=[],
        ):
            _, defaults = plugin.get_form()

        self.assertIsNone(defaults[select_key])
        self.assertEqual("/manual/transmission", defaults[custom_key])


class SiteResponseTest(UnCrossSeedCheckerBaseTest):
    HASH_A = "a" * 40
    HASH_B = "b" * 40

    def test_nexus_response(self):
        found = self.module.parse_site_response(
            "nexus",
            {"data": {self.HASH_A.upper(): 101, self.HASH_B: "0", "c" * 40: 9}},
            [self.HASH_A, self.HASH_B],
        )
        self.assertEqual({"torrent_id": "101", "download_url": ""}, found[self.HASH_A])
        self.assertNotIn(self.HASH_B, found)

    def test_flux_response_uses_query_field(self):
        found = self.module.parse_site_response(
            "flux",
            {
                "code": 0,
                "message": "ok",
                "data": {
                    "results": [
                        {"query": self.HASH_A, "match": "pieces_sha1", "torrent_id": 202},
                        {"query": "results", "torrent_id": 203},
                    ]
                },
            },
            [self.HASH_A],
        )
        self.assertEqual({"torrent_id": "202", "download_url": ""}, found[self.HASH_A])
        self.assertEqual(1, len(found))

    def test_hdchina_response(self):
        found = self.module.parse_site_response(
            "hdchina",
            {
                "ret": 0,
                "data": {
                    self.HASH_A: {
                        "torrent_id": 303,
                        "download_url": "https://hdchina.example/download/303",
                    }
                },
            },
            [self.HASH_A],
        )
        self.assertEqual("303", found[self.HASH_A]["torrent_id"])
        self.assertTrue(found[self.HASH_A]["download_url"].endswith("/303"))

    def test_tangpt_uses_nexus_shape(self):
        found = self.module.parse_site_response(
            "tangpt",
            {"data": {self.HASH_A: "404"}},
            [self.HASH_A],
        )
        self.assertEqual("404", found[self.HASH_A]["torrent_id"])

    def test_payload_auth_error_is_classified(self):
        with self.assertRaises(self.module.SiteResponseError) as context:
            self.module.parse_site_response(
                "nexus",
                {"code": 401, "message": "passkey invalid"},
                [self.HASH_A],
            )
        self.assertEqual("auth_failed", context.exception.kind)

    def test_invalid_response_shape(self):
        with self.assertRaises(ValueError):
            self.module.parse_site_response("nexus", {"message": "ok"}, [self.HASH_A])
        with self.assertRaises(ValueError):
            self.module.parse_site_response("flux", {"code": 0, "data": {}}, [self.HASH_A])

    def test_classify_target_status(self):
        self.assertEqual(
            "found",
            self.module.classify_target_status("ok", self.HASH_A, {self.HASH_A}, set()),
        )
        self.assertEqual(
            "failed",
            self.module.classify_target_status("partial", self.HASH_B, {self.HASH_A}, {self.HASH_B}),
        )
        self.assertEqual(
            "missing",
            self.module.classify_target_status("ok", self.HASH_B, {self.HASH_A}, set()),
        )
        for status in ("no_credential", "unsupported", "auth_failed", "rate_limited"):
            self.assertEqual(
                status,
                self.module.classify_target_status(status, self.HASH_B, set(), set()),
            )


class RequestTest(UnCrossSeedCheckerBaseTest):
    HASH_A = "a" * 40
    HASH_B = "b" * 40

    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._query_gap = 0
        self.plugin._stop_event = threading.Event()

    def config(
            self,
            family="nexus",
            credential="pk-" + "a" * 32,
            site=None,
            apikey="",
            token="",
    ):
        site = site or FakeSite(apikey=apikey, token=token)
        return {
            "site": site,
            "family": family,
            "credential": credential,
            "credential_source": "Tracker passkey",
        }

    def post(self, response, config=None):
        with patch.object(self.module.requests, "post", return_value=response) as post:
            with patch.object(self.module.time, "sleep"):
                result = self.plugin._UnCrossSeedChecker__request_pieces_batch(
                    config or self.config(),
                    [self.HASH_A],
                )
        return result, post

    def test_401_and_403_are_auth_failed(self):
        for status in (401, 403):
            result, _ = self.post(FakeResponse(status_code=status, text="denied"))
            self.assertEqual("auth_failed", result["kind"])

    def test_404_and_405_are_unsupported(self):
        for status in (404, 405):
            result, _ = self.post(FakeResponse(status_code=status, text="not found"))
            self.assertEqual("unsupported", result["kind"])

    def test_429_retries_then_rate_limited(self):
        result, post = self.post(FakeResponse(
            status_code=429,
            text="slow down",
            headers={"retry-after": "2"},
        ))
        self.assertEqual("rate_limited", result["kind"])
        self.assertEqual(self.module.REQUEST_RETRY_TIMES + 1, post.call_count)

    def test_500_retries_then_server_error(self):
        result, post = self.post(FakeResponse(status_code=500, text="boom"))
        self.assertEqual("server_error", result["kind"])
        self.assertEqual(self.module.REQUEST_RETRY_TIMES + 1, post.call_count)

    def test_invalid_json_is_invalid_response(self):
        result, _ = self.post(FakeResponse(status_code=200, text="<html>"))
        self.assertEqual("invalid_response", result["kind"])

    def test_payload_auth_error_is_not_success(self):
        result, _ = self.post(FakeResponse(
            status_code=200,
            payload={"code": 403, "message": "invalid passkey"},
        ))
        self.assertEqual("auth_failed", result["kind"])

    def test_success_response(self):
        result, post = self.post(FakeResponse(
            status_code=200,
            payload={"data": {self.HASH_A: 123}},
        ))
        self.assertTrue(result["ok"])
        self.assertEqual("123", result["found"][self.HASH_A]["torrent_id"])
        called_url = post.call_args.args[0]
        self.assertTrue(called_url.endswith("/api/pieces-hash"))
        self.assertEqual("pk-" + "a" * 32, post.call_args.kwargs["json"]["passkey"])

    def test_tangpt_header_and_endpoint(self):
        site = FakeSite(site_id=9, name="TangPT", url="https://tangpt.top/", domain="tangpt.top")
        result, post = self.post(
            FakeResponse(status_code=200, payload={"data": {}}),
            config=self.config(family="tangpt", site=site, credential="nexus-key"),
        )
        self.assertTrue(result["ok"])
        self.assertTrue(post.call_args.args[0].endswith("/api/pieces-hash"))
        self.assertEqual("nexus-key", post.call_args.kwargs["json"]["passkey"])
        self.assertNotIn("auth.nexus", post.call_args.kwargs["headers"])

    def test_flux_header_and_endpoint(self):
        site = FakeSite(site_id=10, name="好学", url="https://hxpt.org/", domain="hxpt.org")
        token = "fxo_" + "token"
        result, post = self.post(
            FakeResponse(status_code=200, payload={"code": 0, "data": {"results": []}}),
            config=self.config(family="flux", site=site, credential=token),
        )
        self.assertTrue(result["ok"])
        self.assertTrue(post.call_args.args[0].endswith("/api/v1/crossseed/lookup"))
        self.assertEqual(f"Token {token}", post.call_args.kwargs["headers"]["Authorization"])


class ResultAggregationTest(UnCrossSeedCheckerBaseTest):
    HASH_A = "a" * 40
    HASH_B = "b" * 40

    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._downloaders = ["qBittorrent"]
        self.plugin._stop_event = threading.Event()

    def test_failed_batch_is_not_reported_as_missing(self):
        site = FakeSite()
        config = {
            "site": site,
            "family": "nexus",
            "credential": "passkey",
            "credential_source": "Tracker passkey",
        }
        contents = [
            {"pieces_hash": self.HASH_A, "info_hash": "1" * 40, "name": "A", "size": 10,
             "downloaders": ["qBittorrent"], "source_sites": [], "source_links": []},
            {"pieces_hash": self.HASH_B, "info_hash": "2" * 40, "name": "B", "size": 20,
             "downloaders": ["qBittorrent"], "source_sites": [], "source_links": []},
        ]
        query_results = {
            site.id: {
                "found": {self.HASH_A: {"torrent_id": "100"}},
                "failed": {self.HASH_B},
                "status": "partial",
                "message": "第二批失败",
            }
        }
        results = self.plugin._UnCrossSeedChecker__build_results(
            contents,
            [config],
            {"raw_total": 2, "completed_total": 2, "skipped_total": 0, "skip_reasons": {}},
            [site],
            query_results,
        )
        targets = {item["pieces_hash"]: item["targets"][0] for item in results["items"]}
        self.assertEqual("found", targets[self.HASH_A]["status"])
        self.assertEqual("failed", targets[self.HASH_B]["status"])
        items = {item["pieces_hash"]: item for item in results["items"]}
        self.assertTrue(items[self.HASH_A]["can_crossseed"])
        self.assertFalse(items[self.HASH_A]["can_upload"])
        self.assertEqual(1, items[self.HASH_A]["crossseed_count"])
        self.assertEqual(0, items[self.HASH_A]["upload_count"])
        self.assertFalse(items[self.HASH_B]["can_crossseed"])
        self.assertFalse(items[self.HASH_B]["can_upload"])
        self.assertEqual(0, results["stats"]["missing_content_total"])
        self.assertEqual(1, results["stats"]["crossseed_content_total"])
        self.assertEqual(0, results["stats"]["upload_content_total"])
        self.assertEqual(1, results["stats"]["unknown_content_total"])
        self.assertEqual(1, results["site_summary"][0]["unknown_count"])

    def test_results_split_crossseed_and_upload_lists(self):
        site_a = FakeSite(site_id=1, name="站点A", url="https://site-a.example/")
        site_b = FakeSite(site_id=2, name="站点B", url="https://site-b.example/")
        configs = [
            {
                "site": site,
                "family": "nexus",
                "credential": "passkey",
                "credential_source": "Tracker passkey",
            }
            for site in (site_a, site_b)
        ]
        contents = [
            {"pieces_hash": self.HASH_A, "info_hash": "1" * 40, "name": "只可辅种",
             "size": 10, "downloaders": ["qBittorrent"], "source_sites": [], "source_links": []},
            {"pieces_hash": self.HASH_B, "info_hash": "2" * 40, "name": "只可发种",
             "size": 20, "downloaders": ["qBittorrent"], "source_sites": [], "source_links": []},
        ]
        query_results = {
            site_a.id: {
                "found": {self.HASH_A: {"torrent_id": "100"}},
                "failed": set(),
                "status": "ok",
                "message": "",
            },
            site_b.id: {
                "found": {self.HASH_A: {"torrent_id": "200"}},
                "failed": set(),
                "status": "ok",
                "message": "",
            },
        }

        results = self.plugin._UnCrossSeedChecker__build_results(
            contents,
            configs,
            {"raw_total": 2, "completed_total": 2, "skipped_total": 0, "skip_reasons": {}},
            [site_a, site_b],
            query_results,
        )
        items = {item["name"]: item for item in results["items"]}

        self.assertTrue(items["只可辅种"]["can_crossseed"])
        self.assertFalse(items["只可辅种"]["can_upload"])
        self.assertEqual(2, len(items["只可辅种"]["crossseed_targets"]))
        self.assertEqual([], items["只可辅种"]["upload_targets"])
        self.assertFalse(items["只可发种"]["can_crossseed"])
        self.assertTrue(items["只可发种"]["can_upload"])
        self.assertEqual([], items["只可发种"]["crossseed_targets"])
        self.assertEqual(2, len(items["只可发种"]["upload_targets"]))
        self.assertEqual(1, results["stats"]["crossseed_content_total"])
        self.assertEqual(1, results["stats"]["upload_content_total"])

        self.plugin.get_data = lambda key: results
        page = self.plugin.get_page()
        self.assertEqual("可辅种种子列表 (1)", page[2]["content"][0]["text"])
        self.assertEqual("可发种种子列表 (1)", page[3]["content"][0]["text"])
        self.assertIn("站点A：已存在", str(page[2]))
        self.assertNotIn("站点A：缺失", str(page[2]))
        self.assertIn("站点A：缺失", str(page[3]))
        self.assertNotIn("站点A：已存在", str(page[3]))

    def test_page_derives_classification_for_legacy_results(self):
        legacy_results = {
            "checked_at": "2026-12-13 10:00:00",
            "downloaders": ["qBittorrent"],
            "stats": {
                "completed_total": 1,
                "unique_total": 1,
                "target_site_total": 1,
                "queryable_site_total": 1,
                "no_credential_site_total": 0,
            },
            "site_summary": [],
            "items": [
                {
                    "pieces_hash": self.HASH_A,
                    "name": "旧结果",
                    "size": 10,
                    "found_count": 1,
                    "missing_count": 0,
                    "unknown_count": 0,
                    "targets": [
                        {
                            "site_name": "站点A",
                            "status": "found",
                            "status_text": "已存在",
                            "url": "https://site-a.example/details.php?id=1",
                        }
                    ],
                }
            ],
        }
        self.plugin.get_data = lambda key: legacy_results

        page = self.plugin.get_page()

        self.assertEqual("可辅种种子列表 (1)", page[2]["content"][0]["text"])
        self.assertEqual("可发种种子列表 (0)", page[3]["content"][0]["text"])
        self.assertIn("站点A：已存在", str(page[2]))

    def test_all_sites_option_selects_every_enabled_site(self):
        site_a = FakeSite(site_id=1, name="站点A")
        site_b = FakeSite(site_id=2, name="站点B")
        options = self.plugin._UnCrossSeedChecker__build_site_options([site_a, site_b])
        self.assertEqual(self.module.ALL_SITES_OPTION_VALUE, options[0]["value"])
        self.assertEqual(self.module.ALL_SITES_OPTION_TITLE, options[0]["title"])

        self.plugin._sites = [self.module.ALL_SITES_OPTION_VALUE]
        self.assertEqual(
            [site_a, site_b],
            self.plugin._UnCrossSeedChecker__select_target_sites([site_a, site_b]),
        )
        normalized = self.module.normalize_config(
            {"sites": [self.module.ALL_SITES_OPTION_VALUE, 2]},
            [site_a, site_b],
        )
        self.assertEqual([self.module.ALL_SITES_OPTION_VALUE], normalized["sites"])

    def test_no_credential_site_is_not_requested(self):
        self.plugin._downloaders = ["qBittorrent"]
        self.plugin._sites = []
        self.plugin._min_size = 0
        self.plugin._notify = False
        self.plugin._torrentpaths = ""
        self.plugin._query_gap = 0
        self.plugin._lock = threading.Lock()
        self.plugin._fingerprint_cache = {}
        self.plugin._run_once = False
        site_ok = FakeSite(site_id=1, name="有凭据", domain="site-a.example")
        site_missing = FakeSite(site_id=2, name="无凭据", domain="site-b.example")
        local = {
            "pieces_hash": self.HASH_A,
            "info_hash": "1" * 40,
            "name": "Movie",
            "size": 1024,
            "downloader": "qBittorrent",
            "source_sites": [],
            "comment": "",
            "trackers": [],
        }
        queried = []
        saved = {}

        def fake_query(config, hashes):
            queried.append(config["site"].id)
            return {"found": {}, "failed": set(), "status": "ok", "message": ""}

        self.plugin._UnCrossSeedChecker__active_sites = lambda: [site_ok, site_missing]
        self.plugin._UnCrossSeedChecker__select_target_sites = lambda active: list(active)
        self.plugin._UnCrossSeedChecker__get_services = lambda: {"qBittorrent": object()}
        self.plugin._UnCrossSeedChecker__scan_downloaders = lambda services, active: (
            [local],
            {"raw_total": 1, "completed_total": 1, "skipped_total": 0, "skip_reasons": {}},
        )
        self.plugin._UnCrossSeedChecker__extract_credentials = lambda torrents, active: {
            site_ok.id: "p" * 32
        }
        self.plugin._UnCrossSeedChecker__query_target_site = fake_query
        self.plugin.save_data = lambda key, value: saved.update({key: value})

        result = self.plugin.run_check()

        self.assertTrue(result["success"])
        self.assertEqual([site_ok.id], queried)
        summary = {row["site_id"]: row for row in saved["results"]["site_summary"]}
        self.assertEqual("no_credential", summary[site_missing.id]["status"])
        self.assertEqual(1, summary[site_missing.id]["unknown_count"])

    def test_skipped_scan_reports_site_summary_and_skips_notification(self):
        self.plugin._downloaders = ["qBittorrent"]
        self.plugin._sites = []
        self.plugin._min_size = 0
        self.plugin._notify = True
        self.plugin._torrentpaths = ""
        self.plugin._query_gap = 0
        self.plugin._run_once = False
        site_ok = FakeSite(site_id=1, name="有凭据", domain="site-a.example", apikey="k" * 32)
        site_missing = FakeSite(site_id=2, name="无凭据", domain="site-b.example")
        saved = {}
        messages = []

        self.plugin._UnCrossSeedChecker__active_sites = lambda: [site_ok, site_missing]
        self.plugin._UnCrossSeedChecker__select_target_sites = lambda active: list(active)
        self.plugin._UnCrossSeedChecker__get_services = lambda: {"qBittorrent": object()}
        self.plugin._UnCrossSeedChecker__scan_downloaders = lambda services, active: (
            [],
            {
                "raw_total": 43,
                "completed_total": 0,
                "skipped_total": 43,
                "skip_reasons": {"未配置种子目录": 43},
            },
        )
        self.plugin.save_data = lambda key, value: saved.update({key: value})
        self.plugin.post_message = lambda **kwargs: messages.append(kwargs)

        result = self.plugin.run_check()

        self.assertTrue(result["success"])
        results = saved["results"]
        summary = {row["site_id"]: row for row in results["site_summary"]}
        self.assertEqual("no_content", summary[site_ok.id]["status"])
        self.assertEqual("no_credential", summary[site_missing.id]["status"])
        self.assertEqual(0, summary[site_ok.id]["unknown_count"])
        self.assertEqual(1, results["stats"]["queryable_site_total"])
        self.assertEqual(1, results["stats"]["no_credential_site_total"])
        self.assertEqual(0, results["stats"]["unique_total"])
        self.assertEqual(43, results["stats"]["skipped_total"])
        self.assertEqual([], messages)

    def test_stop_service_sets_event(self):
        self.plugin.stop_service()
        self.assertTrue(self.plugin._stop_event.is_set())


class NotificationTest(UnCrossSeedCheckerBaseTest):
    def test_notification_contains_summary_and_abnormal_sites_only(self):
        plugin = object.__new__(self.plugin_class)
        messages = []
        plugin.post_message = lambda **kwargs: messages.append(kwargs)
        results = {
            "stats": {
                "unique_total": 17,
                "target_site_total": 4,
                "queryable_site_total": 2,
                "crossseed_content_total": 5,
                "upload_content_total": 12,
                "missing_content_total": 16,
                "unknown_content_total": 3,
                "covered_content_total": 1,
                "coverage_rate": 12.5,
            },
            "site_summary": [
                {"site_name": "正常站点", "status": "ok"},
                {"site_name": "无凭据站点", "status": "no_credential"},
                {"site_name": "异常站点", "status": "network_error"},
            ],
            "items": [{"name": "不应出现在摘要中的种子名"}],
        }

        plugin._UnCrossSeedChecker__send_notification(results)

        self.assertEqual(1, len(messages))
        text = messages[0]["text"]
        self.assertIn("本地内容：17", text)
        self.assertIn("可辅种内容：5", text)
        self.assertIn("可发种内容：12", text)
        self.assertIn("查询未知：3", text)
        self.assertIn("异常站点：2", text)
        self.assertIn("无凭据站点、异常站点", text)
        self.assertNotIn("不应出现在摘要中的种子名", text)


class FingerprintLoadTest(UnCrossSeedCheckerBaseTest):
    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._fingerprint_cache = {}

    def test_transmission_without_directory_is_explicit(self):
        fingerprint, reason = self.plugin._UnCrossSeedChecker__load_fingerprint(
            "1" * 40,
            "tr",
            "transmission",
            None,
            {},
        )
        self.assertIsNone(fingerprint)
        self.assertEqual("未配置种子目录", reason)

    def test_qb_export_fallback(self):
        data, _ = build_torrent()

        class FakeQbc:
            @staticmethod
            def torrents_export(torrent_hash):
                self.assertEqual("1" * 40, torrent_hash)
                return data

        class FakeInstance:
            qbc = FakeQbc()

        fingerprint, reason = self.plugin._UnCrossSeedChecker__load_fingerprint(
            "1" * 40,
            "qBittorrent",
            "qbittorrent",
            FakeInstance(),
            {},
        )
        self.assertEqual("", reason)
        self.assertRegex(fingerprint["pieces_hash"], r"^[0-9a-f]{40}$")


class AutoCrossseedTest(UnCrossSeedCheckerBaseTest):
    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._downloaders = ["qBittorrent"]
        self.plugin._stop_event = threading.Event()
        self.plugin._pending_lock = threading.Lock()
        self.plugin._auto_crossseed = True
        self.plugin._crossseed_tag = "自定义辅种标签"
        self.plugin._crossseed_downloader = ""
        self.pending = {}

        def get_data(key):
            if key == self.module.PENDING_DATA_KEY:
                return self.pending
            return None

        def save_data(key, value):
            if key == self.module.PENDING_DATA_KEY:
                self.pending = value
            elif key == "results":
                self.saved_results = value

        self.plugin.get_data = get_data
        self.plugin.save_data = save_data
        self.saved_results = None

    @staticmethod
    def service(instance, downloader_type="qbittorrent"):
        class Service:
            pass

        service = Service()
        service.instance = instance
        service.type = downloader_type
        return service

    def build_results(self, plugin, site, torrent_data):
        fingerprint = self.module.parse_torrent_fingerprint(torrent_data)
        config = {
            "site": site,
            "family": "nexus",
            "credential": "p" * 32,
            "credential_source": "Tracker passkey",
        }
        content = {
            "pieces_hash": fingerprint["pieces_hash"],
            "info_hash": fingerprint["info_hash"],
            "name": "Movie",
            "size": 1024,
            "downloaders": ["qBittorrent"],
            "sources": [{
                "downloader": "qBittorrent",
                "downloader_type": "qbittorrent",
                "info_hash": fingerprint["info_hash"],
                "save_path": "/downloads/Movie",
            }],
            "save_paths": ["/downloads/Movie"],
            "save_path": "/downloads/Movie",
            "source_sites": [],
            "source_links": [],
        }
        query_results = {
            site.id: {
                "found": {
                    fingerprint["pieces_hash"]: {
                        "torrent_id": "42",
                        "download_url": "",
                    }
                },
                "failed": set(),
                "status": "ok",
                "message": "",
            }
        }
        results = plugin._UnCrossSeedChecker__build_results(
            [content],
            [config],
            {"raw_total": 1, "completed_total": 1, "skipped_total": 0, "skip_reasons": {}},
            [site],
            query_results,
        )
        return results, config, fingerprint

    def test_build_download_url(self):
        self.assertEqual(
            "https://site-a.example/download.php?id=42",
            self.module.build_download_url("https://site-a.example/", "nexus", "42"),
        )
        self.assertEqual(
            "https://site-a.example/download.php?id=42&passkey=pk123",
            self.module.build_download_url(
                "https://site-a.example/", "tangpt", "42", "pk123"
            ),
        )
        self.assertEqual(
            "https://site-a.example/api/v1/crossseed/dl/42",
            self.module.build_download_url("https://site-a.example/", "flux", "42"),
        )
        self.assertEqual(
            "https://cdn.example/signed.torrent",
            self.module.build_download_url(
                "https://site-a.example/",
                "hdchina",
                "42",
                download_url="https://cdn.example/signed.torrent",
            ),
        )
        self.assertEqual("", self.module.build_download_url("", "nexus", "42"))
        self.assertEqual("", self.module.build_download_url("https://site-a.example/", "nexus", ""))

    def test_normalize_config_auto_crossseed_defaults_and_trim(self):
        normalized = self.module.normalize_config({}, [])
        self.assertFalse(normalized["auto_crossseed"])
        self.assertEqual(self.module.DEFAULT_CROSSSEED_TAG, normalized["crossseed_tag"])
        self.assertEqual("", normalized["crossseed_downloader"])

        legacy = self.module.normalize_config({
            "auto_crossseed": True,
            "crossseed_tag": "   ",
            "crossseed_downloader": "  Transmission ",
        }, [])
        self.assertTrue(legacy["auto_crossseed"])
        self.assertEqual(self.module.DEFAULT_CROSSSEED_TAG, legacy["crossseed_tag"])
        self.assertEqual("Transmission", legacy["crossseed_downloader"])

    def test_auto_crossseed_skips_checking_and_seeds(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/", cookie="sid=abc")
        results, config, fingerprint = self.build_results(self.plugin, site, data)

        class FakeQbittorrent:
            def __init__(self):
                self.added = []
                self.queried = []
                self.rechecked = []
                self.started = []

            def get_torrents(self, ids=None):
                self.queried.append(ids)
                return [], False

            def add_torrent(self, content, **kwargs):
                self.added.append((content, kwargs))
                return True, ["task-id"]

            def recheck_torrents(self, ids=None):
                self.rechecked.append(ids)
                return True

            def start_torrents(self, ids=None):
                self.started.append(ids)
                return True

        instance = FakeQbittorrent()
        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=200, content=data),
        ) as get:
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(instance)},
                [config],
                results,
            )

        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("seeding", target["crossseed_action"])
        self.assertEqual("seeding", results["items"][0]["crossseed_action"])
        self.assertEqual(1, results["stats"]["auto_crossseed_added"])
        self.assertEqual(0, results["stats"]["auto_crossseed_verifying"])
        self.assertEqual(1, results["stats"]["auto_crossseed_seeding"])
        self.assertEqual(
            f"https://site-a.example/download.php?id=42&passkey={'p' * 32}",
            get.call_args.args[0],
        )
        self.assertEqual("sid=abc", get.call_args.kwargs["headers"]["Cookie"])
        self.assertEqual(1, len(instance.added))
        self.assertEqual(data, instance.added[0][0])
        self.assertFalse(instance.added[0][1]["is_paused"])
        self.assertTrue(instance.added[0][1]["is_skip_checking"])
        self.assertEqual("/downloads/Movie", instance.added[0][1]["download_dir"])
        self.assertEqual("自定义辅种标签", instance.added[0][1]["tag"])
        self.assertEqual([fingerprint["info_hash"]], instance.queried[0])
        self.assertEqual([], instance.rechecked)
        self.assertEqual([[fingerprint["info_hash"]]], instance.started)
        self.assertEqual([], (self.pending or {}).get("items") or [])

    def test_auto_crossseed_download_failure_is_not_missing(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, _ = self.build_results(self.plugin, site, data)

        class FakeQbittorrent:
            def __init__(self):
                self.added = []

            def get_torrents(self, ids=None):
                return [], False

            def add_torrent(self, content, **kwargs):
                self.added.append((content, kwargs))
                return True, ["task-id"]

        instance = FakeQbittorrent()
        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=403, text="denied"),
        ):
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(instance)},
                [config],
                results,
            )

        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("failed", target["crossseed_action"])
        self.assertIn("认证失败", target["crossseed_message"])
        self.assertEqual(1, results["stats"]["auto_crossseed_failed"])
        self.assertEqual(0, results["stats"]["missing_content_total"])
        self.assertTrue(results["items"][0]["can_crossseed"])
        self.assertEqual([], instance.added)

    def test_auto_crossseed_skips_existing_hash(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, fingerprint = self.build_results(self.plugin, site, data)

        class FakeQbittorrent:
            def __init__(self):
                self.added = []

            def get_torrents(self, ids=None):
                return [{"hash": fingerprint["info_hash"]}], False

            def add_torrent(self, content, **kwargs):
                self.added.append((content, kwargs))
                return True, ["task-id"]

        instance = FakeQbittorrent()
        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=200, content=data),
        ):
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(instance)},
                [config],
                results,
            )

        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("skipped", target["crossseed_action"])
        self.assertEqual(1, results["stats"]["auto_crossseed_skipped"])
        self.assertEqual([], instance.added)

    def test_auto_crossseed_disabled_does_not_download(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, _ = self.build_results(self.plugin, site, data)
        self.plugin._auto_crossseed = False

        class FakeQbittorrent:
            def get_torrents(self, ids=None):
                return [], False

            def add_torrent(self, content, **kwargs):
                raise AssertionError("关闭自动辅种时不应添加种子")

        with patch.object(self.module.requests, "get") as get:
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(FakeQbittorrent())},
                [config],
                results,
            )

        self.assertFalse(results["stats"]["auto_crossseed_enabled"])
        get.assert_not_called()
        self.assertNotIn("crossseed_action", results["items"][0]["crossseed_targets"][0])

    def test_transmission_duplicate_is_skipped(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, _ = self.build_results(self.plugin, site, data)

        class FakeTransmission:
            def __init__(self):
                self.calls = []

            def add_torrent_with_status(self, content, **kwargs):
                self.calls.append(kwargs)
                return None, True

        instance = FakeTransmission()
        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=200, content=data),
        ):
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(instance, "transmission")},
                [config],
                results,
            )

        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("skipped", target["crossseed_action"])
        self.assertEqual(
            [{
                "is_paused": False,
                "download_dir": "/downloads/Movie",
                "labels": ["自定义辅种标签"],
            }],
            instance.calls,
        )

    def test_auto_crossseed_transmission_adds_and_seeds_without_pending(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, _ = self.build_results(self.plugin, site, data)

        class FakeTransmission:
            def __init__(self):
                self.calls = []

            def add_torrent_with_status(self, content, **kwargs):
                self.calls.append(kwargs)
                return object(), False

        instance = FakeTransmission()
        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=200, content=data),
        ):
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(instance, "transmission")},
                [config],
                results,
            )

        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("seeding", target["crossseed_action"])
        self.assertIn("Transmission", target["crossseed_message"])
        self.assertEqual(1, results["stats"]["auto_crossseed_seeding"])
        self.assertEqual(0, results["stats"]["auto_crossseed_verifying"])
        self.assertEqual(
            [{
                "is_paused": False,
                "download_dir": "/downloads/Movie",
                "labels": ["自定义辅种标签"],
            }],
            instance.calls,
        )
        self.assertEqual([], (self.pending or {}).get("items") or [])

    def test_pieces_hash_mismatch_is_failed(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, _ = self.build_results(self.plugin, site, data)
        other_data, _ = build_torrent(pieces=b"\x09\x08\x07\x06" * 5)

        class FakeQbittorrent:
            def get_torrents(self, ids=None):
                return [], False

            def add_torrent(self, content, **kwargs):
                raise AssertionError("pieces_hash 不一致时不应添加种子")

        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=200, content=other_data),
        ):
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(FakeQbittorrent())},
                [config],
                results,
            )

        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("failed", target["crossseed_action"])
        self.assertIn("pieces_hash 不一致", target["crossseed_message"])

    def test_auto_crossseed_skips_already_pending_site_content(self):
        data, _ = build_torrent()
        site = FakeSite(url="https://site-a.example/")
        results, config, fingerprint = self.build_results(self.plugin, site, data)
        self.pending = {
            "items": [{
                "key": f"{site.id}:{fingerprint['pieces_hash']}",
                "site_id": site.id,
                "pieces_hash": fingerprint["pieces_hash"],
                "info_hash": fingerprint["info_hash"],
                "status": "verifying",
                "added_at": __import__("time").time(),
            }]
        }

        with patch.object(self.module.requests, "get") as get:
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(object())},
                [config],
                results,
            )

        get.assert_not_called()
        target = results["items"][0]["crossseed_targets"][0]
        self.assertEqual("skipped", target["crossseed_action"])
        self.assertIn("正在校验", target["crossseed_message"])

    def test_tangpt_download_url_includes_passkey(self):
        data, _ = build_torrent()
        site = FakeSite(
            site_id=9,
            name="TangPT",
            url="https://tangpt.top/",
            domain="tangpt.top",
        )
        results, config, fingerprint = self.build_results(self.plugin, site, data)
        config["family"] = "tangpt"
        config["credential"] = "p" * 32

        class FakeQbittorrent:
            def get_torrents(self, ids=None):
                return [], False

            def add_torrent(self, content, **kwargs):
                return True, ["task-id"]

            def recheck_torrents(self, ids=None):
                return True

        with patch.object(
                self.module.requests,
                "get",
                return_value=FakeResponse(status_code=200, content=data),
        ) as get:
            self.plugin._UnCrossSeedChecker__execute_auto_crossseed(
                {"qBittorrent": self.service(FakeQbittorrent())},
                [config],
                results,
            )

        self.assertIn(
            f"download.php?id=42&passkey={'p' * 32}",
            get.call_args.args[0],
        )
        self.assertNotIn("auth.nexus", get.call_args.kwargs["headers"])
        self.assertEqual("seeding", results["items"][0]["crossseed_action"])

    def test_poll_starts_qbittorrent_after_verification(self):
        info_hash = "a" * 40
        pieces_hash = "b" * 40
        self.pending = {
            "items": [{
                "key": f"1:{pieces_hash}",
                "site_id": 1,
                "pieces_hash": pieces_hash,
                "info_hash": info_hash,
                "downloader": "qBittorrent",
                "downloader_type": "qbittorrent",
                "status": "verifying",
                "added_at": __import__("time").time(),
            }]
        }

        class FakeQbittorrent:
            def __init__(self):
                self.started = []

            def get_torrents(self, ids=None):
                return [{
                    "hash": info_hash,
                    "state": "pausedUP",
                    "progress": 1.0,
                }], False

            def start_torrents(self, ids=None):
                self.started.append(ids)
                return True

        instance = FakeQbittorrent()
        self.plugin._UnCrossSeedChecker__get_services = lambda: {
            "qBittorrent": self.service(instance)
        }

        self.plugin._UnCrossSeedChecker__poll_pending_crossseed()

        self.assertEqual([[info_hash]], instance.started)
        self.assertEqual("seeding", self.pending["items"][0]["status"])

    def test_poll_timeout_stops_and_marks_failed(self):
        info_hash = "a" * 40
        pieces_hash = "b" * 40
        self.pending = {
            "items": [{
                "key": f"1:{pieces_hash}",
                "site_id": 1,
                "pieces_hash": pieces_hash,
                "info_hash": info_hash,
                "downloader": "qBittorrent",
                "downloader_type": "qbittorrent",
                "status": "verifying",
                "added_at": __import__("time").time() - 31 * 60,
            }]
        }

        class FakeQbittorrent:
            def __init__(self):
                self.stopped = []

            def get_torrents(self, ids=None):
                return [{
                    "hash": info_hash,
                    "state": "checkingUP",
                    "progress": 0.4,
                }], False

            def stop_torrents(self, ids=None):
                self.stopped.append(ids)
                return True

        instance = FakeQbittorrent()
        self.plugin._UnCrossSeedChecker__get_services = lambda: {
            "qBittorrent": self.service(instance)
        }

        self.plugin._UnCrossSeedChecker__poll_pending_crossseed()

        self.assertEqual([[info_hash]], instance.stopped)
        self.assertEqual("failed", self.pending["items"][0]["status"])
        self.assertIn("校验超过", self.pending["items"][0]["message"])

    def test_poll_starts_transmission_after_verification(self):
        info_hash = "a" * 40
        pieces_hash = "b" * 40
        self.pending = {
            "items": [{
                "key": f"1:{pieces_hash}",
                "site_id": 1,
                "pieces_hash": pieces_hash,
                "info_hash": info_hash,
                "downloader": "Transmission",
                "downloader_type": "transmission",
                "status": "verifying",
                "added_at": __import__("time").time(),
            }]
        }

        class FakeTransmissionTorrent:
            hashString = info_hash
            status = "stopped"
            percent_done = 1.0

        class FakeTransmission:
            def __init__(self):
                self.started = []

            def get_torrents(self, ids=None):
                return [FakeTransmissionTorrent()], False

            def start_torrents(self, ids=None):
                self.started.append(ids)
                return True

        instance = FakeTransmission()
        self.plugin._UnCrossSeedChecker__get_services = lambda: {
            "Transmission": self.service(instance, "transmission")
        }

        self.plugin._UnCrossSeedChecker__poll_pending_crossseed()

        self.assertEqual([[info_hash]], instance.started)
        self.assertEqual("seeding", self.pending["items"][0]["status"])

    def test_aggregate_contents_preserves_sources_and_save_paths(self):
        torrents = [
            {
                "pieces_hash": "c" * 40,
                "info_hash": "1" * 40,
                "name": "Movie",
                "size": 100,
                "downloader": "qBittorrent",
                "downloader_type": "qbittorrent",
                "save_path": "/downloads/Movie",
                "comment": "",
                "source_sites": [],
            },
            {
                "pieces_hash": "c" * 40,
                "info_hash": "2" * 40,
                "name": "Movie",
                "size": 100,
                "downloader": "Transmission",
                "downloader_type": "transmission",
                "save_path": "/media/Movie",
                "comment": "",
                "source_sites": [],
            },
        ]
        contents = self.plugin._UnCrossSeedChecker__aggregate_contents(torrents)

        self.assertEqual(1, len(contents))
        self.assertEqual(
            ["qBittorrent", "Transmission"], contents[0]["downloaders"]
        )
        self.assertEqual(
            ["/downloads/Movie", "/media/Movie"], contents[0]["save_paths"]
        )
        self.assertEqual(
            ["qBittorrent", "Transmission"],
            [source["downloader"] for source in contents[0]["sources"]],
        )


class TransmissionNormalizeTest(UnCrossSeedCheckerBaseTest):
    def test_missing_unrequested_fields_do_not_break_normalization(self):
        class FakeTransmissionTorrent:
            hashString = "A" * 40
            name = "Movie"
            total_size = 1024
            tracker_list = ["https://tracker.site-a.example/announce?passkey=abc"]

            def __getattr__(self, name):
                raise KeyError(name)

        result = self.plugin_class._UnCrossSeedChecker__normalize_tr(
            FakeTransmissionTorrent()
        )

        self.assertEqual("a" * 40, result["info_hash"])
        self.assertEqual("Movie", result["name"])
        self.assertEqual(1024, result["size"])
        self.assertEqual("", result["save_path"])
        self.assertEqual("", result["comment"])
        self.assertEqual(0, result["added_on"])
        self.assertEqual(
            ["https://tracker.site-a.example/announce?passkey=abc"],
            result["trackers"],
        )


class QBittorrentNormalizeTest(UnCrossSeedCheckerBaseTest):
    def test_normalization_does_not_fetch_trackers_per_torrent(self):
        class FakeQbittorrentTorrent(dict):
            @property
            def trackers(self):
                raise AssertionError("不应逐条调用 qB Tracker API")

        result = self.plugin_class._UnCrossSeedChecker__normalize_qb(
            FakeQbittorrentTorrent({
                "hash": "A" * 40,
                "name": "Movie",
                "size": 1024,
                "save_path": "/downloads",
                "comment": "https://site-a.example/details.php?id=1",
                "tracker": "https://tracker.site-a.example/announce?passkey=abc",
            })
        )

        self.assertEqual("a" * 40, result["info_hash"])
        self.assertEqual(
            ["https://tracker.site-a.example/announce?passkey=abc"],
            result["trackers"],
        )


if __name__ == "__main__":
    unittest.main()
