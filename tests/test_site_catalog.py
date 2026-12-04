import unittest
import tempfile, os
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

from app.site_catalog import (
    SITE_CATALOG, SITE_ALIASES, SITE_DOMAINS, SITE_LABELS,
    canonical_site, get_site_label, domain_candidates_for_site,
)
from app.site_schema import CURATED_SITE_SCHEMAS, EXTRACTOR_BUILTIN_DEFAULTS, list_site_catalog
from app.insights import BUILTIN_EXTRACTORS, get_site_domains, list_available_extractors


class SiteCatalogTests(unittest.TestCase):
    def test_catalog_covers_every_curated_site(self):
        for site in CURATED_SITE_SCHEMAS:
            self.assertIn(canonical_site(site), SITE_CATALOG, site)

    def test_aliases_resolve_to_canonical_site(self):
        self.assertEqual(canonical_site("x"), "twitter")
        self.assertEqual(canonical_site("e926"), "e621")
        self.assertEqual(canonical_site("kemono"), "kemonoparty")
        self.assertEqual(canonical_site("KEMONOPARTY"), "kemonoparty")
        self.assertEqual(canonical_site("twitter"), "twitter")
        self.assertEqual(canonical_site(""), "")

    def test_alias_tables_share_one_definition(self):
        # site_schema derives its alias entries from the catalog, so the two
        # dicts must still agree on which keys exist.
        for key in CURATED_SITE_SCHEMAS:
            self.assertIn(key, EXTRACTOR_BUILTIN_DEFAULTS, key)

    def test_domains_unknown_site_is_empty(self):
        self.assertEqual(domain_candidates_for_site("not-a-real-extractor"), [])
        self.assertEqual(get_site_domains("not-a-real-extractor"), [])
        self.assertEqual(get_site_domains("x"), SITE_DOMAINS["twitter"])

    def test_label_falls_back_to_raw_key(self):
        self.assertEqual(get_site_label("twitter"), "Twitter / X")
        self.assertEqual(get_site_label("weird-site"), "weird-site")

    def test_derived_maps_stay_in_sync(self):
        self.assertEqual(set(BUILTIN_EXTRACTORS), set(SITE_DOMAINS))
        for key, (label, domains) in BUILTIN_EXTRACTORS.items():
            self.assertEqual(label, SITE_LABELS[key])
            self.assertEqual(domains, SITE_DOMAINS[key])

    def test_list_site_catalog_publishes_aliases(self):
        published = list_site_catalog()
        self.assertEqual(published["twitter"]["aliases"], ["x"])
        self.assertTrue(published["twitter"]["curated"])
        self.assertIn("e926", published["e621"]["aliases"])
        self.assertFalse(published["artstation"]["curated"])

    def test_extractors_always_have_a_label(self):
        for item in list_available_extractors():
            self.assertTrue(item["label"], item)
            self.assertIsInstance(item["domains"], list)


if __name__ == "__main__":
    unittest.main()
