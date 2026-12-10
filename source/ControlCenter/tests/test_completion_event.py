"""Exercise the actual Windows event watcher with a delayed native completion commit."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing

from test_reconciliation import db


def until(test, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = test()
        if result:
            return result
        time.sleep(.2)
    raise TimeoutError("Expected event or process state did not arrive")


@unittest.skipUnless(os.name == "nt" and shutil.which("pwsh"), "Windows PowerShell watcher")
class NativeCompletionEvent(unittest.TestCase):
    def test_database_commit_after_file_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "runtime"
            runtime.mkdir()
            for f in (Path(__file__).resolve().parents[1]/"runtime").iterdir():
                if f.suffix in {".ps1", ".py"}:
                    shutil.copy(f, runtime/f.name)
            (runtime/"Control.ps1").rename(runtime/"Runtime.ps1")
            # Keep OS event handling, downloader proof, reconciliation and journaling real.
            # The test ends at the verified receipt and must never submit to live services.
            (runtime/"Control.ps1").write_text(
                "param([switch]$Library)\n. (Join-Path $PSScriptRoot 'Runtime.ps1') -Library\n"
                "function Invoke-DownloadIntake {return $false}\nfunction Get-EmbyIdentity {return ''}\n")
            inbox = root/"complete/Manual/Thunder"
            native = root/"Thunder Network/Thunder/Profiles/TaskDb.dat"
            for folder in (inbox, native.parent, root/"logs", root/"library", root/"stage", root/"emby/data", root/"amane"):
                folder.mkdir(parents=True)
            cfg = dict(state=tmp, libraryRoot=str(root/"library"), completedRoot=str(root/"complete"),
                       thunderRoot=str(root/"bridge"), amaneData=str(root/"amane"), embyData=str(root/"emby"),
                       avdbDatabase=str(root/"av.db"), embyServerId="test")
            (runtime/"settings.json").write_text(json.dumps(cfg))
            (root/"download-intake-config.json").write_text(json.dumps(dict(stageRoot=str(root/"stage"),publishRoot=str(root/"library"))))
            db(root/"av.db","create table download_log(resource_key,number,status)")
            db(root/"emby/data/library.db","create table MediaItems(Path,Type)")
            db(root/"amane/amane.db","create table media_files(path,size,metadata_id);create table metadata(id,number)")
            db(native,"create table TaskBase(TaskId,Name,SavePath,ResourceSize,CompletionTime,Status,TotalReceiveValidSize,Url);"
               "create table BtTask(TaskId, InfoId);")
            journal = root/"native-completion.json"
            worker = subprocess.Popen([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-File", str(runtime/"Watch-Library.ps1")],
                env={**os.environ, "ProgramFiles(x86)":tmp}, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                until((root/"reconciliation-status.json").exists, 20)
                (inbox/"feature.mp4").write_bytes(b"sample")
                with closing(sqlite3.connect(native)) as c, c:
                    c.execute("insert into TaskBase values(1,'feature.mp4',?,6,0,4,2,'http://localhost/test')",(str(inbox),))
                time.sleep(4)
                self.assertFalse(journal.exists())
                started = time.monotonic()
                with closing(sqlite3.connect(native)) as c, c:
                    c.execute("update TaskBase set CompletionTime=?,Status=8,TotalReceiveValidSize=6",(int(time.time()*1000),))
                until(journal.exists, 35)
                record, = json.loads(journal.read_text("utf-8-sig")).values()
                self.assertEqual(record["source"],str(inbox/"feature.mp4"))
                self.assertEqual(record["hostJob"],"1")
                print(f"Thunder completion commit -> verified receipt: {time.monotonic()-started:.1f}s")
            finally:
                owner = root/"library-worker.json"
                if owner.exists():
                    stop = root/"stop.tmp"
                    stop.write_text(json.dumps({"instance":json.loads(owner.read_text("utf-8-sig"))["instance"]}))
                    os.replace(stop, root/"library-worker-stop.json")
                worker.wait(timeout=20)
