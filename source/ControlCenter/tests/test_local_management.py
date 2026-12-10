import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from local_media import connection, enqueue, work
from manual_intake import local_receipts
from task_history import thunder_state


class LocalManagement(unittest.TestCase):
    def test_status_requires_direct_evidence(self):
        self.assertEqual(thunder_state(None,123,"a","UNKNOWN"),"UNKNOWN")
        self.assertEqual(thunder_state({},123,"a","UNKNOWN"),"MISSING")
        self.assertEqual(thunder_state({("123","a"):(8,0,10,100,100)},123,"a","UNKNOWN"),"HOST_DONE")
        self.assertEqual(thunder_state({("123","a"):(5,0,0,100,50)},123,"a","PAUSED"),"PAUSED")
        self.assertEqual(thunder_state({("123","a"):(5,10,0,100,50)},123,"a","UNKNOWN"),"CANCELLED")

    def test_inbox_decode_dedup_and_number(self):
        settings=json.loads(Path(__file__).resolve().parents[1].joinpath("runtime/settings.json").read_text("utf-8-sig"))
        ffmpeg=Path(settings["embyExe"]).parent/"ffmpeg.exe"
        if os.name!="nt" or not ffmpeg.is_file():self.skipTest("requires installed Windows media decoder")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);completed=root/"Completed";library=root/"Library";library.mkdir()
            cfg=dict(completedRoot=str(completed),state=str(root),libraryRoot=str(library),embyExe=settings["embyExe"])
            inbox=completed/"Manual/Local";deep=inbox/"子目录 日本語"/("a"*100)/("b"*100)/"第三级"
            deep.mkdir(parents=True);source=deep/"原片.mp4"
            subprocess.run([str(ffmpeg),"-nostdin","-loglevel","error","-f","lavfi","-i","color=size=64x64:rate=1",
                            "-t","4","-c:v","mpeg4",str(source)],check=True)
            # A watch cycle discovers an unregistered file without any downloader state.
            self.assertFalse(work(cfg))
            def age():
                db=connection(cfg)
                with db:db.execute("update imports set updated=updated-10")
                db.close()
            age();self.assertTrue(work(cfg))
            rows=list(local_receipts(root,completed));self.assertEqual(len(rows),1);self.assertTrue(source.samefile(rows[0]["source"]))
            self.assertEqual(rows[0]["provider"],"local-file")
            other=root/"同内容不同名称.mp4";shutil.copyfile(source,other)
            self.assertEqual(enqueue(cfg,other),(1,1));age();self.assertTrue(work(cfg))
            self.assertEqual(len(list(local_receipts(root,completed))),1)
            bad=inbox/"未写完整.mp4";bad.write_bytes(b"broken")
            work(cfg);age();self.assertFalse(work(cfg))
            db=connection(cfg)
            self.assertEqual(db.execute("select status from imports where path=?",(str(bad),)).fetchone()[0],"核验失败");db.close()
            numbered=root/"独立原件.mp4"
            subprocess.run([str(ffmpeg),"-nostdin","-loglevel","error","-f","lavfi","-i","color=white:size=64x64:rate=1",
                            "-t","4","-c:v","mpeg4",str(numbered)],check=True)
            enqueue(cfg,numbered,"ABC-101");age();self.assertTrue(work(cfg))
            one=next(r for r in local_receipts(root,completed) if r.get("number"))
            self.assertIn("ABC-101",Path(one["source"]).name);self.assertTrue(numbered.samefile(one["source"]))
