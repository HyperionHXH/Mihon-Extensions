#!/usr/bin/env python3
"""Sync the published E-Hentai APK/JAR without rebuilding or resigning them."""

import argparse
import re
import shutil
from pathlib import Path

from archive_extensions import read_json, sha256_file, verify_apk, write_json

PACKAGE = "eu.kanade.tachiyomi.extension.en.ehentai"


def sync(upstream: Path, root: Path, apksigner: str, aapt: str) -> None:
    config_path = root / "config/sources.json"
    config = read_json(config_path)
    signing_key = next(r["signingKey"] for r in config["komikkuRepositories"]
                       if r["packageName"] == PACKAGE)
    index = read_json(upstream / "index.json")
    if index["signingKey"] != signing_key:
        raise ValueError("E-Hentai repository signing key changed")
    extensions = [e for e in index["extensionList"]["extensions"]
                  if e["packageName"] == PACKAGE]
    if len(extensions) != 1:
        raise ValueError("Expected exactly one maintained E-Hentai extension")
    extension = extensions[0]
    entry = next(e for e in config["custom"]["extensions"]
                 if e["repository"] == "Hyperion E-Hentai")
    info_path = root / entry["sourceInfo"]
    info = read_json(info_path)
    code = int(extension["versionCode"])
    version = extension["versionName"]
    if code < info["versionCode"] or (code == info["versionCode"] and version != info["versionName"]):
        raise ValueError("E-Hentai version would regress or reuse a version code")
    if (extension["extensionLib"] != info["extensionLib"]
            or extension["contentWarning"] != "CONTENT_WARNING_NSFW"
            or [str(s["id"]) for s in info["sources"]] != [s["id"] for s in extension["sources"]]):
        raise ValueError("E-Hentai source identity or compatibility changed")
    if not re.fullmatch(re.escape(info["extensionLib"]) + r"\.[0-9]+", version):
        raise ValueError("Invalid E-Hentai release version")

    digests = read_json(upstream / "checksums.json")
    assets = {kind: f"{kind}/tachiyomi-en.ehentai-v{version}.{kind}" for kind in ("apk", "jar")}
    for relative in assets.values():
        source = upstream / relative
        destination = root / "repo" / relative
        if sha256_file(source) != digests[relative]:
            raise ValueError(f"Published checksum mismatch: {relative}")
        if destination.is_file() and sha256_file(destination) != digests[relative]:
            raise ValueError(f"Refusing to replace existing release bytes: {relative}")
    verify_apk(upstream / assets["apk"], extension, apksigner, aapt, signing_key)

    for relative in assets.values():
        destination = root / "repo" / relative
        if not destination.exists():
            shutil.copyfile(upstream / relative, destination)
    if code != info["versionCode"]:
        info.update(versionCode=code, versionName=version)
        entry.update(assets)
        write_json(info_path, info)
        write_json(config_path, config)
    print(f"Verified maintained E-Hentai {version} ({code})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("--apksigner", required=True)
    parser.add_argument("--aapt", required=True)
    args = parser.parse_args()
    sync(args.upstream, Path(__file__).resolve().parents[1], args.apksigner, args.aapt)


if __name__ == "__main__":
    main()
