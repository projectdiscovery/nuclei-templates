#!/usr/bin/env python3
"""
Refresh the latest-version helper files used by the WordPress plugin
detection templates.

Each template in http/technologies/wordpress/plugins/ compares the version it
finds on a target against helpers/wordpress/plugins/<slug>.txt to report
outdated_version. This script reads the current release of every referenced
plugin from the official wordpress.org plugins API and rewrites only those
.txt files. It never creates, edits or deletes templates, so template
signatures are untouched.

Standard library only. Usage: python3 .github/scripts/wordpress-plugins-update.py
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "http/technologies/wordpress/plugins"
HELPER_REF = re.compile(r"helpers/wordpress/plugins/([a-z0-9._-]+)\.txt")
VERSION = re.compile(r"^[0-9][0-9A-Za-z.\-]*$")
API = "https://api.wordpress.org/plugins/info/1.2/"


def referenced_slugs():
    slugs = set()
    for template in TEMPLATES.glob("*.yaml"):
        slugs.update(HELPER_REF.findall(template.read_text(encoding="utf-8")))
    return sorted(slugs)


def latest_version(slug):
    query = urllib.parse.urlencode({
        "action": "plugin_information",
        "request[slug]": slug,
        "request[fields][sections]": "0",
    })
    req = urllib.request.Request(f"{API}?{query}", headers={"User-Agent": "nuclei-templates-ci"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.load(resp)
            break
        except urllib.error.HTTPError as err:
            # Closed or removed plugins answer 404 with an error body.
            if err.code == 404:
                return None, "not found on wordpress.org (closed or removed)"
            error = f"HTTP {err.code}"
        except Exception as err:  # network hiccup, bad JSON
            error = str(err)
        time.sleep(2 * (attempt + 1))
    else:
        return None, error

    version = str(data.get("version") or "").strip()
    if not VERSION.match(version):
        return None, f"unexpected version {version!r}"
    return version, None


def main():
    slugs = referenced_slugs()
    if not slugs:
        print("no plugin templates found", file=sys.stderr)
        return 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(slugs, pool.map(latest_version, slugs)))

    updated, skipped = 0, []
    for slug, (version, error) in results.items():
        if error:
            skipped.append(f"{slug}: {error}")
            continue
        helper = ROOT / f"helpers/wordpress/plugins/{slug}.txt"
        current = helper.read_text(encoding="utf-8").strip() if helper.exists() else None
        if current != version:
            helper.write_text(version, encoding="utf-8")
            print(f"{slug}: {current} -> {version}")
            updated += 1

    print(f"\n{len(slugs)} plugins checked, {updated} helper files updated, {len(skipped)} skipped")
    for line in skipped:
        print(f"  skipped {line}")

    # Fail loudly if the API is broadly unreachable rather than silently doing nothing.
    return 1 if len(skipped) > len(slugs) // 2 else 0


if __name__ == "__main__":
    sys.exit(main())
