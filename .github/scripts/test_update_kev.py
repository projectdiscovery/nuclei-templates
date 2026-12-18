"""Regression tests for the scheduled KEV tag update."""

import importlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

kev = importlib.import_module("update-kev")


def page(ids, **metadata):
    return Mock(json=Mock(return_value={
        "_meta": metadata,
        "data": [{"cve": [cve]} for cve in ids],
    }))


class VulnCheckCatalogTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.template = root / "http/cves/2025/CVE-2025-9999.yaml"
        self.template.parent.mkdir(parents=True)
        self.template.write_text("id: CVE-2025-9999\ninfo:\n  tags: cve,vkev\n")
        self.updater = kev.EnhancedKEVUpdater(root)
        self.updater.vulncheck_api_key = "test"
        self.get = self.enterContext(patch.object(kev.requests, "get"))
        self.enterContext(patch.object(kev.time, "sleep"))
        self.enterContext(patch.object(self.updater, "fetch_cisa_kev_data", return_value=set()))

    def test_failed_third_page_cannot_remove_a_tag(self):
        # Cross the existing >100 CVE guard before the request fails.
        ids = [f"CVE-2025-{i}" for i in range(1000, 1101)]
        self.get.side_effect = [
            page(ids[:100], page=1, total_pages=3, next_cursor="second"),
            page(ids[100:], page=2, total_pages=3, next_cursor="third"),
            *[kev.requests.Timeout()] * kev.MAX_RETRIES,
        ]
        original = self.template.read_bytes()
        with self.assertRaises(kev.requests.Timeout):
            self.updater.run()
        self.assertEqual(self.template.read_bytes(), original)
        retries = self.get.call_args_list[2:]
        self.assertEqual(len(retries), kev.MAX_RETRIES)
        for call in retries:
            self.assertEqual(call.kwargs["params"]["cursor"], "third")

    def test_complete_catalog_updates_tags_in_both_directions(self):
        added = self.template.with_name("CVE-2025-1100.yaml")
        added.write_text("id: CVE-2025-1100\ninfo:\n  tags: cve\n")
        ids = [f"CVE-2025-{i}" for i in range(1000, 1101)]
        self.get.side_effect = [
            page(ids[:100], next_cursor="second"), page(ids[100:]),
        ]
        self.updater.run()
        self.assertIn("tags: cve\n", self.template.read_text())
        self.assertIn("tags: cve,vkev\n", added.read_text())
        self.assertEqual(self.get.call_args_list[0].kwargs["params"],
                         {"limit": kev.VULNCHECK_PAGE_SIZE, "start_cursor": "true"})
        self.assertEqual(self.get.call_args_list[1].kwargs["params"],
                         {"limit": kev.VULNCHECK_PAGE_SIZE, "cursor": "second"})

    def test_retry_recovers_on_the_same_cursor(self):
        self.get.side_effect = [
            page(["CVE-2025-1001"], next_cursor="continue"),
            kev.requests.Timeout(),
            page(["CVE-2025-1002"]),
        ]
        self.assertEqual(self.updater.fetch_vulncheck_kev_data(),
                         {"CVE-2025-1001", "CVE-2025-1002"})
        self.assertEqual(self.get.call_args_list[1], self.get.call_args_list[2])

    def test_malformed_page_does_not_publish_prefix(self):
        for body in ({"data": []}, {"_meta": {}},
                     {"_meta": {"truncated": True}, "data": []},
                     {"_meta": {}, "data": [{"cve": "CVE-2025-1111"}]}):
            with self.subTest(body=body):
                self.get.side_effect = [
                    page(["CVE-2025-1111"], next_cursor="second"),
                    Mock(json=Mock(return_value=body)),
                ]
                with self.assertRaises(ValueError):
                    self.updater.fetch_vulncheck_kev_data()

    def test_repeated_cursor_aborts(self):
        self.get.side_effect = [page([], next_cursor="loop")] * 2
        with self.assertRaises(ValueError):
            self.updater.fetch_vulncheck_kev_data()
        self.assertEqual(self.get.call_count, 2)

    def test_missing_key_preserves_vkev_and_allows_cisa_update(self):
        self.updater.vulncheck_api_key = None
        self.updater.fetch_cisa_kev_data.return_value = {"CVE-2025-9999"}
        self.updater.run()
        self.get.assert_not_called()
        self.assertIn("tags: cve,vkev,kev\n", self.template.read_text())


if __name__ == "__main__":
    unittest.main()
