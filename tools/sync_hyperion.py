#!/usr/bin/env python3
"""Sync the published Hyperion APKs and JARs without rebuilding or resigning them."""

import argparse
import shutil
from pathlib import Path

from archive_extensions import read_json, sha256_file, verify_apk, write_json

CONTENT_WARNINGS = {"CONTENT_WARNING_SAFE": 1, "CONTENT_WARNING_MIXED": 2, "CONTENT_WARNING_NSFW": 3}


def verify_release(upstream, root, extension, info, digests, apksigner, aapt, signing_key):
    code = int(extension["versionCode"])
    version = extension["versionName"]
    package = info["packageName"]
    if code < info["versionCode"] or (code == info["versionCode"] and version != info["versionName"]):
        raise ValueError(f"{package}: version would regress or reuse a version code")
    if (extension["extensionLib"] != info["extensionLib"]
            or [str(s["id"]) for s in info["sources"]] != [s["id"] for s in extension["sources"]]):
        raise ValueError(f"{package}: source identity or compatibility changed")
    if version != f"{info['extensionLib']}.{code}":
        raise ValueError(f"{package}: invalid release version")

    stem = f"tachiyomi-{info['module']}-v{version}"
    assets = {kind: f"{kind}/{stem}.{kind}" for kind in ("apk", "jar")}
    for relative in assets.values():
        source = upstream / relative
        destination = root / "repo" / relative
        if sha256_file(source) != digests[relative]:
            raise ValueError(f"Published checksum mismatch: {relative}")
        if destination.is_file() and sha256_file(destination) != digests[relative]:
            raise ValueError(f"Refusing to replace existing release bytes: {relative}")
    verify_apk(upstream / assets["apk"], extension, apksigner, aapt, signing_key)
    return assets


def sync(upstream: Path, root: Path, apksigner: str, aapt: str) -> None:
    config_path = root / "config/sources.json"
    config = read_json(config_path)
    custom = config["custom"]
    signing_key = custom["signingKey"]
    index = read_json(upstream / "index.json")
    if index["signingKey"] != signing_key:
        raise ValueError("Hyperion repository signing key changed")
    extensions = index["extensionList"]["extensions"]
    by_package = {extension["packageName"]: extension for extension in extensions}
    if len(by_package) != len(extensions):
        raise ValueError("Duplicate package in Hyperion index")
    digests = read_json(upstream / "checksums.json")
    verified = []
    for entry in custom["extensions"]:
        info_path = root / entry["sourceInfo"]
        info = read_json(info_path)
        extension = by_package.pop(info["packageName"], None)
        if extension is None:
            raise ValueError(f"Missing maintained release: {info['packageName']}")
        assets = verify_release(upstream, root, extension, info, digests, apksigner, aapt, signing_key)
        updated = {
            **info,
            "versionCode": int(extension["versionCode"]),
            "versionName": extension["versionName"],
            "contentWarning": CONTENT_WARNINGS[extension["contentWarning"]],
            "sources": [
                {
                    "id": int(source["id"]),
                    "name": source["name"],
                    "lang": source["language"],
                    "baseUrl": source["homeUrl"],
                    **({"mirrorUrls": source["mirrorUrls"]} if source.get("mirrorUrls") else {}),
                }
                for source in extension["sources"]
            ],
        }
        verified.append((entry, info_path, info, updated, assets))
    if by_package:
        raise ValueError(f"Unconfigured Hyperion packages: {', '.join(sorted(by_package))}")

    changed = False
    for entry, info_path, info, updated, assets in verified:
        for relative in assets.values():
            destination = root / "repo" / relative
            if not destination.exists():
                shutil.copyfile(upstream / relative, destination)
        if info != updated:
            write_json(info_path, updated)
        if any(entry[kind] != path for kind, path in assets.items()):
            entry.update(assets)
            changed = True
        print(f"Verified maintained {info['name']} {updated['versionName']}")
    if changed:
        write_json(config_path, config)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("--apksigner", required=True)
    parser.add_argument("--aapt", required=True)
    args = parser.parse_args()
    sync(args.upstream, Path(__file__).resolve().parents[1], args.apksigner, args.aapt)


if __name__ == "__main__":
    main()
