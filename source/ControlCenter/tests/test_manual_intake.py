import hashlib
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from manual_intake import local_receipts, native_tasks, register_local
from reconcile_intake import manual_ready
from select_video import decide


class ManualIntake(unittest.TestCase):
    def test_nested_relocation_uses_identity_and_rejects_replacement(self):
        with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as db:
            root=Path(tmp)
            rel=Path("日本語 中文 空格")/("长"*75)/("あ"*74)
            folder=root/"FC2-PPV-1234567"/rel
            folder.mkdir(parents=True)
            name="FC2PPV-1234567.mp4"
            original=folder/name
            original.write_bytes(b"payload")
            db.executescript("create table TaskBase(TaskId,Name,SavePath,ResourceSize,CompletionTime,Status,TotalReceiveValidSize,Url);"
                "create table BtTask(TaskId,InfoId);create table BtFile(BtTaskId,FileIndex,FileName,FilePath,FileSize,ReceivedSize,Status,Download);")
            db.execute("insert into TaskBase values(1,'FC2-PPV-1234567',?,7,?,8,7,'magnet:')",(str(root),int(time.time()*1000)))
            db.execute("insert into BtTask values(1,?)",(b"x"*20,))
            db.execute("insert into BtFile values(1,7,?,?,7,7,3,1)",(name,str(rel)))
            row,=native_tasks(db,root)
            self.assertEqual(Path(row["source"]),original)
            self.assertEqual(decide([str(rel/name),"extra.mp4"],0,"FC2-1234567","",3450,1080,"h264")[0],"main")
            moved=root/name
            original.rename(moved)
            original.write_bytes(b"changed")
            prior={row["key"]:row}
            got,=native_tasks(db,root,receipts=prior)
            self.assertEqual(Path(got["source"]),moved)
            moved.write_bytes(b"changed")
            issues=[]
            self.assertFalse(list(native_tasks(db,root,issues,prior)))
            self.assertEqual(len(issues),1)
    def test_event_only_wakes_for_unseen_verified_project_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            inbox=base/"Manual"/"Thunder"
            inbox.mkdir(parents=True)
            native=base/"TaskDb.dat"
            cfg={"state":directory,"completedRoot":directory}
            with closing(sqlite3.connect(native)) as db, db:
                db.executescript("""CREATE TABLE TaskBase(TaskId,Name,SavePath,ResourceSize,CompletionTime,Status,TotalReceiveValidSize,Url);
                    CREATE TABLE BtTask(TaskId,InfoId);""")
                (inbox/"movie.mp4").write_bytes(b"data")
                db.execute("insert into TaskBase values(1,?,?,?,?,?,?,?)",
                           ("movie.mp4",str(inbox),4,int(time.time()*1000),4,3,"https://example.test/movie"))
            self.assertFalse(manual_ready(cfg,native))
            with closing(sqlite3.connect(native)) as db, db:
                db.execute("update TaskBase set Status=8")
            self.assertFalse(manual_ready(cfg,native))
            with closing(sqlite3.connect(native)) as db, db:
                db.execute("update TaskBase set TotalReceiveValidSize=4")
                row,=native_tasks(db,inbox)
            self.assertTrue(manual_ready(cfg,native))
            import json
            (base/"download-intake.json").write_text(json.dumps({row["key"]:row}))
            self.assertFalse(manual_ready(cfg,native))

    def test_native_opt_in(self):
        with tempfile.TemporaryDirectory() as directory, closing(sqlite3.connect(":memory:")) as db:
            root=Path(directory)/"Manual"/"Thunder";root.mkdir(parents=True)
            db.executescript("""create table TaskBase(TaskId,Name,SavePath,ResourceSize,CompletionTime,Status,TotalReceiveValidSize,Url);
                create table BtTask(TaskId, InfoId);create table BtFile(BtTaskId,FileIndex,FileName,FilePath,FileSize,ReceivedSize,Status,Download);""")
            for i,save,status in [(1,root,8),(2,root.parent/"Thunder-other",8),(3,root,4),(4,root,8)]:
                db.execute("insert into TaskBase values(?,?,?,?,?, ?,?,?)",(i,"feature.mp4",str(save)+"\0",4,int(time.time()*1000),status,3 if i==4 else 4,"https://example.test/fixture"))
            (root/"feature.mp4").write_bytes(b"test")
            records=list(native_tasks(db,root))
            self.assertEqual([x["hostJob"] for x in records],["1"])
            db.execute("insert into BtTask values(1,?)",(b"x"*20,))
            db.execute("insert into BtFile values(1,0,'feature.mp4','',4,4,3,1)")
            self.assertEqual(list(native_tasks(db,root))[0]["hash"],(b"x"*20).hex())
            db.execute("update BtFile set Status=1")
            issues=[]
            self.assertFalse(list(native_tasks(db,root,issues)))
            self.assertEqual({r["task"] for r in issues},{"1","4"})
            self.assertTrue(all(r["reason"] for r in issues))

    def test_local_receipt_and_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            state=Path(directory);completed=state/"Completed";completed.mkdir()
            src=state/"Feature.mp4";src.write_bytes(b"verified")
            cfg=dict(state=str(state),completedRoot=str(completed))
            digest=hashlib.sha256(src.read_bytes()).hexdigest()
            with self.assertRaises(ValueError):register_local(src,"f"*64,cfg)
            link=register_local(src,digest,cfg)
            self.assertTrue(os.path.samefile(link,src))
            register_local(src,digest,cfg)
            duplicate=state/"Other name.mp4";duplicate.write_bytes(src.read_bytes())
            self.assertEqual(register_local(duplicate,digest,cfg),link)
            self.assertEqual(list(link.parent.iterdir()),[link])
            self.assertEqual(len(list(local_receipts(state,completed))),1)
            src.write_bytes(b"changed");self.assertFalse(list(local_receipts(state,completed)))
            names=["Feature.mp4","extras/trailer.mp4"]
            self.assertEqual(decide(names,0,"","",188,720,"h264")[0],"main")
            self.assertEqual(decide(names,1,"","",4,720,"h264")[0],"excluded")
