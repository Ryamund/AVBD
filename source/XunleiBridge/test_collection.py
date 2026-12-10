"""Regressions for the newly added multi-file completion publisher."""
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bridge import Queue, VerificationPaused
from torrent_metadata import resolve


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ("Incomplete", "Completed", "Data"):
            (self.root / name).mkdir()
        self.hash = "b" * 40
        self.row = {"id": "c" * 32, "infohash": self.hash}
        self.folder = self.root / "Incomplete" / self.row["id"] / "Film"
        self.folder.mkdir(parents=True)
        self.entries = []
        for name, data in (("Film.mp4", b"video"), ("Film.en.srt", b"subtitle")):
            file = self.folder / name
            file.write_bytes(data)
            old = time.time() - 10
            os.utime(file, (old, old))
            self.entries.append({"path": name, "size": len(data), "sha512": hashlib.sha512(data).hexdigest()})
        self.spec = {"name": "Film", "files": self.entries, "size": 13,
                     "sha512": hashlib.sha512(json.dumps(self.entries).encode()).hexdigest()}
        self.queue = Queue.__new__(Queue)
        self.queue.root = self.root
        self.queue.finished = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def test_full_collection_publishes_idempotent_hardlinks(self):
        first = self.queue.verify_collection(self.row, self.spec)
        second = self.queue.verify_collection(self.row, self.spec)
        self.assertEqual(len(first["files"]), 2)
        for item in second["files"]:
            self.assertTrue(os.path.samefile(item["path"], item["completed_path"]))
            self.assertEqual(Path(item["path"]).stat().st_ino, Path(item["completed_path"]).stat().st_ino)

    def test_corrupt_payload_never_publishes(self):
        self.entries[0]["sha512"] = "0" * 128
        with self.assertRaises(ValueError):
            self.queue.verify_collection(self.row, self.spec)
        self.assertEqual(list((self.root / "Completed").iterdir()), [])

    def test_shutdown_keeps_partial_verification_unpublished(self):
        self.queue.finished.set()
        with self.assertRaises(VerificationPaused):
            self.queue.verify_collection(self.row, self.spec)
        self.assertEqual(list((self.root / "Completed").iterdir()), [])
        self.queue.finished.clear()
        self.assertEqual(self.queue.verify_collection(self.row, self.spec)["bytes"], 13)

    def test_unfinished_sidecar_blocks_publish(self):
        (self.folder / "download.tmp").write_bytes(b"pending")
        with self.assertRaises(OSError):
            self.queue.verify_collection(self.row, self.spec)
        self.assertEqual(list((self.root / "Completed").iterdir()), [])

    def test_bare_magnet_host_evidence_is_distinct_from_piece_verification(self):
        spec = resolve(self.root / "Data" / "metadata", self.hash, "magnet:?xt=urn:btih:" + self.hash)
        files = [{"name": f["path"], "size": f["size"], "status": "done", "download": True}
                 for f in self.entries]
        observation = {"downloaded": 13, "files": files}
        for invalid in ({"downloaded": 12}, {"files": [dict(files[0], path=".."), files[1]]},
                        {"files": [dict(files[0], download=False), files[1]]},
                        {"files": [dict(files[0], status="running"), files[1]]}):
            self.assertIsNone(self.queue.completed_host_manifest(self.row,spec,observation | invalid))
        self.folder.joinpath("Film.mp4").rename(self.folder / "Film.bin")
        files[0]["name"] = "Film.bin"
        host = self.queue.completed_host_manifest(self.row, spec, observation)
        proof = self.queue.verify_collection(self.row, host)
        self.assertEqual(proof["method"], "host-file-list+local-sha512")
        self.assertFalse(proof["torrent_pieces_verified"])
        self.assertIsNone(proof["publisher_checksum"])
        self.assertTrue(all(os.path.samefile(f["path"], f["completed_path"]) for f in proof["files"]))


if __name__ == "__main__":
    unittest.main()
