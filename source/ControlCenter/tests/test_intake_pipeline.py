"""Exercise intake with fixture text hardlinks, simulated native queues, and temporary SQLite."""
import hashlib
import json
import os
import base64
from datetime import datetime, timezone
import shutil
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
FIXTURE = Path(__file__).with_name("IntakePipelineFixture.ps1")
sys.path.insert(0, str(RUNTIME))
from intake_amane import receipt
from intake_link import safe_link
from reconcile_intake import event_plan
from verify_emby_library import verify


def fixture_env(root):
    allowed = ("PATH", "SystemRoot", "WINDIR")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(TMP=root, TEMP=root, TMPDIR=root, PYTHONDONTWRITEBYTECODE="1",
               CUDA_VISIBLE_DEVICES="", AVBD_QUALITY_GATE="safe")
    return env


class WebSocketFixture(socketserver.StreamRequestHandler):
    """Send v0.28 event envelopes on loopback only."""

    def handle(self):
        self.connection.settimeout(4)
        first = self.rfile.readline(4096)
        headers = {}
        while raw := self.rfile.readline(4096).strip():
            name, _, value = raw.partition(b":")
            headers[name.lower()] = value.strip()
        if first != b"GET /api/ws HTTP/1.1\r\n":
            self.server.rejected_paths += 1
            self.wfile.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            return
        if headers.get(b"cookie") != b"amane_token=fixture-value":
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        token = headers[b"sec-websocket-key"] + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept = base64.b64encode(hashlib.sha1(token).digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        self.server.connections += 1
        for name, data in (
            ("file.discovered", {"path": "fixture", "media_file_id": 2}),
            ("task.started", {"task_id": 3, "type": "scrape"}),
            ("task.progress", {"task_id": 3, "current": 1, "total": 2, "message": "fixture"}),
            ("task.completed", {"task_id": 3, "type": "scrape"}),
            ("task.failed", {"task_id": 4, "type": "organize", "error": "fixture"}),
            ("file.removed", {"path": "fixture", "media_file_id": 2}),
        ):
            raw = json.dumps({"type": name, "data": data, "timestamp": datetime.now(timezone.utc).isoformat()},
                             separators=(",", ":")).encode("utf8")
            length = bytes([len(raw)]) if len(raw) < 126 else b"\x7e" + len(raw).to_bytes(2, "big")
            self.wfile.write(b"\x81" + length + raw)
        self.wfile.write(b"\x88\x02\x03\xe8")


class IntakePipeline(unittest.TestCase):
    def run_pipeline(self, scenario):
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell 7.4+ is required")
        with tempfile.TemporaryDirectory(prefix="avbd-04c1-") as root:
            started = time.monotonic()
            resumed = {"restart": "restart-resume", "unicode": "unicode-resume", "retry-plan": "retry-plan-resume"}
            variants = (scenario, resumed[scenario]) if scenario in resumed else (scenario,)
            env = fixture_env(root)
            env["AVBD_FIXTURE_ENV_VISIBLE"] = "whitelist"
            for variant in variants:
                result = subprocess.run(
                    [pwsh, "-NoProfile", "-NonInteractive", "-File", str(FIXTURE),
                     "-Root", root, "-Runtime", str(RUNTIME), "-Scenario", variant],
                    capture_output=True, encoding="utf-8", errors="replace", timeout=35, env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                print(f"{variant}: subprocess={time.monotonic()-started:.3f}s exit={result.returncode}")
                if result.stdout:
                    print(result.stdout, end="")
                if result.stderr:
                    print(result.stderr, file=sys.stderr, end="")
                self.assertEqual(result.returncode, 0, variant)

    def test_A_internal_thunder(self): self.run_pipeline("internal")
    def test_native_library_stages_without_amane_post(self): self.run_pipeline("native-contract")
    def test_B_external_thunder(self): self.run_pipeline("external")
    def test_C_local_import(self): self.run_pipeline("local")
    def test_incomplete_proof(self): self.run_pipeline("incomplete")
    def test_duplicate_notification(self): self.run_pipeline("duplicate")
    def test_missing_event_reconciles(self): self.run_pipeline("missing-event")
    def test_amane_unavailable_before_staging_waits_for_recovery(self): self.run_pipeline("amane-down")
    def test_amane_unavailable_preserves_staged_file_until_recovery(self): self.run_pipeline("staged-down")
    def test_native_extensions_gap_blocks_staging(self): self.run_pipeline("format-gap")
    def test_unicode_nfd_nfc_repeated_events_and_restart(self): self.run_pipeline("unicode")
    def test_unicode_distinct_physical_names_are_not_merged(self): self.run_pipeline("unicode-collision")
    def test_native_retry_plan_survives_restart_and_stops(self): self.run_pipeline("retry-plan")
    def test_scan_response_loss(self): self.run_pipeline("lost-scan")
    def test_scrape_response_loss(self): self.run_pipeline("lost-scrape")
    def test_scan_done_scrape_failed(self): self.run_pipeline("scrape-failed")
    def test_emby_unavailable(self): self.run_pipeline("emby-down")
    def test_persistent_emby_queue_updates_existing_item(self): self.run_pipeline("emby-queue")
    def test_restart_from_journal(self): self.run_pipeline("restart")
    def test_legacy_pending_organize_escapes_without_resubmission(self): self.run_pipeline("legacy")
    def test_converge_cross_source(self): self.run_pipeline("cross-source")
    def test_converge_byte_identical_copies(self): self.run_pipeline("content-alias")
    def test_native_organize_completed_between_observations(self): self.run_pipeline("organize-receipt")
    def test_ready_old_task_under_load(self): self.run_pipeline("fairness")
    def test_refuse_dual_trigger_library(self): self.run_pipeline("policy")
    def test_rest_detail_lag(self): self.run_pipeline("detail-lag")
    def test_organize_failure(self): self.run_pipeline("organize-failed")
    def test_native_reconnect_after_completion(self): self.run_pipeline("reconnect")
    def test_file_removal(self): self.run_pipeline("removed")
    def test_native_progress(self): self.run_pipeline("progress")
    def test_competing_roots(self): self.run_pipeline("conflict")
    def test_concurrent_media(self): self.run_pipeline("concurrent")

    def test_existing_monitor_wakes_on_bridge_completion(self):
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell 7.4+ is required")
        with tempfile.TemporaryDirectory(prefix="avbd-04c1-watch-") as root:
            base = Path(root)
            for directory in ("lib", "complete", "bridge/Data", "bridge/Completed", "amane", "state"):
                (base / directory).mkdir(parents=True)
            shutil.copyfile(RUNTIME / "Watch-Library.ps1", base / "Watch-Library.ps1")
            shutil.copyfile(RUNTIME / "AmaneEvents.ps1", base / "AmaneEvents.ps1")
            shutil.copyfile(RUNTIME / "IntakeNative.ps1", base / "IntakeNative.ps1")
            (base / "local_media.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
            (base / "amane" / "token").write_text("fixture-value", encoding="utf-8")
            (base / "Control.ps1").write_text(r"""
param([switch]$Library)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'IntakeNative.ps1')
$stateRoot=Join-Path $PSScriptRoot 'state'
$settings=@{libraryRoot=(Join-Path $PSScriptRoot 'lib');completedRoot=(Join-Path $PSScriptRoot 'complete');
    thunderRoot=(Join-Path $PSScriptRoot 'bridge');amaneData=(Join-Path $PSScriptRoot 'amane');
    amaneUrl="http://127.0.0.1:$env:AVBD_FIXTURE_WS_PORT"}
function Assert-AmaneInstance { @{data_dir=$settings.amaneData} }
function Get-Amane($Path) {
    if ($Path -ne 'docs/openapi.json') { throw 'Unexpected mock route' }
    [pscustomobject]@{paths=[pscustomobject]@{'/api/system/desktop'=@{get=@{operationId='desktop_info'}}}}
}
function Enter-ProjectLock($Name,$Seconds) {[IO.File]::Open((Join-Path $stateRoot "$Name.lock"),'OpenOrCreate','ReadWrite','None')}
function Save-State($Path,$Value) {[IO.File]::WriteAllText($Path,(ConvertTo-Json -InputObject $Value -Compress))}
function Read-State($Path) {if ([IO.File]::Exists($Path)) { ConvertFrom-Json -AsHashtable ([IO.File]::ReadAllText($Path)) }}
function Get-ModeEvent($Name) { @{state='RUNNING'} }
function Write-Log($Component,$Message) { [Console]::Error.WriteLine("$Component $Message") }
function Get-SafeError($ErrorRecord) { $ErrorRecord.ToString() + ' ' + $ErrorRecord.ScriptStackTrace }
function Invoke-IntakeReconciliation([switch]$EventOnly) { $false }
function Get-RefreshState { @{library_refresh_pending=$false} }
function Invoke-DownloadIntake($VideoTypes,[switch]$Discover,[object[]]$AmaneEvents=@()) {
    if ($Discover) { [IO.File]::AppendAllText((Join-Path $stateRoot 'calls.txt'),"discover`n") }
    foreach ($event in $AmaneEvents) { [IO.File]::AppendAllText((Join-Path $stateRoot 'events.txt'),"$($event.type)`n") }
    @{queued=$false;nextUtc=[DateTimeOffset]::UtcNow.AddHours(1).ToString('o')}
}
""", encoding="utf-8")
            env = fixture_env(root)
            env["ProgramFiles(x86)"] = str(base)
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
            with socketserver.TCPServer(("127.0.0.1", 0), WebSocketFixture) as server:
                server.connections = 0
                server.rejected_paths = 0
                env["AVBD_FIXTURE_WS_PORT"] = str(server.server_address[1])
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    self.run_monitor(pwsh, base, env)
                    self.assertGreaterEqual(server.connections, 2)
                    self.assertEqual(server.rejected_paths, 0)
                finally:
                    server.shutdown()
                    worker.join(5)

    def run_monitor(self, pwsh, base, env):
            with subprocess.Popen(
                [pwsh, "-NoProfile", "-NonInteractive", "-File", str(base / "Watch-Library.ps1")],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as watcher:
                calls = base / "state" / "calls.txt"
                owned = base / "state" / "library-worker.json"
                try:
                    self.until(lambda: owned.is_file() and calls.is_file(), watcher)
                    self.assertEqual(calls.read_text("utf-8").splitlines(), ["discover"])
                    start = time.monotonic()
                    (base / "bridge" / "Data" / "intake-completion.wake").touch()
                    self.until(lambda: len(calls.read_text("utf-8").splitlines()) >= 2, watcher)
                    print(f"bridge watcher notification to scheduler invocation: {time.monotonic()-start:.3f}s")
                    events = base / "state" / "events.txt"
                    self.until(lambda: events.is_file() and events.read_text("utf-8").splitlines().count("connection.ready") >= 2,
                               watcher, timeout=12)
                    received = events.read_text("utf-8").splitlines()
                    self.assertTrue({"file.discovered", "file.removed", "task.started", "task.progress",
                                     "task.completed", "task.failed", "connection.lost"}.issubset(received), received)
                    print("Amane WebSocket loopback: cookie, six native messages, close, and reconnect verified")
                finally:
                    if owned.is_file() and watcher.poll() is None:
                        stamp = json.loads(owned.read_text("utf-8"))
                        (base / "state" / "library-worker-stop.json").write_text(json.dumps(stamp), encoding="utf-8")
                    try:
                        out, err = watcher.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        watcher.kill()
                        out, err = watcher.communicate()
                    if out:
                        print(out.decode("utf-8", errors="replace"), end="")
                    if err:
                        print(err.decode("utf-8", errors="replace"), file=sys.stderr, end="")
                self.assertEqual(watcher.returncode, 0)

    def until(self, condition, proc, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and proc.poll() is None:
            if condition():
                return
            time.sleep(.05)
        self.fail("isolated monitor did not emit its wake record")


class IntakeEvidence(unittest.TestCase):
    def test_find_ids_without_response_and_ignore_unrelated_organize(self):
        with sqlite3.connect(":memory:", isolation_level=None) as db:
            db.executescript("""
                CREATE TABLE tasks(id INTEGER PRIMARY KEY, type, status, created_at, started_at,
                    finished_at, result, error, payload, root_task_id);
                CREATE TABLE task_links(parent_task_id, child_task_id);
                CREATE TABLE media_files(id, library_id, path, size, metadata_id);
                INSERT INTO media_files VALUES (9,2,'stage/folder/source.asset',5,3);
                INSERT INTO task_links VALUES (14,15),(88,16);
            """)
            rows = [
                (11, "REFRESH", {"library_id": 3, "path": "stage/folder"}, 11),
                (12, "REFRESH", {"library_id": 2, "path": "stage/folder"}, 12),
                (13, "SCRAPE", {"media_file_id": 1}, 13),
                (14, "SCRAPE", {"media_file_id": 9}, 14),
                (15, "ORGANIZE", {"library_id": 2, "media_file_ids": [9]}, 14),
                (16, "ORGANIZE", {"library_id": 2, "media_file_ids": [9]}, 16),
            ]
            for task_id, kind, payload, root in rows:
                db.execute("INSERT INTO tasks VALUES(?,?, 'DONE','t0','t1','t2','{}',NULL,?,?)",
                           (task_id, kind, json.dumps(payload), root))
            result = receipt(db, 2, "stage/folder", "stage/folder/source.asset", None, None, None, 11, 12)
            self.assertEqual([result[k][0]["id"] for k in ("scans", "scrapes", "organized")], [12, 14, 15])
            db.rollback()
            db.execute("INSERT INTO tasks VALUES(17,'SCRAPE','QUEUED',NULL,NULL,NULL,NULL,NULL,?,17)",
                       (json.dumps({"media_file_id": 9}),))
            ambiguous = receipt(db, 2, "stage/folder", "stage/folder/source.asset", 9, 12, None, 11, 12)
            self.assertEqual([t["id"] for t in ambiguous["scrapes"]], [14, 17])
            self.assertEqual(ambiguous["organized"], [])

    def test_file_identity_and_conflict(self):
        with tempfile.TemporaryDirectory(prefix="avbd-04c1-files-") as root:
            source, dest, occupied = (Path(root) / s for s in ("source.asset", "dest.asset", "other.asset"))
            source.write_text("fixture bytes", encoding="utf-8")
            occupied.write_text("other", encoding="utf-8")
            identity = str(source.stat().st_ino)
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            self.assertEqual(safe_link("link", source, dest, "0"), "identity-changed")
            self.assertFalse(dest.exists())
            with patch("intake_link.os.link") as create:
                self.assertEqual(safe_link("link", source, dest, identity), "linked")
            create.assert_called_once_with(source, dest)
            self.assertEqual(safe_link("check", source, source, identity), "same")
            self.assertEqual(safe_link("link", source, occupied, identity), "conflict")
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), expected)
            self.assertEqual(occupied.read_text("utf-8"), "other")

    def test_event_admission_without_downstream_databases(self):
        with tempfile.TemporaryDirectory(prefix="avbd-04c1-events-") as root:
            base = Path(root)
            (base / "Manual" / "Thunder").mkdir(parents=True)
            native = base / "native.sqlite"
            sqlite3.connect(native).close()
            cfg = {"state": root, "completedRoot": root}
            with (
                patch("reconcile_intake.local_receipts", return_value=[{"key": "local"}]),
                patch("reconcile_intake.native_tasks", return_value=[{"key": "native"}]),
            ):
                result = event_plan(cfg, native)
            self.assertEqual([r["key"] for r in result["candidates"]], ["local", "native"])
            self.assertEqual(result["refresh"], [])

    def test_emby_exact_unique_path(self):
        with tempfile.TemporaryDirectory(prefix="avbd-04c1-index-") as root:
            database = Path(root) / "index.sqlite"
            with closing(sqlite3.connect(database)) as db, db:
                db.executescript("""
                    CREATE TABLE MediaItems(Id, Path, Type);
                    CREATE TABLE MediaStreams2(ItemId, IsExternal, Path);
                    INSERT INTO MediaItems VALUES(1,'one.asset',5),(2,'two.asset',5),(3,'two.asset',5);
                    INSERT INTO MediaStreams2 VALUES(1,1,'one.srt');
                """)
            wanted = [{"id": "first", "path": "one.asset", "subtitles": ["one.srt"]},
                      {"id": "duplicate", "path": "two.asset", "subtitles": []},
                      {"id": "missing", "path": "missing.asset", "subtitles": []}]
            self.assertEqual(verify(database, wanted), [{"entry": "first", "item": 1}])
