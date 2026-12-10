import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from reconcile_intake import plan, scan_receipt


def db(path,sql):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(sql)


class LostEvent(unittest.TestCase):
    def test_uncertain_scan_matches_only_the_committed_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            p=root/"amane.db"
            db(p,"create table tasks(id,type,created_at,payload);")
            payload=json.dumps({"library_id":2,"path":str(root/"film")})
            with closing(sqlite3.connect(p)) as c,c:
                c.execute("insert into tasks values(98,'REFRESH','2026-11-27 13:16:03.011528',?)",(payload,))
            cfg={"amaneData":tmp}
            self.assertEqual(scan_receipt(cfg,str(root/"film"),2,"2026-11-27T13:16:02Z")["id"],98)
            self.assertFalse(scan_receipt(cfg,str(root/"film"),3,"2026-11-27T13:16:02Z"))
            self.assertFalse(scan_receipt(cfg,str(root/"film"),2,"2026-11-27T13:16:04Z"))

    def test_native_completion_recovery_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for d in ["stage","library","complete/film","emby/data","amane"]:
                (root/d).mkdir(parents=True)
            cfg={k:str(root/v) for k,v in dict(state="",avdbDatabase="av.db",embyData="emby",amaneData="amane",
                     completedRoot="complete",thunderRoot="thunder").items()}
            def save(name,data):
                (root/name).write_text(json.dumps(data),encoding="utf8")
            save("download-intake-config.json",dict(stageRoot=str(root/"stage"),publishRoot=str(root/"library")))
            h="a"*40; key=h+"-0"; source=root/"complete/film/ABC-101.mp4";source.write_bytes(b"test")
            db(root/"av.db",f"create table download_log(resource_key,number,status);insert into download_log values('magnet:{h}','ABC-101','submitted');")
            db(root/"emby/data/library.db","create table MediaItems(Path,Type);")
            db(root/"amane/amane.db","create table media_files(path,size,metadata_id);create table metadata(id,number);")
            native=root/"TaskDb.dat"
            db(native,"create table BtTask(TaskId,InfoId,SeedFile);create table TaskBase(TaskId,SavePath,Name,CompletionTime,Status,ResourceSize,TotalReceiveValidSize);"
                      "create table BtFile(BtTaskId,FileIndex,FilePath,FileName,FileSize,ReceivedSize,Download,Status);")
            with closing(sqlite3.connect(native)) as n,n:
                n.execute("insert into BtTask values(1,?,?)",(bytes.fromhex(h),""))
                n.execute("insert into TaskBase values(1,?,'film',500,8,4,4)",(str(root/"complete"),))
                n.execute("insert into BtFile values(1,0,'','ABC-101.mp4',4,4,1,3)")
            self.assertEqual([r["key"] for r in plan(cfg,native)["candidates"]],[key])
            target=root/"library"/key/source.name
            target.parent.mkdir();os.link(source,target)
            self.assertEqual(plan(cfg,native)["refresh"],[str(target)])
            self.assertFalse(plan(cfg,native)["candidates"])
            with closing(sqlite3.connect(root/"emby/data/library.db")) as e,e:e.execute("insert into MediaItems values(?,5)",(str(target),))
            self.assertFalse(plan(cfg,native)["refresh"])
            row=dict(stage="done",source=str(source),target=str(target),selection=dict(decision="main"))
            save("download-intake.json",{key:row});target.unlink()
            self.assertEqual(plan(cfg,native)["retry"],[key])
            save("confirmed-library-removal-test.json",[dict(key=key)])
            self.assertFalse(plan(cfg,native)["retry"]);self.assertTrue(source.exists())
