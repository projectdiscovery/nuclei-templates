#!/usr/bin/env python3
"""
Keep the WordPress plugin detection templates current.

1. Discovery: reads the 200 most popular plugins from the official
   wordpress.org plugins API and creates a detection template, together with
   its helpers/wordpress/plugins/<slug>.txt version file, for any plugin that
   has no template yet. Existing templates are never rewritten, so manual
   edits and signatures survive.
2. Versions: refreshes helpers/wordpress/plugins/<slug>.txt for every plugin
   referenced by a template, which the templates use for outdated_version.

New template paths are written one per line to the file named by
--new-list, so CI can validate them and open a pull request for review.

Standard library only. Usage:
  python3 .github/scripts/wordpress-plugins-update.py [--new-list FILE] [--no-discovery]
"""

import argparse
import html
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
HELPERS = ROOT / "helpers/wordpress/plugins"
HELPER_REF = re.compile(r"helpers/wordpress/plugins/([a-z0-9._-]+)\.txt")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
VERSION = re.compile(r"^[0-9][0-9A-Za-z.\-]*$")
API = "https://api.wordpress.org/plugins/info/1.2/"
POPULAR_PAGES = 2  # 100 per page -> top 200
TOP_100_PAGES = 1

TEMPLATE = """id: wordpress-{slug}

info:
  name: {name}
  author: ricardomaia
  severity: info
  reference:
    - https://wordpress.org/plugins/{slug}/
  metadata:
    plugin_namespace: {slug}
    wpscan: https://wpscan.com/plugin/{slug}
  tags: tech,wordpress,wp-plugin,{top_tags},discovery

http:
  - method: GET
    path:
      - "{{{{BaseURL}}}}/wp-content/plugins/{slug}/readme.txt"

    payloads:
      last_version: helpers/wordpress/plugins/{slug}.txt

    extractors:
      - type: regex
        part: body
        internal: true
        name: internal_detected_version
        group: 1
        regex:
          - '(?i)Stable.tag:\\s?([\\w.]+)'

      - type: regex
        part: body
        name: detected_version
        group: 1
        regex:
          - '(?i)Stable.tag:\\s?([\\w.]+)'

    matchers-condition: or
    matchers:
      - type: dsl
        name: "outdated_version"
        dsl:
          - compare_versions(internal_detected_version, concat("< ", last_version))

      - type: regex
        part: body
        regex:
          - '(?i)Stable.tag:\\s?([\\w.]+)'
"""


def api_get(params):
    url = f"{API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "nuclei-templates-ci"})
    error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp), None
        except urllib.error.HTTPError as err:
            # Closed or removed plugins answer 404 with an error body.
            if err.code == 404:
                return None, "not found on wordpress.org (closed or removed)"
            error = f"HTTP {err.code}"
        except Exception as err:  # network hiccup, bad JSON
            error = str(err)
        time.sleep(2 * (attempt + 1))
    return None, error


def clean_version(value):
    version = str(value or "").strip()
    return version if VERSION.match(version) else None


def yaml_name(title):
    """Template name as a YAML scalar, quoted only when it has to be."""
    name = f"{' '.join(html.unescape(title).split())} Detection"
    risky = name[0] in "!&*[]{}|>'\"%@`#,?:-" or ": " in name or " #" in name
    return json.dumps(name, ensure_ascii=False) if risky else name


def popular_plugins():
    plugins = []
    for page in range(1, POPULAR_PAGES + 1):
        data, error = api_get({
            "action": "query_plugins",
            "request[browse]": "popular",
            "request[per_page]": "100",
            "request[page]": str(page),
            "request[fields][description]": "0",
            "request[fields][sections]": "0",
            "request[fields][short_description]": "0",
        })
        if error or not data.get("plugins"):
            raise RuntimeError(f"popular plugins page {page}: {error or 'empty response'}")
        for plugin in data["plugins"]:
            plugin["_top_tags"] = "top-100,top-200" if page <= TOP_100_PAGES else "top-200"
            plugins.append(plugin)
    return plugins


def existing_ids():
    ids = set()
    for template in ROOT.glob("http/**/*.yaml"):
        with template.open(encoding="utf-8", errors="ignore") as fh:
            first = fh.readline()
        if first.startswith("id: "):
            ids.add(first[4:].strip())
    return ids


def discover(new_list):
    created = []
    ids = existing_ids()
    for plugin in popular_plugins():
        slug = str(plugin.get("slug", ""))
        version = clean_version(plugin.get("version"))
        template = TEMPLATES / f"{slug}.yaml"
        if not SLUG.match(slug) or template.exists() or f"wordpress-{slug}" in ids:
            continue
        if not version:
            print(f"skipped new plugin {slug}: no usable version ({plugin.get('version')!r})")
            continue
        template.write_text(TEMPLATE.format(
            slug=slug, name=yaml_name(plugin.get("name") or slug), top_tags=plugin["_top_tags"],
        ), encoding="utf-8")
        (HELPERS / f"{slug}.txt").write_text(version, encoding="utf-8")
        created.append(template.relative_to(ROOT).as_posix())
        print(f"created {slug} ({version})")
    if new_list:
        Path(new_list).write_text("".join(f"{p}\n" for p in created), encoding="utf-8")
    return created


def latest_version(slug):
    data, error = api_get({
        "action": "plugin_information",
        "request[slug]": slug,
        "request[fields][sections]": "0",
    })
    if error:
        return None, error
    version = clean_version(data.get("version"))
    return (version, None) if version else (None, f"unexpected version {data.get('version')!r}")


def refresh_versions():
    slugs = set()
    for template in TEMPLATES.glob("*.yaml"):
        slugs.update(HELPER_REF.findall(template.read_text(encoding="utf-8")))
    slugs = sorted(slugs)
    if not slugs:
        print("no plugin templates found", file=sys.stderr)
        return 0, 0, []

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(slugs, pool.map(latest_version, slugs)))

    updated, skipped = 0, []
    for slug, (version, error) in results.items():
        if error:
            skipped.append(f"{slug}: {error}")
            continue
        helper = HELPERS / f"{slug}.txt"
        current = helper.read_text(encoding="utf-8").strip() if helper.exists() else None
        if current != version:
            helper.write_text(version, encoding="utf-8")
            print(f"{slug}: {current} -> {version}")
            updated += 1
    return len(slugs), updated, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--new-list", help="write paths of newly created templates to this file")
    parser.add_argument("--no-discovery", action="store_true", help="only refresh helper versions")
    args = parser.parse_args()

    HELPERS.mkdir(parents=True, exist_ok=True)
    created = [] if args.no_discovery else discover(args.new_list)
    checked, updated, skipped = refresh_versions()

    print(f"\n{len(created)} templates created, {checked} plugins checked, "
          f"{updated} helper files updated, {len(skipped)} skipped")
    for line in skipped:
        print(f"  skipped {line}")

    # Fail loudly if the API is broadly unreachable rather than silently doing nothing.
    return 1 if checked and len(skipped) > checked // 2 else 0


if __name__ == "__main__":
    sys.exit(main())
