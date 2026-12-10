"""Verify exact Emby entries and decode frames from the original streams in the isolated library."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.request import build_opener,ProxyHandler,Request

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from processing_status import build
from reconcile_intake import plan


def verify(lab,headers):
    cfg=json.loads((lab/"runtime/settings.json").read_text("utf-8-sig"))
    state=Path(cfg["state"])
    journal=json.loads((state/"download-intake.json").read_text("utf8"))
    ready=json.loads((lab/"ready.json").read_text("utf8"))
    client=build_opener(ProxyHandler({}))
    result={}
    for k,r in journal.items():
        if r["stage"]=="excluded":
            if "trailer" not in r["source"] or r.get("target"):raise ValueError("Unexpected exclusion")
            continue
        src=Path(r["source"]); dst=Path(r["target"])
        if not src.is_relative_to(lab) or not dst.is_relative_to(Path(cfg["libraryRoot"])) or not dst.samefile(src):
            raise ValueError("Lab path identity mismatch")
        with src.open("rb") as f:digest=hashlib.file_digest(f,"sha256").hexdigest()
        if digest!=(r["hash"] if r["provider"]=="local-file" else ready["sha256"]):raise ValueError("Unexpected content")
        with sqlite3.connect(Path(cfg["avdbDatabase"]).as_uri()+"?mode=ro",uri=True) as conn:
            if conn.execute("SELECT count(*) FROM download_log WHERE resource_key=?",("magnet:"+r["hash"],)).fetchone()[0]:
                raise ValueError("AVdb submission found for independent test")
        with sqlite3.connect((Path(cfg["embyData"])/"data/library.db").as_uri()+"?mode=ro",uri=True) as conn:
            rows=conn.execute("select Id from MediaItems where Type=5 and Path=?",(str(dst),)).fetchall()
        if len(rows)!=1:raise ValueError("Expected one indexed film at the exact library path")
        item=rows[0][0];url=cfg["embyUrl"]+f"/emby/Videos/{item}/stream.mp4?Static=true"
        with client.open(Request(url,headers={**headers,"Range":"bytes=0-1048575"}),timeout=10) as resp:
            if resp.status!=206:raise ValueError("Original stream unavailable")
            sample=resp.read(1048576)
        ffmpeg=Path(cfg["embyExe"]).with_name("ffmpeg.exe")
        frames=subprocess.run([str(ffmpeg),"-v","quiet","-nostdin","-threads","1","-hwaccel","none",
                        "-i","pipe:0","-map","0:v:0","-frames:v","5","-f","framemd5","pipe:1"],
                        input=sample,capture_output=True,timeout=12,check=True)
        count=sum(line.startswith(b"0,") for line in frames.stdout.splitlines())
        if count!=5:raise ValueError("Expected five decoded video frames")
        result[r["provider"]]=dict(item=item,frames=count,sha256=digest,hardlink=True,stage=r["stage"],outcome=r["outcome"])
    groups=build(cfg,False)
    result["view"]={k:len(v) for k,v in groups.items()}
    if result["view"]!={"films":3,"filtered":1,"review":0}:raise ValueError(result["view"])
    replay=plan(cfg)
    if any(replay.values()):raise ValueError("Reconciliation requested duplicate work")
    return result


if __name__=="__main__":
    print(json.dumps(verify(Path(sys.argv[1]),json.load(sys.stdin)),ensure_ascii=True))
