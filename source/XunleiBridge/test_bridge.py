"""Isolated regression tests. Real Xunlei and AVdb observations are logged separately."""
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from bridge import DEVICE, FOLDER, PREFIX, Queue, Rejected, Server, magnet_hash, pairing


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "Data").mkdir()
        (self.root / "Incomplete").mkdir()
        self.keys = {key: ("abcd" + key) * 10 for key in ("avdb", "pan", "worker", "pair")}
        self.payload_bytes = b"known payload"
        self.spec = {"name": "test.iso", "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
                     "size": len(self.payload_bytes), "sha512": hashlib.sha512(self.payload_bytes).hexdigest()}
        self.queue = self.make_queue()
        self.payload = {"type": "user#download-url", "space": DEVICE, "name": self.spec["name"],
                        "file_name": self.spec["name"], "file_size": str(self.spec["size"]),
                        "params": {"url": self.spec["magnet"], "target": DEVICE, "parent_folder_id": FOLDER,
                                   "sub_file_index": "0", "total_file_count": "1"}}

    def tearDown(self):
        self.queue.db.close()
        self.temp.cleanup()

    def make_queue(self):
        return Queue(self.root, self.keys, {magnet_hash(self.spec["magnet"]): self.spec}, wait=0.7)

    def submit_async(self):
        result = []

        def attempt():
            try:
                result.append(self.queue.submit(self.payload))
            except Rejected as error:
                result.append(error.status)

        thread = threading.Thread(target=attempt)
        thread.start()
        return thread, result

    def lease(self):
        for _ in range(35):
            work = self.queue.cycle({})["dispatch"]
            if work:
                return work
            time.sleep(0.01)
        self.fail("job did not become available")

    def observation(self, work, **fields):
        return {"id": work["id"], "identity": True, "listed": True,
                "hostId": "real-1", "status": "running", **fields}

    def test_offline_rejected_without_staging(self):
        with self.assertRaises(Rejected) as error:
            self.queue.submit(self.payload)
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(self.queue.list_jobs(), [])

    def test_invalid_and_unregistered_magnets(self):
        for link in ("magnet:?xt=urn:btih:invalid", "magnet:?xt=urn:btih:" + "b" * 40):
            self.payload["params"]["url"] = link
            with self.assertRaises(Rejected) as error:
                self.queue.submit(self.payload)
            self.assertEqual(error.exception.status, 422)

    def test_waits_for_list_confirmation_and_deduplicates(self):
        self.queue.cycle({})
        thread, reports = self.submit_async()
        work = self.lease()
        self.assertFalse(reports)
        self.queue.cycle({"observations": [self.observation(work, listed=False)]})
        self.assertFalse(reports)
        self.queue.cycle({"observations": [self.observation(work, downloaded=9, speed=3)]})
        thread.join(2)
        self.assertEqual(reports[0]["state"], "DOWNLOADING")
        self.assertEqual(reports[0]["downloaded"], 9)
        self.assertEqual(self.queue.submit(self.payload)["xunlei_id"], "real-1")
        self.assertIsNone(self.queue.cycle({})["dispatch"])
        self.queue.heartbeat -= 30
        self.assertEqual(self.queue.list_jobs()[0]["state"], "UNKNOWN")

    def test_uncertain_dispatch_recovers_without_retrying(self):
        self.queue.cycle({})
        thread, reports = self.submit_async()
        work = self.lease()
        thread.join(2)
        self.assertEqual(reports, [503])
        self.queue.db.close()
        self.queue = self.make_queue()
        self.assertEqual(self.queue.list_jobs()[0]["state"], "UNKNOWN")
        view = self.queue.cycle({})
        self.assertIsNone(view["dispatch"])
        self.assertEqual(view["watch"][0]["id"], work["id"])
        self.queue.cycle({"observations": [self.observation(work)]})
        self.assertEqual(self.queue.submit(self.payload)["xunlei_id"], "real-1")

    def test_host_error_and_unconfirmed_create(self):
        self.queue.cycle({})
        thread, reports = self.submit_async()
        work = self.lease()
        self.queue.cycle({"observations": [{"id": work["id"], "uncertain": True}]})
        thread.join(2)
        self.assertEqual(reports, [409])
        self.queue.cycle({"observations": [self.observation(work, status="error")]})
        self.assertEqual(self.queue.list_jobs()[0]["state"], "FAILED")
        self.assertIsNone(self.queue.cycle({})["dispatch"])

    def test_unknown_never_blocks_different_hash_and_never_recreates_itself(self):
        self.queue.cycle({})
        thread, _ = self.submit_async()
        first = self.lease()
        self.queue.cycle({"observations":[{"id":first["id"],"uncertain":True}]})
        thread.join(2)
        self.assertEqual(self.queue.retry(first["infohash"])["state"],"UNKNOWN")
        second_hash = "b"*40
        magnet = "magnet:?xt=urn:btih:"+second_hash
        self.queue.fixtures[second_hash] = dict(self.spec,magnet=magnet)
        self.payload["params"]["url"] = magnet
        thread, result = self.submit_async()
        self.assertIsNone(self.queue.cycle({"busy":True})["dispatch"])
        second = self.lease()
        self.assertEqual(second["infohash"],second_hash)
        self.queue.cycle({"observations":[self.observation(second)]})
        thread.join(2)
        self.assertEqual(result[0]["xunlei_id"],"real-1")
        self.assertIsNone(self.queue.cycle({})["dispatch"])

    def test_undispatched_timeout_requires_explicit_retry(self):
        self.queue.cycle({})
        thread, result = self.submit_async()
        thread.join(2)
        self.assertEqual(result,[503])
        original=self.queue.list_jobs()[0]
        self.assertEqual(original["state"],"NOT_SENT")
        self.assertIsNone(self.queue.cycle({})["dispatch"])
        thread,result=self.submit_async()
        job=self.lease()
        self.assertEqual(job["id"],original["id"])
        self.queue.cycle({"stages":[{"id":job["id"],"stage":"create_error","value":"PERMISSION_DENIED"}]})
        thread.join(2)
        self.assertEqual(result,[409])
        self.assertEqual(self.queue.by_id(job["id"])["state"],"FAILED")

    def test_finish_checks_paths_temp_files_and_actual_bytes(self):
        self.queue.cycle({})
        thread, _ = self.submit_async()
        work = self.lease()
        self.queue.cycle({"observations": [self.observation(
            work, status="done", downloaded=self.spec["size"], files=[
                {"name": self.spec["name"], "status": "done", "size": self.spec["size"], "download": True}
            ])]})
        thread.join(2)
        folder = Path(work["folder"])
        file = folder / self.spec["name"]
        file.write_bytes(self.payload_bytes)
        when = time.time() - 10
        os.utime(file, (when, when))
        partial = folder / "active.tmp"
        partial.touch()
        with self.assertRaises(OSError):
            self.queue.verify_file(self.queue.by_id(work["id"]))
        partial.unlink()
        sidecar = folder / (work["infohash"].upper() + ".torrent")
        sidecar.write_bytes(b"metadata")
        os.utime(sidecar, (when, when))
        record = self.queue.verify_file(self.queue.by_id(work["id"]))
        self.assertEqual(record["sha512"], self.spec["sha512"])

    def test_http_network_and_auth_scope(self):
        server = Server(("127.0.0.1", 0), self.queue, "adapter", {"127.0.0.1"})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = "http://127.0.0.1:" + str(server.server_port) + PREFIX
        try:
            with self.assertRaises(HTTPError) as error:
                urlopen(endpoint, timeout=2)
            self.assertEqual(error.exception.code, 401)
            headers = {"Authorization": "Bearer " + self.keys["avdb"], "pan-auth": self.keys["pan"]}
            with urlopen(Request(endpoint + "drive/v1/files", headers=headers), timeout=2) as response:
                self.assertEqual(json.load(response)["files"][0]["id"], FOLDER)
            headers["Host"] = "outside.invalid"
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(endpoint, headers=headers), timeout=2)
            self.assertEqual(error.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_pair_code_is_one_time(self):
        code = pairing(self.keys, int(time.time() // 120))
        token = self.queue.pair(code)["token"]
        self.assertEqual(token, self.queue.device_key)
        self.assertNotEqual(token, self.keys["worker"])
        self.queue.last_reject -= 2
        with self.assertRaises(Rejected) as error:
            self.queue.pair(code)
        self.assertEqual(error.exception.status, 409)


if __name__ == "__main__":
    unittest.main()
