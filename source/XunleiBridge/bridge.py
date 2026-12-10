"""AVdb-compatible Windows Xunlei lab bridge. Python 3.12 standard library."""

import argparse
import ctypes
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from torrent_metadata import MAX_METADATA, Pieces, cache_metadata, checked_info, resolve, safe_component

PREFIX = "/webman/3rdparty/pan-xunlei-com/index.cgi/"
DEVICE = "avbd-windows-xunlei"
FOLDER = "avbd-lab-incomplete"
WORKER_PORT = 18762
ADAPTER_PORT = 18763
LIVE_SECONDS = 12
SUBMIT_SECONDS = 14
MAX_BODY = 2 * 1024 * 1024
XL_STATUS = {
    "ready": "ACCEPTED", "wait": "ACCEPTED", "running": "DOWNLOADING",
    "pause": "PAUSED", "done": "ACCEPTED", "error": "FAILED",
}
ACTIVE = ("QUEUED", "SUBMITTING", "ACCEPTED", "DOWNLOADING", "PAUSED", "UNKNOWN")


class Rejected(Exception):
    def __init__(self, status, reason):
        self.status, self.reason = status, reason


def need(ok, status, reason):
    if not ok:
        raise Rejected(status, reason)


def magnet_hash(value):
    need(isinstance(value, str) and len(value) <= 4096, 422, "invalid magnet")
    uri = urlsplit(value)
    hashes = [item.lower() for item in parse_qs(uri.query).get("xt", [])]
    need(uri.scheme == "magnet" and not uri.netloc and not uri.path
         and len(hashes) == 1 and re.fullmatch(r"urn:btih:[0-9a-f]{40}", hashes[0]),
         422, "one hexadecimal BT infohash is required")
    return hashes[0][9:]


def clean_path(path):
    info = path.stat(follow_symlinks=False)
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise OSError("junction or reparse point")
    return info


