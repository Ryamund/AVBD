"""Exercise installed Amane's Windows observer using only an isolated non-media link."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request


EXE = Path("D:/Applications/Amane/onedir/Amane.Server.exe")
META = EXE.parent / "_internal/amane-0.28.0.dist-info/METADATA"
SERVER_SHA256 = "f474859f3b149586e555c4cb5129a90abb8ad8222b8f942ae3aa1ef9469a7105"
EXTENSION = ".avbdwatch"
MARKER = b"AVBD 04C-1A isolation fixture, infrastructure only\n"


def verify_prerequisites():
    if sys.platform != "win32" or not EXE.is_file() or not META.is_file():
        raise OSError("BLOCKED: installed Amane 0.28.0 Windows watcher binary unavailable")
    if "Version: 0.28.0" not in META.read_text(encoding="utf-8").splitlines():
        raise OSError("BLOCKED: installed Amane metadata does not match the pinned version")
    with EXE.open("rb") as server:
        if hashlib.file_digest(server, "sha256").hexdigest() != SERVER_SHA256:
            raise OSError("BLOCKED: installed Amane Server binary differs from the reviewed build")
    with tempfile.TemporaryDirectory(prefix="avbd-04c1a-ntfs-preflight-") as directory:
        source = Path(directory) / ("source" + EXTENSION)
        link = source.with_stem("link")
        source.write_bytes(MARKER)
        try:
            os.link(source, link)
        except OSError as error:
            print(json.dumps({"case": "Windows link preflight", "result": "BLOCKED",
                              "winerror": error.winerror, "extension": EXTENSION,
                              "same_volume": True, "temporary": True}), flush=True)
            raise OSError(f"BLOCKED: isolated same-volume NTFS os.link: {error}") from error
        if not source.samefile(link) or source.stat().st_nlink != 2:
            raise AssertionError("hardlink did not preserve the source file identity")


verify_prerequisites()


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def environment(root, port):
    allowed = ("SystemRoot", "WINDIR")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(
        PATH=str(Path(env["SystemRoot"]) / "System32"), HOME=str(root), USERPROFILE=str(root),
        APPDATA=str(root), LOCALAPPDATA=str(root), TEMP=str(root), TMP=str(root),
        NO_PROXY="127.0.0.1", HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
        AMANE_HOST="127.0.0.1", AMANE_PORT=str(port), AMANE_DATA_DIR=str(root / "data"),
        AMANE_LOG_DIR=str(root / "logs"), AMANE_SAFE_DIRS=str(root / "watch"),
        AMANE_TOKEN="off", AMANE_IMAGE_TOKEN="off", AMANE_UPDATE_URL="http://127.0.0.1:1",
    )
    return env


class WindowsAmaneWatch(unittest.TestCase):
    def test_native_observer_discovers_one_hardlink(self):
        with tempfile.TemporaryDirectory(prefix="avbd-04c1a-ntfs-") as directory:
            root = Path(directory).resolve()
            data, watch, outside = (root / name for name in ("data", "watch", "outside"))
            for folder in (data, watch, outside):
                folder.mkdir()
            (data / "config.toml").write_text(
                '[watcher]\nuse_polling = false\nmedia_extensions = [".avbdwatch"]\n',
                encoding="utf-8")
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            self.assertNotEqual(port, 18000)
            opener = build_opener(ProxyHandler({}))

            def request(route, body=None):
                req = Request(f"http://127.0.0.1:{port}/api/{route}",
                              data=None if body is None else json.dumps(body).encode(),
                              headers={"Content-Type": "application/json"})
                with opener.open(req, timeout=1) as reply:
                    return json.load(reply)

            with (root / "amane.stdout").open("wb") as out, (root / "amane.stderr").open("wb") as err:
                with subprocess.Popen([str(EXE)], cwd=root, env=environment(root, port),
                                      stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                      creationflags=subprocess.CREATE_NO_WINDOW) as process:
                    try:
                        for _ in range(70):
                            self.assertIsNone(process.poll(), "isolated Amane exited before startup")
                            try:
                                desktop = request("system/desktop")
                            except HTTPError:
                                raise
                            except (URLError, TimeoutError):
                                time.sleep(0.2)
                            else:
                                self.assertEqual(Path(desktop["data_dir"]).resolve(), data.resolve())
                                break
                        else:
                            self.fail("isolated Amane did not open the reserved loopback port")
                        library = request("libraries", {"path": str(watch), "scan": False,
                                          "automation": "watch", "ingest": "native",
                                          "auto_organize": False, "move_mode": "hardlink"})
                        library_id = library["id"]
                        source = outside / ("avbd-infrastructure" + EXTENSION)
                        source.write_bytes(MARKER)
                        link = watch / source.name
                        before = utc_now()
                        os.link(source, link)
                        self.assertTrue(source.samefile(link))
                        self.assertEqual(source.stat().st_nlink, 2)
                        for _ in range(34):
                            entries = request(f"media?library_id={library_id}&limit=4")
                            if entries["total"]:
                                break
                            time.sleep(0.25)
                        self.assertEqual(entries["total"], 1)
                        media = entries["items"][0]
                        self.assertEqual(Path(media["path"]).resolve(), link.resolve())
                        self.assertEqual(link.stat().st_size, len(MARKER))
                        os.utime(link, None)
                        os.utime(link, None)
                        time.sleep(4.2)
                        repeated = request(f"media?library_id={library_id}&limit=4")
                        self.assertEqual([row["id"] for row in repeated["items"]], [media["id"]])
                        self.assertEqual(request("tasks?limit=4")["total"], 0)
                        stderr = (root / "amane.stderr").read_text(encoding="utf-8", errors="replace")
                        found = [row for row in stderr.splitlines()
                                 if "file discovered" in row and f"path={link}" in row]
                        self.assertEqual(len(found), 1, "expected one native file-discovery record")
                        print(json.dumps({"case": "native FileWatcher", "version": "0.28.0",
                                          "server_sha256": SERVER_SHA256,
                                          "link_created_utc": before, "native_discovered_utc": found[0].split()[0],
                                          "native_media_created_at": media.get("created_at"),
                                          "registered_size": media.get("size"), "link_size": link.stat().st_size,
                                          "link_count": 2, "same_file": True, "media_id": media["id"],
                                          "distinct_rows_after_repeat": repeated["total"], "task_count": 0}))
                    finally:
                        if process.poll() is None:
                            process.terminate()
                        process.wait(timeout=5)
                        out.flush()
                        err.flush()
                        sys.stdout.buffer.write((root / "amane.stdout").read_bytes())
                        sys.stderr.buffer.write((root / "amane.stderr").read_bytes())
                        sys.stdout.flush()
                        sys.stderr.flush()
