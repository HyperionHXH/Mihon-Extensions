import hashlib
import json
import tempfile
import unittest
import os
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import build_index
import sync_hyperion
import validate_index


class DeduplicateTests(unittest.TestCase):
    def extension(self, package: str, repository: str, priority: int, allow_duplicate: bool = False):
        return {
            "name": package,
            "packageName": package,
            "versionName": "1.0.0",
            "sources": [{"id": package, "homeUrl": "https://www.pixiv.net"}],
            "_repository": repository,
            "_priority": priority,
            "_allowDuplicateSite": allow_duplicate,
        }

    def test_explicit_site_coexistence_preserves_both_packages(self):
        pixez = self.extension("pixez", "custom", 1000, allow_duplicate=True)
        pixiv = self.extension("pixiv", "upstream", 100)

        included, excluded = build_index.deduplicate([pixez, pixiv])

        self.assertEqual({item["packageName"] for item in included}, {"pixez", "pixiv"})
        self.assertEqual(excluded, [])


class MaintainedExtensionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.upstream = self.root / "upstream"
        self.cert = "1" * 64
        self.package = "eu.kanade.tachiyomi.extension.en.ehentai"
        self.write(self.root / "config/sources.json", {
            "custom": {"signingKey": self.cert, "extensions": [{
                "repository": "Hyperion E-Hentai", "sourceInfo": "config/ehentai-source-info.json",
                "apk": "apk/old.apk", "jar": "jar/old.jar",
            }]},
        })
        self.info = self.root / "config/ehentai-source-info.json"
        self.write(self.info, {"versionCode": 36, "versionName": "1.6.36",
                              "extensionLib": "1.6", "sources": [{"id": 123}],
                              "module": "en.ehentai", "name": "E-Hentai", "packageName": self.package,
                              "contentWarning": 3})
        self.write(self.upstream / "index.json", {
            "signingKey": self.cert, "extensionList": {"extensions": [{
                "packageName": self.package, "versionCode": "38", "versionName": "1.6.38",
                "extensionLib": "1.6", "contentWarning": "CONTENT_WARNING_NSFW", "sources": [{
                    "id": "123", "name": "E-Hentai", "language": "en", "homeUrl": "https://example.org",
                }],
            }]},
        })
        self.assets = {}
        for kind in ("apk", "jar"):
            relative = f"{kind}/tachiyomi-en.ehentai-v1.6.38.{kind}"
            payload = f"signed release {kind}".encode()
            (self.upstream / relative).parent.mkdir()
            (self.upstream / relative).write_bytes(payload)
            self.assets[relative] = payload
        self.write(self.upstream / "checksums.json", {
            name: hashlib.sha256(payload).hexdigest() for name, payload in self.assets.items()
        })
        (self.root / "repo/apk").mkdir(parents=True)
        (self.root / "repo/jar").mkdir()

    def write(self, path, document):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document), encoding="utf-8")

    def test_valid_increment_is_repeatable_and_mirrors_original_bytes(self):
        with patch.object(sync_hyperion, "verify_apk", return_value=self.cert):
            sync_hyperion.sync(self.upstream, self.root, "apksigner", "aapt")
            sync_hyperion.sync(self.upstream, self.root, "apksigner", "aapt")
        for relative, payload in self.assets.items():
            self.assertEqual((self.root / "repo" / relative).read_bytes(), payload)
        self.assertEqual(build_index.read_json(self.info)["versionCode"], 38)
        config = build_index.read_json(self.root / "config/sources.json")
        entry = config["custom"]["extensions"][0]
        self.assertEqual({entry["apk"], entry["jar"]}, set(self.assets))

    def test_corrupt_jar_or_changed_certificate_keeps_previous_release(self):
        for bad_jar in (True, False):
            with self.subTest(bad_jar=bad_jar):
                relative = next(name for name in self.assets if name.endswith(".jar"))
                (self.upstream / relative).write_bytes(b"corrupt" if bad_jar else self.assets[relative])
                with patch.object(sync_hyperion, "verify_apk", side_effect=ValueError("certificate changed")):
                    with self.assertRaisesRegex(ValueError, "checksum mismatch" if bad_jar else "certificate changed"):
                        sync_hyperion.sync(self.upstream, self.root, "apksigner", "aapt")
                self.assertEqual(build_index.read_json(self.info)["versionCode"], 36)
                self.assertFalse(any((self.root / "repo" / name).exists() for name in self.assets))

    def test_missing_second_release_does_not_advance_first(self):
        path = self.root / "config/sources.json"
        config = build_index.read_json(path)
        info_path = "config/komiic-source-info.json"
        self.write(self.root / info_path, {"packageName": "eu.kanade.tachiyomi.extension.zh.komiic"})
        config["custom"]["extensions"].append({"sourceInfo": info_path})
        self.write(path, config)
        with patch.object(sync_hyperion, "verify_apk", return_value=self.cert):
            with self.assertRaisesRegex(ValueError, "Missing maintained release"):
                sync_hyperion.sync(self.upstream, self.root, "apksigner", "aapt")
        self.assertEqual(build_index.read_json(self.info)["versionCode"], 36)
        self.assertFalse(any((self.root / "repo" / name).exists() for name in self.assets))

    def test_staged_apk_and_jar_need_matching_bytes_before_index_can_ship(self):
        with patch.object(sync_hyperion, "verify_apk", return_value=self.cert):
            sync_hyperion.sync(self.upstream, self.root, "apksigner", "aapt")
        config_path = self.root / "config/sources.json"
        config = build_index.read_json(config_path)
        base = "https://example.org/repo"
        config["custom"]["repositoryBaseUrl"] = base
        self.write(config_path, config)
        entry = config["custom"]["extensions"][0]
        repo = self.root / "repo"
        self.write(repo / "checksums.json", build_index.read_json(self.upstream / "checksums.json"))
        self.write(repo / "index.json", {"extensionList": {"extensions": [{
            "packageName": self.package, "versionCode": "38", "sources": [{"id": "123"}],
            "resources": {"apkUrl": f"{base}/{entry['apk']}", "iconUrl": f"{base}/icon.png"},
        }]}})
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            argv = ["validate_index.py", "--check-urls", "--check-staged-assets"]
            with patch("sys.argv", argv), patch.object(validate_index, "check_url") as network:
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    self.assertEqual(validate_index.main(), 0)
                    (repo / entry["jar"]).unlink()
                    self.assertEqual(validate_index.main(), 1)
                network.assert_not_called()
        finally:
            os.chdir(previous)

    def test_missing_upstream_index_identifies_repository_and_url(self):
        url = "https://example.org/retired/index.min.json"
        with patch.object(build_index, "fetch_json", side_effect=HTTPError(url, 404, "Not Found", {}, None)):
            with self.assertRaisesRegex(ValueError, r"Connector index .*index\.min\.json.*404"):
                build_index.load_repository({"name": "Connector", "indexUrl": url})


if __name__ == "__main__":
    unittest.main()