@contextmanager
def read_without_writer(file):
    if os.name != "nt":
        with file.open("rb") as stream:
            yield stream
        return
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    handle = create(str(file), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as stream:
        yield stream



NTFS_IDENTITY_SCHEMA = "ntfs-file-id-128-v1"
PROOF_SCHEMA_VERSION = 2


def stream_identity(stream, path):
    """Read the AVBD NTFS FileObject identity from the open byte stream."""
    if os.name != "nt":
        raise OSError("NTFS file identity unavailable")
    import msvcrt
    from ctypes import wintypes

    class FileIdInfo(ctypes.Structure):
        _fields_ = [("volume", ctypes.c_ulonglong), ("file_id", ctypes.c_ubyte * 16)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = msvcrt.get_osfhandle(stream.fileno())
    get_info = kernel.GetFileInformationByHandleEx
    get_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    get_info.restype = wintypes.BOOL
    get_volume = kernel.GetVolumeInformationByHandleW
    get_volume.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.LPVOID, wintypes.LPVOID, wintypes.LPWSTR, wintypes.DWORD)
    get_volume.restype = wintypes.BOOL
    final_name = kernel.GetFinalPathNameByHandleW
    final_name.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    final_name.restype = wintypes.DWORD

    filesystem = ctypes.create_unicode_buffer(32)
    if not get_volume(handle, None, 0, None, None, None, filesystem, len(filesystem)):
        raise ctypes.WinError(ctypes.get_last_error())
    if filesystem.value.upper() != "NTFS":
        raise OSError("verification requires NTFS")

    name = ctypes.create_unicode_buffer(32768)
    length = final_name(handle, name, len(name), 0)
    if not 0 < length < len(name) or Path(name.value.removeprefix(chr(92)*2+"?"+chr(92))) != path:
        raise OSError("opened file path changed during verification")

    file_id = FileIdInfo()
    if not get_info(handle, 18, ctypes.byref(file_id), ctypes.sizeof(file_id)):
        raise ctypes.WinError(ctypes.get_last_error())
    return {"schema": NTFS_IDENTITY_SCHEMA, "volume_serial_hex": f"{file_id.volume:x}",
            "file_id_128_hex": bytes(file_id.file_id).hex()}


class VerificationPaused(Exception):
    """The committed task can be verified again when the bridge restarts."""


class Queue:
    def __init__(self, root, keys, fixtures, wait=SUBMIT_SECONDS):
        self.root, self.keys, self.fixtures, self.wait = root, keys, fixtures, wait
        self.condition = threading.Condition()
        self.resolver = threading.Lock()
        self.verifier = threading.Lock()
        self.device_key = keys.get("device") or hmac.new(keys["worker"].encode(), b"miniapp-device-v1", hashlib.sha256).hexdigest()
        self.heartbeat = float("-inf")
        self.removal = None
        self.removal_result = None
        self.watch_order = {}
        self.worker_build = "legacy"
        self.db = sqlite3.connect(root / "Data" / "tasks.sqlite", check_same_thread=False,
                                  isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, infohash TEXT NOT NULL UNIQUE, folder TEXT NOT NULL,
            created REAL NOT NULL, state TEXT NOT NULL, worker_id TEXT UNIQUE,
            observed REAL, host_status TEXT, progress INTEGER DEFAULT 0, speed INTEGER DEFAULT 0,
            confirmed INTEGER DEFAULT 0, diagnostic TEXT, verified TEXT
          );
          CREATE TABLE IF NOT EXISTS pairing (slot INTEGER PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS resolved (hash TEXT PRIMARY KEY, spec TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS completion_times (
            job TEXT PRIMARY KEY REFERENCES jobs(id), first_done REAL NOT NULL
          );
          CREATE TABLE IF NOT EXISTS avdb_links (
            bridge_id TEXT NOT NULL REFERENCES jobs(id), log_id INTEGER NOT NULL,
            PRIMARY KEY(bridge_id,log_id)
          );
          UPDATE jobs SET state='UNKNOWN', diagnostic='bridge restarted after dispatch'
            WHERE state='SUBMITTING';
          CREATE TABLE IF NOT EXISTS submission_events (
            job TEXT NOT NULL, stage TEXT NOT NULL, at REAL NOT NULL, value TEXT,
            PRIMARY KEY(job,stage,at)
          );
          UPDATE jobs SET state='NOT_SENT', diagnostic='bridge restarted before dispatch'
            WHERE state='QUEUED';
        """)
        for digest, spec in self.db.execute("SELECT hash,spec FROM resolved"):
            self.fixtures.setdefault(digest, json.loads(spec))
        self.last_reject = 0
        self.invitation = None
        self.finished = threading.Event()

    def issue_code(self):
        with self.condition:
            code = secrets.token_hex(6)
            self.invitation = (hashlib.sha256(code.encode()).digest(), time.monotonic() + 300)
            return {"code": code}

    def resource(self, magnet):
        digest = magnet_hash(magnet)
        if digest in self.fixtures:
            return self.fixtures[digest]
        need(self.resolver.acquire(timeout=2), 503, "another metadata lookup is in progress")
        try:
            if digest not in self.fixtures:
                try:
                    spec = resolve(self.root / "Data" / "metadata", digest, magnet)
                except (OSError, RuntimeError, ValueError, ImportError) as exc:
                    raise Rejected(422 if isinstance(exc, ValueError) else 503,
                                   "torrent metadata invalid or unavailable") from exc
                with self.condition:
                    self.db.execute("INSERT OR IGNORE INTO resolved VALUES (?,?)", (digest, json.dumps(spec)))
                    self.fixtures[digest] = spec
            return self.fixtures[digest]
        finally:
            self.resolver.release()

    def live(self):
        return time.monotonic() - self.heartbeat < LIVE_SECONDS

    def pair(self, code):
        with self.condition:
            now = time.monotonic()
            need(now - self.last_reject >= 1, 429, "retry pairing in one second")
            self.last_reject = now
            if self.invitation:
                expected, expiry = self.invitation
                if now < expiry and isinstance(code,str) and hmac.compare_digest(
                        hashlib.sha256(code.lower().encode()).digest(), expected):
                    self.invitation = None
                    return {"token": self.device_key}
            slot = int(time.time() // 120)
            need(isinstance(code, str) and hmac.compare_digest(code.lower(), pairing(self.keys, slot)),
                 401, "expired or incorrect pairing code")
            need(not self.db.execute("SELECT 1 FROM pairing WHERE slot=?", (slot,)).fetchone(),
                 409, "pairing code already used")
            self.db.execute("INSERT INTO pairing VALUES (?)", (slot,))
            self.db.execute("DELETE FROM pairing WHERE slot<?", (slot - 1,))
            return {"token": self.device_key}

    def by_id(self, job_id):
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def event(self, job, stage, value=None):
        self.db.execute("INSERT INTO submission_events VALUES (?,?,?,?)",
                        (job, stage, time.time(), value))

    @staticmethod
    def never_sent(job):
        return not job["confirmed"] and not job["worker_id"] and (
            job["state"] == "NOT_SENT" or (job["state"] == "FAILED" and job["diagnostic"] in
            ("no confirmed host task before deadline", "bridge restarted before dispatch")))

    def requeue(self, job):
        need(self.live(), 503, "迅雷微应用尚未连接")
        self.event(job["id"], "explicit_retry", job["diagnostic"])
        self.db.execute("UPDATE jobs SET state='QUEUED',diagnostic=NULL WHERE id=?", (job["id"],))
        self.condition.notify_all()

    def retry(self, digest):
        with self.condition:
            job = self.db.execute("SELECT * FROM jobs WHERE infohash=?", (digest,)).fetchone()
            need(job is not None, 404, "找不到桥接记录")
            if self.never_sent(job):
                self.requeue(job)
                return self.wait_for_host(job["id"])
            need(job["state"] == "UNKNOWN", 409, "该任务状态已改变，请刷新")
            need(self.live(), 503, "迅雷微应用尚未连接")
            self.watch_order.pop(job["id"], None)
            self.event(job["id"], "reconcile_requested")
            return self.view(job)

    def submit(self, payload):
        params = payload.get("params")
        need(isinstance(params, dict) and payload.get("type") == "user#download-url"
             and payload.get("space") == DEVICE and params.get("target") == DEVICE
             and params.get("parent_folder_id") == FOLDER, 422, "invalid task or folder")
        digest = magnet_hash(params.get("url"))
        spec = self.fixtures.get(digest)
        need(spec and payload.get("file_name") == spec["name"] and payload.get("name") == spec["name"]
             and str(payload.get("file_size")) == str(spec["size"])
             and str(params.get("sub_file_index")) == "0"
             and str(params.get("total_file_count")) == "1", 422, "unknown resource or selection")
        with self.condition:
            job = self.db.execute("SELECT * FROM jobs WHERE infohash=?", (digest,)).fetchone()
            if job is None:
                need(self.live(), 503, "Xunlei miniapp heartbeat unavailable")
                job_id = uuid.uuid4().hex
                parent = self.root / "Incomplete"
                clean_path(parent)
                folder = parent / job_id
                folder.mkdir()
                self.db.execute("INSERT INTO jobs (id, infohash, folder, created, state) VALUES (?,?,?,?,?)",
                                (job_id, digest, str(folder), time.time(), "QUEUED"))
                self.event(job_id, "queued")
            else:
                job_id = job["id"]
                if self.never_sent(job):
                    self.requeue(job)
            return self.wait_for_host(job_id)

    def wait_for_host(self, job_id):
        with self.condition:
            deadline = time.monotonic() + self.wait
            while True:
                need(not self.finished.is_set(), 503, "bridge stopping; submission record retained")
                job = self.by_id(job_id)
                if job["state"] == "COMPLETED" or (
                    job["confirmed"] and job["state"] in ("ACCEPTED", "DOWNLOADING", "PAUSED")
                    and self.live() and time.time() - (job["observed"] or 0) < LIVE_SECONDS
                ):
                    return self.view(job)
                need(job["state"] not in ("FAILED", "CANCELLED", "NOT_SENT"), 409, job["diagnostic"] or "task unavailable")
                need(job["state"] != "UNKNOWN", 409, "submission uncertain; inspect existing task")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if job["state"] in ("QUEUED", "SUBMITTING"):
                        state = "NOT_SENT" if job["state"] == "QUEUED" else "UNKNOWN"
                        reason = "本次请求尚未派发，可安全重试" if state == "NOT_SENT" else "已派发，等待迅雷原生任务确认"
                        self.db.execute("UPDATE jobs SET state=?, diagnostic=? WHERE id=?",
                                        (state, reason, job_id))
                        self.event(job_id, "response_timeout", state)
                        self.condition.notify_all()
                    raise Rejected(503, "no confirmed host task before deadline")
                self.condition.wait(min(remaining, 1))

    def completed_host_manifest(self, job, spec, item):
        """Bind a complete official task listing to actual files in its unique download folder."""
        files = item.get("files")
        if not isinstance(files, list) or not 0 < len(files) <= 512:
            return
        entries, seen = [], set()
        for f in files:
            if (not isinstance(f, dict) or f.get("download") is not True or f.get("status") != "done"
                    or type(f.get("size")) is not int or f["size"] < 0):
                return
            parent = f.get("path") or ""
            if not isinstance(parent, str):
                return
            parts = (parent.replace("\\", "/").split("/") if parent else []) + [f.get("name")]
            if not all(map(safe_component, parts)):
                return
            rel = "/".join(parts)
            if rel.casefold() in seen:
                return
            seen.add(rel.casefold())
            entries.append({"path": rel, "size": f["size"]})
        size = sum(f["size"] for f in entries)
        if size <= 0 or item.get("downloaded") != size:
            return
        folder = self.root / "Incomplete" / job["id"]
        clean_path(folder)
        subdirs = [p for p in folder.iterdir() if stat.S_ISDIR(clean_path(p).st_mode)]
        for base in [folder] + (subdirs if len(subdirs) == 1 else []):
            for f in entries:
                target = base
                for part in f["path"].split("/"):
                    target = target / part
                    if not target.exists():
                        break
                    clean_path(target)
                else:
                    st = clean_path(target)
                    if stat.S_ISREG(st.st_mode) and st.st_size == f["size"]:
                        continue
                break
            else:
                return dict(name=spec["name"], size=size, files=entries, generic=True,
                            magnet=spec["magnet"], host_root="" if base == folder else base.name)

    def observe(self, item):
        need(isinstance(item, dict), 422, "invalid observation")
        job = self.by_id(item.get("id"))
        if job is None or job["state"] in ("QUEUED", "NOT_SENT", "FAILED", "CANCELLED"):
            return
        host_id, status = item.get("hostId"), item.get("status")
        if item.get("uncertain") or item.get("missing"):
            if job["state"] == "COMPLETED" or (item.get("uncertain") and job["confirmed"]):
                return
            self.db.execute("UPDATE jobs SET state='UNKNOWN', diagnostic=? WHERE id=?",
                            ("host task not confirmed; will reconcile without creating", job["id"]))
            return
        if not (isinstance(host_id, str) and re.fullmatch(r"[0-9A-Za-z_-]{1,100}", host_id)
                and status in XL_STATUS and item.get("identity") is True
                and (job["worker_id"] == host_id or (not job["worker_id"] and item.get("listed") is True))):
            return
        spec = self.fixtures[job["infohash"]]
        if spec.get("pending_metadata"):
            # A real host task can be accepted before it has exchanged BT metadata.
            # Never use host-reported filenames as filesystem paths.
            folder = self.root / "Incomplete" / job["id"]
            try:
                clean_path(folder)
                roots = [folder]
                for entry in folder.iterdir():
                    if stat.S_ISDIR(clean_path(entry).st_mode):
                        roots.append(entry)
                for parent in roots:
                    sidecar = parent / (job["infohash"] + ".torrent")
                    if not sidecar.is_file() or not 0 < clean_path(sidecar).st_size <= MAX_METADATA:
                        continue
                    with read_without_writer(sidecar) as handle:
                        raw = handle.read(MAX_METADATA + 1)
                    spec = cache_metadata(self.root / "Data" / "metadata", raw, job["infohash"], spec["magnet"])
                    self.db.execute("UPDATE resolved SET spec=? WHERE hash=?", (json.dumps(spec),job["infohash"]))
                    self.fixtures[job["infohash"]] = spec
                    break
            except (OSError, ValueError, RuntimeError):
                pass
            if spec.get("pending_metadata") and status == "done":
                try:
                    host_spec = self.completed_host_manifest(job, spec, item)
                except OSError:
                    host_spec = None
                if host_spec:
                    spec = host_spec
                    self.db.execute("UPDATE resolved SET spec=? WHERE hash=?", (json.dumps(spec),job["infohash"]))
                    self.fixtures[job["infohash"]] = spec
        files = item.get("files")
        selected = [file for file in files if isinstance(file, dict) and file.get("download") is True
                    ] if isinstance(files, list) else []
        file_ok = len(selected) == 1 and (
            selected[0].get("name") == spec["name"] and selected[0].get("status") == "done"
            and selected[0].get("size") == spec["size"] and not selected[0].get("path")
        )
        if spec.get("files"):
            expected = {(f["path"], f["size"]) for f in spec["files"]}
            received = set()
            for file in selected:
                directory = str(file.get("path") or "").replace("\\", "/").strip("/")
                relative = directory + "/" + str(file.get("name")) if directory else str(file.get("name"))
                if "host_root" not in spec and relative.startswith(spec["name"] + "/"):
                    relative = relative[len(spec["name"]) + 1:]
                if file.get("status") == "done":
                    received.add((relative, file.get("size")))
            file_ok = len(selected) == len(expected) and received == expected
        done = not spec.get("pending_metadata") and status == "done" and file_ok and item.get("downloaded") == spec["size"]
        if job["state"] == "COMPLETED":
            if done:
                self.db.execute("UPDATE jobs SET observed=? WHERE id=?", (time.time(), job["id"]))
            return
        diagnostic = None
        if status == "done" and not done:
            diagnostic = "host finished but selected file metadata does not match"
        if status == "error":
            diagnostic = "Xunlei reported download error"
        if spec.get("pending_metadata") and status != "error":
            diagnostic = "等待迅雷取得与磁力哈希一致的种子元数据"
        progress = item.get("downloaded")
        speed = item.get("speed")
        try:
            self.db.execute("""UPDATE jobs SET worker_id=?, state=?, observed=?, host_status=?,
                progress=?, speed=?, confirmed=1, diagnostic=? WHERE id=?""",
                (host_id, XL_STATUS[status], time.time(), "done" if done else ("unverified" if status == "done" else status),
                 progress if type(progress) is int and 0 <= progress < 2**63 else 0,
                 speed if type(speed) is int and 0 <= speed < 2**63 else 0, diagnostic, job["id"]))
            if not job["confirmed"]:
                self.event(job["id"], "host_confirmed", host_id)
            if done:
                self.db.execute("INSERT OR IGNORE INTO completion_times(job,first_done) VALUES(?,?)",
                                (job["id"], time.time()))
        except sqlite3.IntegrityError:
            self.db.execute("UPDATE jobs SET state='UNKNOWN', diagnostic=? WHERE id=?",
                            ("host id already belongs to another job", job["id"]))

    def remove_film_task(self, request):
        ident, nonce = request.get("id", ""), request.get("nonce", "")
        need(isinstance(ident,str) and ident.isdecimal() and re.fullmatch("[a-f0-9]{32}",nonce),422,"invalid task identity")
        with self.condition:
            need(self.live() and self.worker_build in ("film-removal-1","film-removal-2"),503,"迅雷微应用未连接或尚未加载删除权限")
            need(self.removal is None,409,"另一项迅雷移除尚未结束")
            self.removal, self.removal_result = request, None
            try:
                self.condition.wait_for(lambda: self.removal_result is not None, timeout=20)
                return {"outcome":self.removal_result or "等待迅雷确认"}
            finally:
                self.removal = None
                self.removal_result = None

    def cycle(self, report):
        items = report.get("observations", [])
        need(isinstance(items, list) and len(items) <= 100, 422, "invalid observations")
        with self.condition:
            ack = report.get("removalAck") or {}
            if self.removal and ack.get("nonce")==self.removal["nonce"]:
                self.removal_result=str(ack.get("outcome",""))[:120]
                self.condition.notify_all()
            self.heartbeat = time.monotonic()
            self.worker_build = report.get("build", "legacy")
            stages = report.get("stages", [])
            need(isinstance(stages,list) and len(stages)<=50, 422, "invalid create events")
            for stage in stages:
                if not isinstance(stage, dict) or stage.get("stage") not in (
                        "create_called", "create_returned", "create_error", "create_no_id"):
                    continue
                job = self.by_id(stage.get("id"))
                if job and job["state"] not in ("QUEUED","NOT_SENT") and not self.db.execute(
                        "SELECT 1 FROM submission_events WHERE job=? AND stage=?",
                        (job["id"],stage["stage"])).fetchone():
                    value = str(stage.get("value",""))
                    self.event(job["id"],stage["stage"],value if re.fullmatch(r"[\w.-]{1,100}",value) else None)
                    if (stage["stage"]=="create_error" and value in ("PERMISSION_DENIED","PLATFORM_API_INVALID_INPUT")
                            and not job["confirmed"] and job["state"] in ("SUBMITTING","UNKNOWN")):
                        self.db.execute("UPDATE jobs SET state='FAILED',diagnostic=? WHERE id=?",
                                        ("迅雷拒绝创建："+value,job["id"]))
            for item in items:
                self.observe(item)
            active = self.db.execute("""SELECT * FROM jobs
                WHERE state IN ('SUBMITTING','ACCEPTED','DOWNLOADING','PAUSED','UNKNOWN')
                  OR (state='COMPLETED' AND COALESCE(observed,0)<?)
                ORDER BY created""",(time.time()-300,)).fetchall()
            active = sorted(active, key=lambda row: self.watch_order.get(row["id"], 0))[:30]
            for row in active:
                self.watch_order[row["id"]] = time.monotonic()
            use = None
            if not report.get("busy") and not self.db.execute(
                    "SELECT 1 FROM jobs WHERE state='SUBMITTING' LIMIT 1").fetchone():
                queued = self.db.execute("SELECT * FROM jobs WHERE state='QUEUED' ORDER BY created LIMIT 1").fetchone()
                if queued is not None:
                    self.db.execute("UPDATE jobs SET state='SUBMITTING' WHERE id=?", (queued["id"],))
                    self.event(queued["id"], "dispatched")
                    use = self.worker_job(queued)
            self.condition.notify_all()
            return {"removal":self.removal if not self.removal_result else None,"dispatch": use, "watch": [self.worker_job(row) for row in active], "tasks": self.list_jobs()}

    def worker_job(self, row):
        candidate = None
        if not row["worker_id"]:
            candidate = self.db.execute("SELECT value FROM submission_events WHERE job=? AND stage='create_returned' ORDER BY at DESC LIMIT 1",(row["id"],)).fetchone()
        return {"id": row["id"], "hostId": row["worker_id"], "candidate": candidate[0] if candidate else None, "folder": row["folder"],
                "infohash": row["infohash"], "magnet": self.fixtures[row["infohash"]]["magnet"]}

    def view(self, row):
        status = "NOT_SENT" if self.never_sent(row) else row["state"]
        if status in ("ACCEPTED", "DOWNLOADING", "PAUSED") and (
            not self.live() or time.time() - (row["observed"] or 0) >= LIVE_SECONDS
        ):
            status = "UNKNOWN"
        return {"id": row["id"], "bridge_id": row["id"], "xunlei_id": row["worker_id"],
                "avdb_task_ids": [link[0] for link in self.db.execute(
                    "SELECT log_id FROM avdb_links WHERE bridge_id=? ORDER BY log_id", (row["id"],))],
                "infohash": row["infohash"], "total": self.fixtures[row["infohash"]]["size"],
                "save_path": row["folder"], "updated": row["observed"],
                "name": self.fixtures[row["infohash"]]["name"], "state": status,
                "downloaded": row["progress"], "speed": row["speed"] if status == "DOWNLOADING" else 0,
                "created": row["created"], "diagnostic": "桥接已接收，尚未派发，可安全重试" if status=="NOT_SENT" else row["diagnostic"],
                "completion": json.loads(row["verified"]) if row["verified"] else None}

    def list_jobs(self):
        with self.condition:
            return [self.view(row) for row in self.db.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 100")]

    def verify(self):
        while not self.finished.wait(2):
            with self.condition:
                rows = self.db.execute("""SELECT * FROM jobs WHERE host_status='done'
                  AND state='ACCEPTED' AND confirmed=1""").fetchall()
            for row in rows:
                try:
                    with self.verifier:
                        if self.finished.is_set():
                            return
                        result = self.verify_file(row)
                except VerificationPaused:
                    return
                except ValueError as error:
                    with self.condition:
                        self.db.execute("UPDATE jobs SET state='FAILED', diagnostic=? WHERE id=? AND state='ACCEPTED'",
                                        (str(error)[:160], row["id"]))
                    continue
                except OSError as error:
                    with self.condition:
                        self.db.execute("UPDATE jobs SET diagnostic=? WHERE id=? AND state='ACCEPTED'",
                                        ("verification pending: " + str(error)[:200], row["id"]))
                    continue
                with self.condition:
                    now = self.by_id(row["id"])
                    if now["host_status"] != "done" or now["state"] != "ACCEPTED":
                        continue
                    spec = self.fixtures[row["infohash"]]
                    if (spec.get("generic") and (result.get("torrent_pieces_verified") or
                            result.get("method") == "host-file-list+local-sha512")) or (
                            not spec.get("generic") and result["sha512"] == spec["sha512"]):
                        self.db.execute("UPDATE jobs SET state='COMPLETED', verified=?, diagnostic=NULL WHERE id=?",
                                        (json.dumps(result), row["id"]))
                        # SQLite is in autocommit. The wake-up only follows the durable proof.
                        try:
                            (self.root / "Data" / "intake-completion.wake").touch()
                        except OSError:
                            pass  # A missed notification is recovered from the proof table.
                    else:
                        self.db.execute("UPDATE jobs SET state='FAILED', diagnostic=? WHERE id=?",
                                        ("SHA-512 mismatch", row["id"]))
                    self.condition.notify_all()

    def verify_file(self, row):
        spec = self.fixtures[row["infohash"]]
        if spec.get("files"):
            return self.verify_collection(row, spec)
        folder = self.root / "Incomplete" / row["id"]
        file = folder / spec["name"]
        for component in (self.root, folder.parent, folder):
            clean_path(component)
        sidecar = None
        for entry in folder.iterdir():
            if entry.name == spec["name"]:
                continue
            if entry.name.casefold() != row["infohash"] + ".torrent":
                raise OSError("unexpected file or unfinished download")
            info = clean_path(entry)
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_METADATA or time.time() - info.st_mtime < 2:
                raise OSError("torrent metadata file is not stable")
            sidecar = entry
        before = clean_path(file)
        if not stat.S_ISREG(before.st_mode) or before.st_size != spec["size"] or time.time() - before.st_mtime < 2:
            raise OSError("size or stability check not satisfied")
        if sidecar:
            with read_without_writer(sidecar):
                pass
        with read_without_writer(file) as stream:
            sha = self.hash_stream(stream).hexdigest()
            after = clean_path(file)
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (
                after.st_size, after.st_mtime_ns, after.st_ino
            ):
                raise OSError("file changed during verification")
            return {"path": str(file), "bytes": after.st_size, "sha512": sha, "verified_at": time.time()}

    def hash_stream(self, stream, pieces=None):
        digest = hashlib.sha512()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            if self.finished.is_set():
                raise VerificationPaused()
            digest.update(block)
            if pieces:
                pieces.update(block)
        return digest

    def decode_video(self, command):
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            deadline = time.monotonic() + 14400
            while proc.poll() is None:
                if self.finished.wait(0.5):
                    # Ask only our decoder to quit. A partial pass never publishes a receipt.
                    try:
                        proc.stdin.write(b"q")
                        proc.stdin.flush()
                    except BrokenPipeError:
                        pass
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        # Windows builds may ignore stdin. This is our private read-only
                        # validation subprocess, never a download or playback process.
                        proc.terminate()
                    raise VerificationPaused()
                if time.monotonic() >= deadline:
                    proc.kill()
                    raise OSError("video decode timed out")
            if proc.returncode:
                raise ValueError("video decode failed")

    def verify_collection(self, row, spec):
        folder = self.root / "Incomplete" / row["id"]
        for part in (self.root, folder.parent, folder):
            clean_path(part)
        source_root = folder / spec["name"]
        # The host may save the root directory or put its files directly in opts.path.
        if spec.get("single") or not source_root.exists():
            source_root = folder
        if "host_root" in spec:
            source_root = folder / spec["host_root"]
        clean_path(source_root)
        expected = {f["path"] for f in spec["files"]}
        actual = set()
        for directory, dirs, files in os.walk(folder, followlinks=False):
            for name in dirs:
                clean_path(Path(directory) / name)
            for name in files:
                file = Path(directory) / name
                clean_path(file)
                if file.parent in (folder, source_root) and file.name.casefold() == row["infohash"] + ".torrent":
                    info = clean_path(file)
                    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_METADATA or time.time() - info.st_mtime < 2:
                        raise OSError("torrent metadata is still changing")
                    with read_without_writer(file):
                        pass
                    continue
                actual.add(file.relative_to(source_root).as_posix())
        if actual != expected:
            raise OSError("torrent file list is incomplete or has temporary files")
        with ExitStack() as locks:
            return self.verify_and_publish(row, spec, source_root, locks)

    def verify_and_publish(self, row, spec, source_root, locks):
        records, streams = [], []
        pieces = None
        if spec.get("generic") and "host_root" not in spec:
            metadata = self.root / "Data" / "metadata" / (row["infohash"] + ".torrent")
            clean_path(metadata)
            pieces = Pieces(checked_info(metadata.read_bytes(), row["infohash"]))
        for entry in spec["files"]:
            source = source_root.joinpath(*entry["path"].split("/"))
            before = clean_path(source)
            if not stat.S_ISREG(before.st_mode) or before.st_size != entry["size"] or time.time() - before.st_mtime < 2:
                raise OSError("file is still changing")
            stream = locks.enter_context(read_without_writer(source))
            file_identity = stream_identity(stream, source)
            handle_before = os.fstat(stream.fileno())
            digest = self.hash_stream(stream, pieces).hexdigest()
            handle_after = os.fstat(stream.fileno())
            after = clean_path(source)
            stamps = {(item.st_size, item.st_mtime_ns) for item in (before, handle_before, handle_after, after)}
            if len(stamps) != 1 or stream_identity(stream, source) != file_identity:
                raise OSError("file identity changed while hashing")
            if entry.get("sha512") and digest != entry["sha512"]:
                raise ValueError("torrent payload checksum mismatch")
            if (before.st_mtime_ns, before.st_size, before.st_ino) != (after.st_mtime_ns, after.st_size, after.st_ino):
                raise OSError("file changed while hashing")
            records.append({"relative": entry["path"], "path": str(source), "bytes": handle_after.st_size,
                            "sha512": digest, "file_id": handle_after.st_ino, "mtime_ns": handle_after.st_mtime_ns,
                            "ntfs_identity": file_identity})
            streams.append(stream)
        if pieces:
            pieces.finish()
        if spec.get("generic"):
            for record in records:
                if Path(record["relative"]).suffix.lower() not in (".mp4",".mkv",".webm",".avi",".mov",".m4v",".ts",".m2ts",".wmv"):
                    continue
                ffmpeg = self.decoder
                if not ffmpeg or not Path(ffmpeg).is_file():
                    raise OSError("video decoder unavailable")
                command = [ffmpeg, "-stdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                           "-i", record["path"], "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"]
                self.decode_video(command)
                record["video_decode"] = "passed"
        # Publish only verified bytes. All destinations are inside this lab and never replace files.
        verified_payload_at = time.time()
        dest = self.root / "Completed" / row["id"]
        clean_path(dest.parent)
        dest.mkdir(exist_ok=True)
        clean_path(dest)
        for record, stream in zip(records, streams, strict=True):
            source = Path(record["path"])
            if stream_identity(stream, source) != record["ntfs_identity"]:
                raise OSError("source identity changed before publication")
            target = dest.joinpath(*record["relative"].split("/"))
            for parent in reversed(target.parents):
                if parent == dest or dest in parent.parents:
                    parent.mkdir(exist_ok=True)
                    clean_path(parent)
            if not os.path.lexists(target):
                try:
                    os.link(source, target)
                except FileExistsError:
                    pass  # A concurrent publication must pass the same full identity check.
            clean_path(target)
            completed = locks.enter_context(read_without_writer(target))
            if (stream_identity(completed, target) != record["ntfs_identity"]
                    or os.fstat(completed.fileno()).st_size != record["bytes"]):
                raise OSError("completed destination conflict")
            record["completed_path"] = str(target)
        return {"proof_schema_version": PROOF_SCHEMA_VERSION, "path": str(dest),
                "files": records, "bytes": spec["size"],
                "sha512": spec.get("sha512"), "verified_at": time.time(), "payload_checked_at": verified_payload_at,
                "downloader_confirmed": True, "torrent_pieces_verified": bool(pieces),
                "publisher_checksum": None, "method": ("bt-v1-pieces+local-sha512" if pieces else
                    "host-file-list+local-sha512" if "host_root" in spec else "reference-sha512")}


def pairing(keys, slot):
    return hmac.new(keys["pair"].encode(), str(slot).encode(), "sha256").hexdigest()[:12]


class Server(ThreadingHTTPServer):
    daemon_threads = False  # server_close waits for requests that still own database work.

    def __init__(self, address, queue, mode, allowed):
        self.queue, self.mode, self.allowed = queue, mode, allowed
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_OPTIONS(self):
        self.route("OPTIONS")

    def json_body(self):
        need(self.headers.get_content_type() == "application/json", 415, "JSON required")
        length = int(self.headers.get("Content-Length", 0))
        need(0 < length <= MAX_BODY, 413, "invalid body length")
        body = json.loads(self.rfile.read(length))
        need(isinstance(body, dict), 422, "object required")
        return body

    def matches(self, header, value):
        supplied = self.headers.get(header, "")
        return hmac.compare_digest(supplied.encode(), value.encode())

    def route(self, method):
        self.cors = False
        queue = self.server.queue
        try:
            address, port = self.server.server_address
            need(self.client_address[0] in self.server.allowed and self.headers.get("Host") == f"{address}:{port}",
                 403, "network scope denied")
            target = urlsplit(self.path)
            need(not target.netloc and not target.scheme, 400, "invalid request target")
            path, query = target.path, parse_qs(target.query)
            if path not in ("/worker/stop", "/worker/status"):
                need(not queue.finished.is_set(), 503, "bridge stopping")
            if self.server.mode == "worker":
                need(path in ("/worker/pair", "/worker/cycle", "/worker/status", "/worker/stop", "/worker/invitation", "/worker/retry", "/worker/remove-film"), 404, "unknown endpoint")
                self.cors = True
                if method == "OPTIONS":
                    return self.send(204)
                if path == "/worker/pair" and method == "POST":
                    return self.send(200, queue.pair(self.json_body().get("code")))
                admin = self.matches("Authorization", "Bearer " + queue.keys["worker"])
                need(admin or self.matches("Authorization", "Bearer " + queue.device_key), 401, "worker authorization required")
                if path == "/worker/remove-film" and method == "POST":
                    need(admin,403,"management authorization required")
                    return self.send(200,queue.remove_film_task(self.json_body()))
                if path == "/worker/retry" and method == "POST":
                    need(admin, 403, "management authorization required")
                    return self.send(200, queue.retry(self.json_body().get("hash")))
                if path == "/worker/invitation" and method == "POST":
                    need(admin, 403, "management authorization required")
                    return self.send(200, queue.issue_code())
                if path == "/worker/stop" and method == "POST":
                    need(admin, 403, "management authorization required")
                    with queue.condition:
                        queue.finished.set()
                        queue.condition.notify_all()
                    return self.send(202, {"stopping": True})
                if path == "/worker/cycle" and method == "POST":
                    return self.send(200, queue.cycle(self.json_body()))
                if path == "/worker/status" and method == "GET":
                    return self.send(200, {"running": True, "online": queue.live(), "worker_build": queue.worker_build, "tasks": queue.list_jobs()})
                raise Rejected(405, "method not allowed")
            need(self.matches("Authorization", "Bearer " + queue.keys["avdb"]), 401, "adapter authorization required")
            if path == PREFIX and method == "GET":
                return self.send(200, 'function uiauth() { return "' + queue.keys["pan"] + '" }', html=True)
            need(path.startswith(PREFIX + "drive/v1/"), 404, "unknown endpoint")
            need(self.matches("pan-auth", queue.keys["pan"]), 401, "pan-auth required")
            route = path.removeprefix(PREFIX + "drive/v1/")
            if route == "tasks" and method == "GET":
                if query.get("type") == ["user#runner"]:
                    return self.send(200, {"tasks": [{"type": "user#runner", "params": {"target": DEVICE}}]})
                need(query.get("type") in (None, ["user#download-url"]), 422, "unknown task type")
                return self.send(200, {"tasks": queue.list_jobs(), "online": queue.live()})
            if route == "files" and method == "GET":
                parent = query.get("parent_id", [""])[0]
                need(parent in ("", FOLDER), 404, "unknown folder id")
                return self.send(200, {"files": [] if parent else [
                    {"id": FOLDER, "name": "Windows 迅雷本地下载", "kind": "drive#folder"}]})
            if route == "resource/list" and method == "POST":
                spec = queue.resource(self.json_body().get("urls"))
                return self.send(200, {"list": {"resources": [{"name": spec["name"], "file_size": spec["size"],
                                                               "size_known": not spec.get("pending_metadata",False)}]}})
            if route == "task" and method == "POST":
                return self.send(200, queue.submit(self.json_body()))
            raise Rejected(405, "endpoint or method not implemented")
        except Rejected as error:
            self.send(error.status, {"error": error.reason})
        except (ValueError, TypeError):
            self.send(400, {"error": "invalid request"})
        except (OSError, sqlite3.Error):
            self.send(503, {"error": "local bridge unavailable"})

    def send(self, code, body=None, html=False):
        encoded = b"" if body is None else (body if html else json.dumps(body, ensure_ascii=False)).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if self.cors:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.end_headers()
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass


def load_fixtures(path):
    fixtures = {}
    for row in json.loads(path.read_text(encoding="utf-8-sig")):
        digest = magnet_hash(row["magnet"])
        if not (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", row["name"])
                and not row["name"].endswith(".") and type(row["size"]) is int
                and 0 < row["size"] < 2**63 and re.fullmatch(r"[0-9a-f]{128}", row["sha512"])
                and digest not in fixtures):
            raise ValueError("invalid single-file fixture")
        paths = set()
        for file in row.get("files", []):
            parts = file["path"].split("/")
            if (any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", p) or p.endswith(".") for p in parts)
                    or file["path"] in paths or type(file["size"]) is not int or file["size"] < 0
                    or not re.fullmatch(r"[0-9a-f]{128}", file["sha512"])):
                raise ValueError("invalid fixture file")
            paths.add(file["path"])
        if row.get("files") and sum(f["size"] for f in row["files"]) != row["size"]:
            raise ValueError("fixture total size mismatch")
        fixtures[digest] = row
    return fixtures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--adapter-address", default="127.0.0.1")
    parser.add_argument("--adapter-peer", default="127.0.0.1")
    args = parser.parse_args()
    keys = {name: os.environ.pop("AVBD_XL_" + name.upper()) for name in ("avdb", "pan", "pair", "worker")}
    device_key = os.environ.pop("AVBD_XL_DEVICE", None)
    if device_key:
        keys["device"] = device_key
    if not all(re.fullmatch(r"[0-9a-f]{48,128}", key) for key in keys.values()):
        raise ValueError("invalid local keys")
    root = args.root.resolve(strict=True)
    sys.path.insert(0, str(root / "dependencies"))
    for directory in ("Data", "Incomplete", "Completed", "Logs"):
        clean_path(root / directory)
    addr, peer = map(ipaddress.IPv4Address, (args.adapter_address, args.adapter_peer))
    if any(not (ip.is_loopback or ip.is_private) or ip.is_unspecified for ip in (addr, peer)):
        raise ValueError("adapter requires explicit private address and peer")
    queue = Queue(root, keys, load_fixtures(root / "fixtures.json"))
    queue.decoder = os.environ.get("AVBD_VIDEO_DECODER", r"D:\Applications\Emby\system\ffmpeg.exe")
    worker = Server(("127.0.0.1", WORKER_PORT), queue, "worker", {"127.0.0.1"})
    adapter = Server((str(addr), ADAPTER_PORT), queue, "adapter", {str(peer)})
    verifier = threading.Thread(target=queue.verify)
    verifier.start()
    threading.Thread(target=worker.serve_forever, daemon=True).start()
    print("Bridge ready", flush=True)
    try:
        adapter.timeout = 0.5
        while not queue.finished.is_set():
            adapter.handle_request()
    finally:
        queue.finished.set()
        worker.shutdown()
        worker.server_close()
        adapter.server_close()
        verifier.join()
        queue.db.close()


if __name__ == "__main__":
    main()
