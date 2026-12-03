import unittest
from unittest.mock import patch

from app import version


class VersionTests(unittest.TestCase):
    def test_failed_version_probe_is_retried_and_missing_tools_are_skipped(self):
        with patch.dict(version._SUCCESSFUL_VERSIONS, {}, clear=True):
            with patch(
                "app.version.shutil.which",
                side_effect=lambda binary: "/usr/bin/gallery-dl" if binary == "gallery-dl" else None,
            ), patch(
                "app.version._run_version",
                side_effect=["unavailable", "1.2.3"],
            ) as probe:
                first = version.get_versions()
                second = version.get_versions()

        self.assertEqual(first["gallery_dl"], "unavailable")
        self.assertEqual(second["gallery_dl"], "1.2.3")
        self.assertEqual(second["exiftool"], "unavailable")
        self.assertEqual(second["ffmpeg"], "unavailable")
        self.assertEqual(probe.call_count, 2)


if __name__ == "__main__":
    unittest.main()
