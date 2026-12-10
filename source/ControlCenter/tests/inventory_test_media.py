"""Inventory known project fixtures. Only reads the configured services and media."""
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from processing_status import read
from thunder_proofs import VIDEO


def fixture(value):
    return bool(re.search(r"\bAVBDQA-\d+|\bSintel\b|\bTears of Steel\b|\bBig Buck Bunny\b|\bCosmos Laundromat\b|AVBD-Workflow-Audit", value or "", re.I))


def select(path, query):
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as db:
        db.row_factory=sqlite3.Row
        return [dict(r) for r in db.execute(query)]


def inventory(cfg):
    state = Path(cfg["state"])
    amane = Path(cfg["amaneData"])/"amane.db"
    avdb = Path(cfg["avdbDatabase"])
    thunder = Path(os.environ["ProgramFiles(x86)"])/"Thunder Network/Thunder/Profiles/TaskDb.dat"
    media = [r for r in select(amane, "SELECT id,path,metadata_id FROM media_files") if fixture(r["path"]) or "Independent downloads 109a" in r["path"]]
    ids = {r["id"] for r in media}
    jobs = [r for r in select(amane, "SELECT id,type,payload FROM tasks") if
            (json.loads(r["payload"] or "{}").get("media_file_id") in ids or
             bool(ids.intersection(json.loads(r["payload"] or "{}").get("media_file_ids") or [])) or
             fixture(r["payload"]) or any(str(Path(m["path"]).parent) == json.loads(r["payload"] or "{}").get("path") for m in media))]
    journals = [{"key":k,"name":Path(r["source"]).name,"stage":r.get("stage")} for k,r in read(state/"download-intake.json",{}).items() if fixture(r["source"])]
    qb = [dict(hash=r["hash"],name=r["name"],state=r["state"]) for r in read(state/"task-view-qb.json",[]) if fixture(r["name"])]
    bridge=select(Path(cfg["thunderRoot"])/"Data/tasks.sqlite","SELECT j.id,j.infohash,r.spec FROM jobs j LEFT JOIN resolved r ON r.hash=j.infohash")
    library=Path(cfg["libraryRoot"])
    video=[dict(path=str(p),fileId=str(p.stat().st_ino),links=p.stat().st_nlink) for p in library.rglob("*") if p.suffix.lower() in VIDEO and fixture(str(p)) and p.is_file()]
    emby=[r for r in select(Path(cfg["embyData"])/"data/library.db","SELECT Id,Path FROM MediaItems WHERE Type=5 AND Path IS NOT NULL") if fixture(r["Path"])]
    lab=Path("D:/AVBD-DownloaderLab")
    labs={}
    for d in lab.iterdir():
        if d.is_dir():
            files=[p for p in d.rglob("*") if p.is_file()]
            labs[d.name]={"total":len(files),"media":[str(p) for p in files if p.suffix.lower() in VIDEO|{".iso"}]}
    return dict(avdb_articles=[r for r in select(avdb,"SELECT tid,number,title,website FROM article WHERE website IN ('AVBD QA','webtorrent')") if fixture(r["number"]+" "+r["title"])],
                avdb_downloads=[r for r in select(avdb,"SELECT id,number,title FROM download_log") if fixture(r["number"]+" "+(r["title"] or ""))],
                qb_snapshot=qb,thunder=[r for r in select(thunder,"SELECT TaskId,Name,Status,SavePath FROM TaskBase") if fixture(r["Name"])],
                bridge=[{k:r[k] for k in ("id","infohash")} for r in bridge if fixture((json.loads(r["spec"] or "{}") or {}).get("name"))],
                amane_files=media,amane_metadata=[r for r in select(amane,"SELECT id,number,title FROM metadata") if fixture(r["number"]+" "+r["title"])],
                amane_tasks=[{"id":r["id"],"type":r["type"]} for r in jobs],library=video,emby=emby,control_journal=journals,labs=labs)


if __name__=="__main__":
    cfg=read(Path(__file__).resolve().parents[1]/"runtime/settings.json",{})
    data=inventory(cfg)
    print(json.dumps(data,ensure_ascii=False,indent=2))
