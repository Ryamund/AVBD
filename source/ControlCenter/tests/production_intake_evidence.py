"""Read-only witness for a production intake. No downloader, Amane or Emby mutations."""
import csv
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, Request


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def timestamp(value):
    if not value:
        return ""
    if isinstance(value,(int,float)):
        date=datetime.fromtimestamp(value/1000 if value>10**11 else value,timezone.utc)
    else:
        date=datetime.fromisoformat(value)
        if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")


def decode(item, size, cfg, headers):
    opener=build_opener(ProxyHandler({}))
    url=cfg["embyUrl"]+f"/emby/Videos/{int(item)}/stream.mp4?Static=true"
    endpoint="/"+secrets.token_hex(24)
    class Stream(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path!=endpoint:return self.send_error(404)
            r=re.fullmatch(r"bytes=(\d+)-(\d*)",self.headers.get("Range","bytes=0-"))
            if not r:return self.send_error(416)
            start=int(r[1])
            if start>=size:return self.send_error(416)
            end=min(size-1,int(r[2]) if r[2] else size-1)
            try:
                req=Request(url,headers={**headers,"Range":f"bytes={start}-{end}"})
                with opener.open(req,timeout=6) as resp:
                    if resp.status!=206 or resp.headers.get("Content-Range")!=f"bytes {start}-{end}/{size}":
                        return self.send_error(502)
                    self.send_response(206)
                    for key in ("Content-Type","Content-Length","Content-Range","Accept-Ranges"):
                        if key in resp.headers:self.send_header(key,resp.headers[key])
                    self.end_headers()
                    sent=0
                    while sent<32*1024*1024:
                        chunk=resp.read(65536)
                        if not chunk:break
                        self.wfile.write(chunk)
                        sent+=len(chunk)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
    with ThreadingHTTPServer(("127.0.0.1",0),Stream) as proxy:
        threading.Thread(target=proxy.serve_forever,daemon=True).start()
        try:
            ff=Path(cfg["embyExe"]).with_name("ffmpeg.exe")
            result=subprocess.run([str(ff),"-v","quiet","-nostdin","-threads","1","-hwaccel","none",
                "-i",f"http://127.0.0.1:{proxy.server_port}{endpoint}","-map","0:v:0","-frames:v","3",
                "-threads","1","-f","framemd5","pipe:1"],capture_output=True,timeout=25)
            return sum(line.startswith(b"0,") for line in result.stdout.splitlines()) if result.returncode==0 else 0
        finally:proxy.shutdown()


def main(config,lab,headers):
    cfg=read(config)
    state=Path(cfg["state"])
    journal=read(state/"download-intake.json")
    publications=read(state/"verified-publications.json")
    specs=read(lab/"ready.json")+ (read(lab/"file-inputs.json") if (lab/"file-inputs.json").exists() else [])
    allowed={e["name"]:e for e in specs}
    findings=[]
    with sqlite3.connect((Path(cfg["embyData"])/"data/library.db").as_uri()+"?mode=ro",uri=True) as emby, \
         sqlite3.connect((Path(cfg["amaneData"])/"amane.db").as_uri()+"?mode=ro",uri=True) as amane:
        for key,r in journal.items():
            src=Path(r["source"])
            if key!="748000fd307716f11dc7c369202e332fd7a68f62-1" and src.name not in allowed:continue
            dst=Path(r.get("target") or ".")
            matches=emby.execute("select Id from MediaItems where Type=5 and Path=?",(str(dst),)).fetchall()
            task=amane.execute("select created_at,started_at from tasks where id=?",(r.get("refreshId"),)).fetchone()
            pub=publications.get(str(dst),{})
            same=dst.is_file() and src.is_file() and src.samefile(dst) and src.stat().st_size==r["size"]
            item=matches[0][0] if len(matches)==1 and str(matches[0][0])==str(pub.get("item")) else None
            frames=decode(item,r["size"],cfg,headers) if same and item else 0
            verified=r.get("verifiedUtc")
            if verified==r.get("hostDoneUtc") and r["provider"]=="qbittorrent":verified=None
            row=dict(film=allowed[src.name]["code"] if src.name in allowed else "SAME-710",
                source=r["provider"],downloaded=timestamp(r.get("hostDoneUtc")),registered=timestamp(r.get("discoveredUtc")),
                sizeVerified=timestamp(verified),verificationUpperBound=timestamp(r.get("discoveredUtc")) if not verified else "",
                amaneCreated=timestamp(task[0] if task else None),
                amaneStarted=timestamp(task[1] if task else None),published=timestamp(r.get("firstPublishedUtc")),
                embyObserved=timestamp(pub.get("firstObservedUtc")),amaneId=r.get("refreshId"),embyId=item,
                rows=len(matches),sameFile=same,frames=frames,stage=r["stage"],outcome=r.get("outcome"))
            findings.append(row)
    if findings:
        with (lab/"production-timing.csv").open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=findings[0]);writer.writeheader();writer.writerows(findings)
    for row in findings:print(json.dumps(row,ensure_ascii=True))

if __name__=="__main__":main(Path(sys.argv[1]),Path(sys.argv[2]),json.load(sys.stdin))
