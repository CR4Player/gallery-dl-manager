import asyncio
import json
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

try:
    from app.api import create_app
except ImportError:
    create_app = None
from app.config_manager import get_app_settings
from app.db import Database
from app.dedup import (
    PayloadIndexManager,
    clean_duplicate_files,
    compute_payload_hash,
    dedup_downloaded_files,
    infer_site_from_path,
    list_duplicate_groups,
)
from app.runner import TaskManager, parse_gallery_dl_line


def _make_jpeg(scan_bytes: bytes, *, exif_payload: bytes | None = None, comment: bytes | None = None) -> bytes:
    parts = [b"\xff\xd8"]
    if exif_payload is not None:
        seg = b"Exif\x00\x00" + exif_payload
        parts.append(b"\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg)
    if comment is not None:
        parts.append(b"\xff\xfe" + struct.pack(">H", len(comment) + 2) + comment)
    # Minimal APP0 segment (kept in payload)
    app0 = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    parts.append(b"\xff\xe0" + struct.pack(">H", len(app0) + 2) + app0)
    parts.append(b"\xff\xda" + scan_bytes + b"\xff\xd9")
    return b"".join(parts)


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I4s", len(data), ctype) + data + struct.pack(">I", crc)


def _make_png(idat_data: bytes, *, extra_chunks: list[tuple[bytes, bytes]] | None = None) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    chunks = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    for ctype, data in extra_chunks or []:
        chunks.append(_png_chunk(ctype, data))
    chunks.append(_png_chunk(b"IDAT", idat_data))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)


def _riff_chunk(fourcc: bytes, data: bytes) -> bytes:
    pad = b"\x00" if len(data) & 1 else b""
    return struct.pack("<4sI", fourcc, len(data)) + data + pad


def _make_webp(vp8_data: bytes, *, exif_data: bytes | None = None, xmp_data: bytes | None = None) -> bytes:
    body = bytearray()
    if exif_data is not None or xmp_data is not None:
        flags = (0x08 if exif_data else 0) | (0x04 if xmp_data else 0)
        vp8x = struct.pack("<I", flags) + b"\x00\x00\x00" + b"\x00\x00\x00"
        body += _riff_chunk(b"VP8X", vp8x)
    body += _riff_chunk(b"VP8 ", vp8_data)
    if exif_data is not None:
        body += _riff_chunk(b"EXIF", exif_data)
    if xmp_data is not None:
        body += _riff_chunk(b"XMP ", xmp_data)
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + bytes(body)


def _mp4_box(btype: bytes, payload: bytes, *, extended: bool = False) -> bytes:
    if extended:
        return struct.pack(">I4sQ", 1, btype, 16 + len(payload)) + payload
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


async def _asgi_request(app, method: str, path: str, *, body: dict | None = None) -> tuple[int, bytes]:
    hdrs: list[tuple[bytes, bytes]] = []
    payload = b""
    if method in ("POST", "PUT", "DELETE", "PATCH"):
        hdrs.append((b"x-requested-with", b"fetch"))
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        hdrs.append((b"content-type", b"application/json"))
        hdrs.append((b"content-length", str(len(payload)).encode("latin-1")))
    path_only, _, qs = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path_only,
        "raw_path": path_only.encode("latin-1"),
        "query_string": qs.encode("latin-1"),
        "headers": hdrs,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8766),
    }
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        return {"type": "http.disconnect"}

    status = 500
    chunks: list[bytes] = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = int(msg["status"])
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app(scope, receive, send)
    return status, b"".join(chunks)


class PayloadDedupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.dl_dir = self.root / "downloads"
        self.data_dir.mkdir()
        self.dl_dir.mkdir()
        self.env_patch = patch.dict(
            "os.environ",
            {
                "DATA_DIR": str(self.data_dir),
                "DOWNLOAD_DIR": str(self.dl_dir),
                "WEB_AUTH_DISABLED": "true",
            },
        )
        self.env_patch.start()
        self.db = Database(self.data_dir / "app.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def _write(self, rel: str, content: bytes) -> Path:
        p = self.dl_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def test_jpeg_payload_hash_ignores_exif_and_com_only(self) -> None:
        p1 = self._write("twitter/u/a.jpg", _make_jpeg(b"\x01\x02\x03\x04"))
        p2 = self._write("twitter/u/b.jpg", _make_jpeg(b"\x01\x02\x03\x04", exif_payload=b"2026:12:19 10:00:00", comment=b"hello"))
        p3 = self._write("twitter/u/c.jpg", _make_jpeg(b"\x01\x02\x03\x05", exif_payload=b"2026:12:19 10:00:00"))
        self.assertEqual(compute_payload_hash(p1), compute_payload_hash(p2))
        self.assertNotEqual(compute_payload_hash(p1)[0], compute_payload_hash(p3)[0])

    def test_png_payload_hash_ignores_metadata_chunks(self) -> None:
        p1 = self._write("twitter/u/a.png", _make_png(b"pixeldata"))
        p2 = self._write(
            "twitter/u/b.png",
            _make_png(
                b"pixeldata",
                extra_chunks=[(b"eXIf", b"date1"), (b"tEXt", b"k\x00v"), (b"tIME", b"\x07\xea\x0c\x13\x00\x00\x00")],
            ),
        )
        p3 = self._write("twitter/u/c.png", _make_png(b"pixeldatb"))
        self.assertEqual(compute_payload_hash(p1), compute_payload_hash(p2))
        self.assertNotEqual(compute_payload_hash(p1)[0], compute_payload_hash(p3)[0])

    def test_webp_payload_hash_matches_simple_and_extended_exif(self) -> None:
        p1 = self._write("twitter/u/a.webp", _make_webp(b"vp8frame123"))
        p2 = self._write("twitter/u/b.webp", _make_webp(b"vp8frame123", exif_data=b"exifbytes", xmp_data=b"<xmp/>"))
        p3 = self._write("twitter/u/c.webp", _make_webp(b"vp8frame999", exif_data=b"exifbytes"))
        self.assertEqual(compute_payload_hash(p1), compute_payload_hash(p2))
        self.assertNotEqual(compute_payload_hash(p1)[0], compute_payload_hash(p3)[0])

    def test_mp4_payload_hash_ignores_moov_and_supports_64bit_box(self) -> None:
        mdat_bytes = b"\x00\x11\x22\x33" * 20
        p1 = self._write("twitter/u/a.mp4", _mp4_box(b"ftyp", b"isom") + _mp4_box(b"moov", b"date=2024") + _mp4_box(b"mdat", mdat_bytes))
        p2 = self._write(
            "twitter/u/b.mp4",
            _mp4_box(b"ftyp", b"mp42") + _mp4_box(b"moov", b"date=2026+udta-longer") + _mp4_box(b"mdat", mdat_bytes, extended=True),
        )
        p3 = self._write("twitter/u/c.mp4", _mp4_box(b"ftyp", b"isom") + _mp4_box(b"mdat", mdat_bytes + b"\xff"))
        self.assertEqual(compute_payload_hash(p1), compute_payload_hash(p2))
        self.assertNotEqual(compute_payload_hash(p1)[0], compute_payload_hash(p3)[0])

    def test_same_site_isolation_and_cross_site_preserved(self) -> None:
        orig_tw = self._write("twitter/user/[2024-08-11] 1822649679848550737_p1 @a.jpg", _make_jpeg(b"samepic"))
        self.assertEqual(infer_site_from_path(orig_tw, self.dl_dir), "twitter")
        res1 = dedup_downloaded_files(self.db, [str(orig_tw)], download_dir=self.dl_dir, delete_duplicates=True)
        self.assertEqual(len(res1["kept"]), 1)
        self.assertEqual(len(res1["deleted"]), 0)

        # Same payload under bluesky (alias bsky) must NOT be deleted
        bsky_copy = self._write("bsky/user/[2024-08-11] 3l3ccxfxtfy25_p1.jpg", _make_jpeg(b"samepic", exif_payload=b"bsky"))
        self.assertEqual(infer_site_from_path(bsky_copy, self.dl_dir), "bluesky")
        res2 = dedup_downloaded_files(self.db, [str(bsky_copy)], download_dir=self.dl_dir, delete_duplicates=True)
        self.assertEqual(len(res2["kept"]), 1)
        self.assertEqual(len(res2["deleted"]), 0)
        self.assertTrue(bsky_copy.is_file())

        # Same payload under twitter MUST be deleted
        repost_tw = self._write("twitter/user/[2026-12-17] 2133586030200852963_p1 @a.jpg", _make_jpeg(b"samepic", exif_payload=b"2026"))
        res3 = dedup_downloaded_files(self.db, [str(repost_tw)], download_dir=self.dl_dir, delete_duplicates=True)
        self.assertEqual(len(res3["kept"]), 0)
        self.assertEqual(len(res3["deleted"]), 1)
        self.assertFalse(repost_tw.exists())
        self.assertTrue(orig_tw.is_file())
        self.assertTrue(bsky_copy.is_file())

    def test_stale_db_entry_is_pruned_instead_of_deleting_new_file(self) -> None:
        old = self._write("twitter/user/[2024-01-01] 1700000000000000001_p1 @a.jpg", _make_jpeg(b"stale"))
        dedup_downloaded_files(self.db, [str(old)], download_dir=self.dl_dir)
        old.unlink()

        new = self._write("twitter/user/[2026-01-01] 2000000000000000002_p1 @a.jpg", _make_jpeg(b"stale", exif_payload=b"new"))
        res = dedup_downloaded_files(self.db, [str(new)], download_dir=self.dl_dir, delete_duplicates=True)
        self.assertEqual(len(res["kept"]), 1)
        self.assertEqual(len(res["deleted"]), 0)
        self.assertTrue(new.is_file())
        with self.db.session() as conn:
            rows = [r["file_path"] for r in conn.execute("SELECT file_path FROM media_payload_hashes").fetchall()]
        self.assertEqual(rows, [str(new.resolve())])

    def test_same_run_keeps_earliest_tweet_id(self) -> None:
        newer = self._write("twitter/user/[2026-12-17] 2133586030200852963_p1 @a.jpg", _make_jpeg(b"pair", exif_payload=b"2026"))
        older = self._write("twitter/user/[2024-08-11] 1822649679848550737_p1 @a.jpg", _make_jpeg(b"pair"))
        res = dedup_downloaded_files(self.db, [str(newer), str(older)], download_dir=self.dl_dir, delete_duplicates=True)
        self.assertEqual(res["kept"], [str(older.resolve())])
        self.assertEqual([d["file_path"] for d in res["deleted"]], [str(newer.resolve())])
        self.assertTrue(older.is_file())
        self.assertFalse(newer.exists())

    def test_execute_run_deletes_same_site_duplicate_and_logs(self) -> None:
        orig = self._write("twitter/user/[2024-08-11] 1822649679848550737_p1 @a.jpg", _make_jpeg(b"runpayload"))
        dedup_downloaded_files(self.db, [str(orig)], download_dir=self.dl_dir)

        dup = self._write("twitter/user/[2026-12-17] 2133586030200852963_p1 @a.jpg", _make_jpeg(b"runpayload", exif_payload=b"2026"))
        unique_new = self._write("twitter/user/[2026-12-18] 2133999999999999999_p1 @b.jpg", _make_jpeg(b"uniquepayload"))
        dl_prefix = str(self.dl_dir).rstrip("/") + "/"
        dup_line = f"{dl_prefix}twitter/user/[2026-12-17] 2133586030200852963_p1 @a.jpg"
        unique_line = f"{dl_prefix}twitter/user/[2026-12-18] 2133999999999999999_p1 @b.jpg"

        mgr = TaskManager(self.db)
        run_id = mgr.enqueue_adhoc(urls=["https://x.com/user/likes"])

        class FakeProc:
            pid = 99997
            returncode = 0

            def __init__(self):
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_data(f"{dup_line}\n".encode("utf-8"))
                self.stdout.feed_data(f"{unique_line}\n".encode("utf-8"))
                self.stdout.feed_eof()

            async def wait(self):
                return 0

        async def fake_exec(*_cmd, **_kwargs):
            return FakeProc()

        with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
            asyncio.run(mgr._execute_run(run_id))

        self.assertFalse(dup.exists())
        self.assertTrue(orig.is_file())
        self.assertTrue(unique_new.is_file())

        with self.db.session() as conn:
            run_row = conn.execute(
                "SELECT status, downloaded_count, dedup_deleted_count, log_file FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            file_rows = {
                r["file_path"]: r["status"]
                for r in conn.execute("SELECT file_path, status FROM run_files WHERE run_id = ?", (run_id,)).fetchall()
            }
        self.assertEqual(run_row["status"], "success")
        self.assertEqual(run_row["downloaded_count"], 2)
        self.assertEqual(run_row["dedup_deleted_count"], 1)
        self.assertEqual(file_rows[dup_line], "deduplicated")
        self.assertEqual(file_rows[unique_line], "downloaded")
        log_text = Path(run_row["log_file"]).read_text(encoding="utf-8")
        self.assertIn("[dedup][delete]", log_text)
        self.assertEqual(parse_gallery_dl_line("[dedup][delete] removed dup")["kind"], "dedup_deleted")
        self.assertEqual(parse_gallery_dl_line("[dedup][warn] err")["kind"], "dedup_warn")

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_dedup_api_index_groups_clean_and_guards(self) -> None:
        tw1 = self._write("twitter/u/[2024-08-11] 1822649679848550737_p1 @a.jpg", _make_jpeg(b"apipayload"))
        tw2 = self._write("twitter/u/[2026-12-17] 2133586030200852963_p1 @a.jpg", _make_jpeg(b"apipayload", exif_payload=b"2026"))
        bs1 = self._write("bluesky/u/[2024-08-11] 3l3ccxfxtfy25_p1.jpg", _make_jpeg(b"apipayload", exif_payload=b"bs"))
        outside = self.root / "outside.jpg"
        outside.write_bytes(_make_jpeg(b"apipayload"))

        app = create_app(self.db)

        async def _run():
            st, body = await _asgi_request(app, "POST", "/api/dedup/index", body={})
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(body)["started"])

            for _ in range(50):
                st, body = await _asgi_request(app, "GET", "/api/dedup/status")
                self.assertEqual(st, 200)
                status = json.loads(body)
                if not status["running"]:
                    break
                await asyncio.sleep(0.05)
            self.assertFalse(status["running"])
            self.assertEqual(status["total_indexed"], 3)
            self.assertEqual(status["duplicate_groups"], 1)
            self.assertEqual(status["duplicate_files"], 1)

            st, body = await _asgi_request(app, "GET", "/api/dedup/groups")
            self.assertEqual(st, 200)
            groups = json.loads(body)["groups"]
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["site"], "twitter")
            self.assertEqual(groups[0]["keep"]["file_path"], str(tw1.resolve()))
            self.assertEqual([d["file_path"] for d in groups[0]["duplicates"]], [str(tw2.resolve())])

            # Reject path outside download_dir
            st, body = await _asgi_request(app, "POST", "/api/dedup/clean", body={"file_paths": [str(outside)]})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["deleted_count"], 0)
            self.assertTrue(outside.is_file())

            # Clean all same-site duplicates
            st, body = await _asgi_request(app, "POST", "/api/dedup/clean", body={"all_same_site": True})
            self.assertEqual(st, 200)
            cleaned = json.loads(body)
            self.assertEqual(cleaned["deleted_count"], 1)
            self.assertFalse(tw2.exists())
            self.assertTrue(tw1.is_file())
            self.assertTrue(bs1.is_file())

            # Last-copy safety guard: trying to delete the sole remaining twitter copy must skip
            st, body = await _asgi_request(app, "POST", "/api/dedup/clean", body={"file_paths": [str(tw1)]})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["deleted_count"], 0)
            self.assertTrue(tw1.is_file())

            # Toggle payload_dedup_enabled setting via /api/config/settings
            st, _ = await _asgi_request(app, "PUT", "/api/config/settings", body={"payload_dedup_enabled": False})
            self.assertEqual(st, 200)
            self.assertFalse(get_app_settings(self.db)["payload_dedup_enabled"])
            st, _ = await _asgi_request(app, "PUT", "/api/config/settings", body={"payload_dedup_enabled": "true"})
            self.assertEqual(st, 200)
            self.assertTrue(get_app_settings(self.db)["payload_dedup_enabled"])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
