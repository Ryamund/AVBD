"""Amane 0.28.0 protocol and extension checks on isolated loopback and NTFS only."""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from test_amane_native_ntfs import EXE, SERVER_SHA256, environment


AVBD = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm", ".ts", ".m2ts", ".wmv"}
DEFAULT = {".mp4", ".mkv", ".avi", ".wmv", ".flv", ".mov", ".ts", ".iso", ".strm"}
CASES = AVBD | DEFAULT
FIXTURE_MARKER = hashlib.sha256(b"AVBD public non-secret isolation fixture marker").hexdigest()
CLIENT = Path(__file__).with_name("AmaneRevisionSocketFixture.ps1")
RUNTIME = CLIENT.parents[1] / "runtime"


class AmaneLab:
    def __init__(self, root, authenticated, extensions=None):
        self.root = root.resolve()
        self.authenticated = authenticated
        self.watch = self.root / "watch"
        for path in (self.watch, self.root / "data", self.root / "outside"):
            path.mkdir()
        config = self.root / "data" / "config.toml"
        if extensions is not None:
            config.write_text("[watcher]\nuse_polling = false\nmedia_extensions = "
                              + json.dumps(sorted(extensions)) + "\n", encoding="utf-8")
        if authenticated:
            (config.parent / "token").write_text(FIXTURE_MARKER, encoding="ascii")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        if self.port == 18000:
            raise RuntimeError("refusing to use the formal Amane port")
        self.opener = build_opener(ProxyHandler({}))
        self.output_index = 0

    def request(self, route, body=None, method=None):
        headers = {"Content-Type": "application/json"}
        if self.authenticated:
            headers["Authorization"] = "Bearer " + FIXTURE_MARKER
        req = Request(f"http://127.0.0.1:{self.port}/api/{route}",
                      data=None if body is None else json.dumps(body).encode(),
                      headers=headers, method=method)
        with self.opener.open(req, timeout=2) as reply:
            raw = reply.read()
            return json.loads(raw) if raw else None

    @contextmanager
    def server(self):
        self.output_index += 1
        prefix = self.root / f"isolated-{self.output_index}"
        env = environment(self.root, self.port)
        if self.authenticated:
            env["AMANE_TOKEN"] = FIXTURE_MARKER
        # No default production locations, ambient tokens, or media credentials.
        with prefix.with_suffix(".stdout").open("wb") as out, prefix.with_suffix(".stderr").open("wb") as err:
            with subprocess.Popen([str(EXE)], cwd=self.root, env=env, stdout=out, stderr=err,
                                  stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                try:
                    self.server_pid = proc.pid
                    for _ in range(70):
                        if proc.poll() is not None:
                            raise AssertionError(f"isolated Amane exited {proc.returncode}")
                        try:
                            desktop = self.request("system/desktop")
                        except HTTPError:
                            raise
                        except (URLError, TimeoutError):
                            time.sleep(.2)
                        else:
                            if Path(desktop["data_dir"]).resolve() != self.root / "data":
                                raise AssertionError("wrong instance on test port")
                            if desktop["version"] != "0.28.0":
                                raise AssertionError("unexpected version")
                            break
                    else:
                        raise AssertionError("isolated Amane startup timed out")
                    yield
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(timeout=5)
                    # Upstream logs the configured marker at startup. Remove it before retaining evidence.
                    marker = FIXTURE_MARKER.encode("ascii")
                    sys.stdout.buffer.write(prefix.with_suffix(".stdout").read_bytes().replace(marker, b"[fixture marker redacted]"))
                    sys.stderr.buffer.write(prefix.with_suffix(".stderr").read_bytes().replace(marker, b"[fixture marker redacted]"))
                    sys.stdout.flush()
                    sys.stderr.flush()

    def handshake(self, path, cookie):
        key = base64.b64encode(b"fixture-ws-nonce").decode()
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as conn:
            cookie_header = f"Cookie: amane_token={FIXTURE_MARKER}\r\n" if cookie else ""
            conn.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                          "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                          f"Sec-WebSocket-Key: {key}\r\n{cookie_header}\r\n").encode())
            with conn.makefile("rb") as reader:
                return reader.readline(512).decode("ascii").strip()

    def link(self, name):
        src = self.root / "outside" / name
        src.write_bytes(b"AVBD plain-text infrastructure marker, no video stream\n")
        dst = self.watch / name
        os.link(src, dst)
        if not src.samefile(dst):
            raise AssertionError("isolated file identity changed")
        return dst

    def records(self):
        path = self.root / "observed.jsonl"
        if not path.exists():
            return []
        content = path.read_text(encoding="utf-8")
        return [json.loads(row) for row in content.split("\n")[:-1] if row]


def until(predicate, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(.2)
    raise AssertionError("timed out waiting for isolated event or REST state")


class RealAmaneRevision(unittest.TestCase):
    def test_auth_paths_installed_binary(self):
        for enabled in (False, True):
            with self.subTest(auth=enabled), tempfile.TemporaryDirectory(prefix="avbd-ws-auth-") as temp:
                lab = AmaneLab(Path(temp), enabled)
                with lab.server():
                    wrong = lab.handshake("/ws", enabled)
                    accepted = lab.handshake("/api/ws", enabled)
                    anonymous = lab.handshake("/api/ws", False)
                    pwsh = shutil.which("pwsh")
                    self.assertIsNotNone(pwsh)
                    command = [pwsh, "-NoProfile", "-NonInteractive", "-File", str(CLIENT),
                               "-Lab", str(lab.root), "-Port", str(lab.port), "-Runtime", str(RUNTIME), "-ApiBase"]
                    probe_env = environment(lab.root, lab.port)
                    invalid = subprocess.run(command + ["-RejectHandshake"], cwd=lab.root, env=probe_env,
                                             input=b"", capture_output=True, timeout=12,
                                             creationflags=subprocess.CREATE_NO_WINDOW)
                    raw_error = invalid.stderr.decode("utf-8", errors="replace").replace(FIXTURE_MARKER, "[redacted]")
                    print(raw_error, file=sys.stderr, end="")
                    self.assertEqual(invalid.returncode, 0)
                    self.assertIn("HTTP 403 Forbidden", raw_error)
                    self.assertLessEqual(raw_error.count("HTTP 403 Forbidden"), 3)
                    self.assertFalse(lab.records())
                    with subprocess.Popen(command, cwd=lab.root, env=probe_env, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                          creationflags=subprocess.CREATE_NO_WINDOW) as client:
                        try:
                            until(lambda: any(e["type"] == "connection.ready" for e in lab.records()))
                        finally:
                            (lab.root / "stop.client").touch()
                            out, err = client.communicate(timeout=8)
                            print(out.decode("utf-8", errors="replace").replace(FIXTURE_MARKER, "[redacted]"), end="")
                            print(err.decode("utf-8", errors="replace").replace(FIXTURE_MARKER, "[redacted]"),
                                  file=sys.stderr, end="")
                        self.assertEqual(client.returncode, 0)
                self.assertEqual(accepted.split()[1], "101")
                self.assertNotEqual(wrong.split()[1], "101")
                self.assertEqual(anonymous.split()[1], "403" if enabled else "101")
                print(json.dumps({"test": "installed WS routing", "auth_on": enabled,
                                  "wrong": wrong, "correct": accepted, "no_cookie": anonymous,
                                  "candidate_connected": True, "wss_uri_mapped": True,
                                  "version": "0.28.0", "sha256": SERVER_SHA256}))

    def test_candidate_connects_reconnects_and_reconciles_real_service(self):
        with tempfile.TemporaryDirectory(prefix="avbd-ws-reconnect-") as temp:
            lab = AmaneLab(Path(temp), True, {".avbdwatch"})
            env = environment(lab.root, lab.port)
            pwsh = shutil.which("pwsh")
            self.assertIsNotNone(pwsh)
            client_out = lab.root / "client.stdout"
            client_err = lab.root / "client.stderr"
            with client_out.open("wb") as out, client_err.open("wb") as err:
                with subprocess.Popen([pwsh, "-NoProfile", "-NonInteractive", "-File", str(CLIENT),
                                       "-Lab", str(lab.root), "-Port", str(lab.port), "-Runtime", str(RUNTIME)],
                                      cwd=lab.root, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                      creationflags=subprocess.CREATE_NO_WINDOW) as client:
                    try:
                        with lab.server():
                            until(lambda: any(e["type"] == "connection.ready" for e in lab.records()))
                            lab.request("libraries", {"path": str(lab.watch), "automation": "watch", "scan": False})
                            link = lab.link("original.avbdwatch")
                            event = until(lambda: next((e for e in lab.records() if e["type"] == "file.discovered"), None))
                            self.assertEqual(Path(event["data"]["path"]).resolve(), link)
                            self.assertIsInstance(event["data"]["media_file_id"], int)
                            self.assertNotIn("task_id", event["data"])
                            self.assertIsInstance(event["timestamp"], str)
                        until(lambda: any(e["type"] == "connection.lost" for e in lab.records()))
                        with lab.server():
                            ready = until(lambda: [e for e in lab.records() if e["type"] == "connection.ready"][1:])
                            self.assertEqual(ready[-1]["mediaIds"], [event["data"]["media_file_id"]])
                            os.utime(link, None)
                            os.utime(link, None)
                            time.sleep(4.2)
                            self.assertEqual(lab.request("media?limit=10")["total"], 1)
                            self.assertEqual(lab.request("tasks?limit=10")["total"], 0)
                            link.unlink()
                            removed = until(lambda: next((e for e in lab.records() if e["type"] == "file.removed"), None))
                            self.assertEqual(removed["data"], event["data"])
                        print(json.dumps({"test": "candidate real restart", "events": lab.records()}, ensure_ascii=True))
                    finally:
                        (lab.root / "stop.client").touch()
                        try:
                            client.wait(timeout=7)
                        except subprocess.TimeoutExpired:
                            client.terminate()
                            client.wait(timeout=5)
                        print(client_out.read_text(encoding="utf-8", errors="replace"))
                        print(client_err.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
                    self.assertEqual(client.returncode, 0)

    def test_real_watcher_registration_and_scrape_eligibility(self):
        for configured in (None, CASES):
            with self.subTest(extended=configured is not None), tempfile.TemporaryDirectory(prefix="avbd-formats-") as temp:
                lab = AmaneLab(Path(temp), False, configured)
                with lab.server():
                    expected = configured or DEFAULT
                    watcher = lab.request("config")["watcher"]
                    self.assertEqual(set(watcher["media_extensions"]), expected)
                    self.assertFalse(watcher["use_polling"])
                    pwsh = shutil.which("pwsh")
                    self.assertIsNotNone(pwsh)
                    guard = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-File", str(CLIENT),
                                            "-Lab", str(lab.root), "-Port", str(lab.port), "-Runtime", str(RUNTIME),
                                            "-CheckFormats", "-ExpectedServerPid", str(lab.server_pid)], cwd=lab.root, env=environment(lab.root, lab.port),
                                           input=b"", capture_output=True, timeout=12,
                                           creationflags=subprocess.CREATE_NO_WINDOW)
                    guard_output = guard.stdout.decode("utf-8", errors="replace")
                    print(guard_output, end="")
                    print(guard.stderr.decode("utf-8", errors="replace"), file=sys.stderr, end="")
                    self.assertEqual(guard.returncode, 0 if configured else 7)
                    if configured is None:
                        for ext in sorted(AVBD - DEFAULT):
                            self.assertIn(ext, guard_output)
                    lab.request("tasks/worker/pause", method="POST")
                    library = lab.request("libraries", {"path": str(lab.watch), "scan": False,
                                          "automation": "scrape", "ingest": "native",
                                          "auto_organize": True, "move_mode": "hardlink"})
                    for index, ext in enumerate(sorted(CASES), start=200):
                        lab.link(f"ABP-{index}{ext}")
                    until(lambda: lab.request("media?limit=20")["total"] >= len(expected))
                    until(lambda: lab.request("tasks?type=scrape&limit=20")["total"] >= len(expected))
                    media = lab.request("media?limit=20")["items"]
                    tasks = lab.request("tasks?type=scrape&limit=20")["items"]
                    task_details = [lab.request(f"tasks/{task['id']}") for task in tasks]
                    self.assertEqual({Path(m["path"]).suffix for m in media}, expected)
                    self.assertTrue(all(m["library_id"] == library["id"] for m in media))
                    self.assertCountEqual([t["payload"]["media_file_id"] for t in task_details],
                                          [m["id"] for m in media])
                    self.assertTrue(all(t["status"] == "queued" for t in tasks), "task execution must stay paused")
                    rows = [{"ext": ext, "avbd": ext in AVBD, "watched": ext in expected,
                             "registered": ext in {Path(m["path"]).suffix for m in media},
                             "scrape_queued": ext in {Path(m["path"]).suffix for m in media}}
                            for ext in sorted(CASES)]
                    print(json.dumps({"test": "real format matrix", "extended": configured is not None,
                                      "fixture_type": "plain text, worker paused", "rows": rows}))
