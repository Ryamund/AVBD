"""Local inbox discovery and bounded media verification on the existing A monitor."""
import argparse
import ctypes
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from manual_intake import register_local
from reconcile_intake import read
from thunder_proofs import VIDEO, below

SCHEMA="""CREATE TABLE IF NOT EXISTS imports(path TEXT PRIMARY KEY COLLATE NOCASE, stamp TEXT NOT NULL,
 status TEXT NOT NULL, number TEXT NOT NULL, expected TEXT NOT NULL, digest TEXT NOT NULL DEFAULT '',
 message TEXT NOT NULL DEFAULT '', updated REAL NOT NULL)"""
BUSY=("排队中","正在核验","等待写入结束")


def connection(cfg):
    db=sqlite3.connect(Path(cfg["state"])/"local-media.sqlite",timeout=8)
    db.row_factory=sqlite3.Row
    db.execute(SCHEMA)
    return db


def stamp(p):
    s=p.stat()
    return f"{s.st_dev}/{s.st_ino}/{s.st_size}/{s.st_mtime_ns}"


def paths(root, inbox, receipts):
    if root.is_file():
        yield root
        return
    if not root.is_dir():raise ValueError("所选目录不存在")
    for folder,dirs,files in os.walk(root,followlinks=False):
        parent=Path(folder)
        dirs[:]=[d for d in dirs if below(Path(parent.anchor),parent/d)
                 and not (parent==inbox and (receipts/(d+".json")).is_file())]
        for f in files:
            if Path(f).suffix.lower() in VIDEO:yield parent/f


def enqueue(cfg,root,number="",expected="",automatic=False):
    completed=Path(cfg["completedRoot"]);inbox=completed/"Manual/Local"
    if not root.is_absolute() or root.drive.lower()!=completed.drive.lower() or not below(Path(root.anchor),root) or ".." in root.parts:
        raise ValueError("请选择媒体盘上的视频或目录")
    if number and not re.fullmatch(r"[\w][\w. -]{0,74}",number):raise ValueError("影片编号含有无效字符或过长")
    if expected and not re.fullmatch("[0-9a-fA-F]{64}",expected):raise ValueError("SHA-256 无效")
    if (number or expected) and not root.is_file():raise ValueError("编号和校验值仅适用于单个视频")
    removed_path=Path(cfg["state"])/"film-removals.json"
    removed=json.loads(removed_path.read_text("utf8")) if removed_path.exists() else {}
    ignored={name:sig for r in removed.values() for name,sig in r.get("stamps",{}).items()}
    total=added=0
    with closing(connection(cfg)) as db,db:
        for p in paths(root,inbox,Path(cfg["state"])/"local-imports"):
            if p.suffix.lower() not in VIDEO or not below(Path(p.anchor),p):continue
            signature=stamp(p)
            if automatic and ignored.get(str(p))==signature:continue
            total+=1
            old=db.execute("SELECT * FROM imports WHERE path=?", (str(p),)).fetchone()
            if old and old["stamp"]==signature:
                if automatic or old["status"] not in ("核验失败","等待写入结束"):
                    if not automatic and number and old["number"]!=number:raise ValueError("该文件已有登记，请在 Amane 中更正已有影片编号")
                    continue
            db.execute("""INSERT INTO imports(path,stamp,status,number,expected,updated) VALUES(?,?,'排队中',?,?,?)
                ON CONFLICT(path) DO UPDATE SET stamp=excluded.stamp,status=excluded.status,number=excluded.number,
                expected=excluded.expected,digest='',message='',updated=excluded.updated""",
                (str(p),signature,number.strip(),expected.lower(),time.time()))
            added+=1
    return total,added


def digest_stream(stream):
    return hashlib.file_digest(stream,"sha256").hexdigest()


def validate(cfg,p):
    app=Path(cfg["embyExe"]).parent
    flags=getattr(subprocess,"CREATE_NO_WINDOW",0)
    common=["-v","error","-protocol_whitelist","file,pipe"]
    probe=subprocess.run([str(app/"ffprobe.exe"),*common,"-select_streams","v:0","-show_entries",
        "format=duration:stream=codec_name,width,height","-of","json",str(p)],capture_output=True,timeout=30,creationflags=flags)
    if probe.returncode:raise ValueError("探测失败，文件可能尚未写完")
    info=json.loads(probe.stdout)
    if not info.get("streams") or not info["streams"][0].get("width"):raise ValueError("无法读取有效视频流")
    duration=float(info.get("format",{}).get("duration",0))
    if duration<=0:raise ValueError("无法核实时长")
    decode=subprocess.run([str(app/"ffmpeg.exe"),"-nostdin","-xerror",*common,"-threads","2","-i",str(p),
        "-map","0:v:0","-map","0:a?","-progress","pipe:1","-stats_period","60","-f","null","-"],
        capture_output=True,timeout=max(600,min(86400,duration*4)),creationflags=flags)
    ends=re.findall(rb"out_time_us=(\d+)",decode.stdout)
    if decode.returncode or not ends or int(ends[-1])/1e6 < duration-max(2,min(10,duration*.01)):
        raise ValueError("完整解码未通过，已保留原件")
    return duration


def process(cfg,row):
    # The host bridge already supplies a Windows read handle that denies concurrent writes.
    sys.path.insert(0,str(Path(__file__).with_name("thunder")))
    if not Path(__file__).with_name("thunder").is_dir():sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"XunleiBridge"))
    from bridge import read_without_writer
    p=Path(row["path"])
    if stamp(p)!=row["stamp"]:raise ValueError("文件在排队后发生变化，请重新核验")
    with read_without_writer(p) as stream:
        digest=digest_stream(stream)
        if row["expected"] and digest!=row["expected"]:raise ValueError("SHA-256 与提供的校验值不符")
        proof=read(Path(cfg["state"])/"local-imports"/(digest+".json"),{})
        if proof:
            canonical=Path(proof["source"])
            if canonical.is_file() and str(canonical.stat().st_ino)==proof["fileId"] and canonical.stat().st_mtime_ns==proof["mtime"] and canonical.stat().st_size==proof["size"]:
                if row["number"] and row["number"]!=proof.get("number"):raise ValueError("相同内容已登记，已有影片编号与本次指定值不同")
                return digest,"相同内容已登记"
        # A local copy of an existing Library item must not acquire a second publication path.
        for f in Path(cfg["libraryRoot"]).rglob("*"):
            if f.suffix.lower() not in VIDEO or not f.is_file() or f.stat().st_size!=p.stat().st_size:continue
            if os.path.samefile(f,p):return digest,"已在正式库："+str(f)
            with f.open("rb") as other:
                if digest_stream(other)==digest:return digest,"相同内容已在正式库："+str(f)
        seconds=validate(cfg,p)
        if stamp(p)!=row["stamp"]:raise ValueError("视频在解码时发生变化")
    if stamp(p)!=row["stamp"]:raise ValueError("文件身份已改变")
    member=dict(originalSource=str(p),number=row["number"],decodedSeconds=seconds)
    register_local(p,digest,cfg,member=member,display_number=row["number"])
    return digest,"完整解码通过，已登记本地媒体"


def work(cfg):
    import msvcrt
    state=Path(cfg["state"])
    with (state/"local-media-worker.lock").open("a+b") as guard:
        guard.seek(0)
        try:msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:return False
        completed=Path(cfg["completedRoot"]);inbox=completed/"Manual/Local"
        inbox.mkdir(parents=True,exist_ok=True)
        enqueue(cfg,inbox,automatic=True)
        with closing(connection(cfg)) as db:
            row=db.execute("""SELECT * FROM imports WHERE status IN (?,?,?) AND updated<? ORDER BY updated LIMIT 1""",
                           (*BUSY,time.time()-3)).fetchone()
            if not row:return False
            with db:db.execute("UPDATE imports SET status='正在核验',updated=? WHERE path=?",(time.time(),row["path"]))
            digest="";status="已登记"
            try:digest,msg=process(cfg,row)
            except (OSError,ValueError,subprocess.SubprocessError) as ex:
                sharing=getattr(ex,"winerror",None) in (32,33)
                status="等待写入结束" if sharing else "核验失败";msg=str(ex)
            with db:db.execute("UPDATE imports SET status=?,digest=?,message=?,updated=? WHERE path=? AND stamp=?",
                (status,digest,msg,time.time(),row["path"],row["stamp"]))
            return status=="已登记"


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("enqueue","work"))
    parser.add_argument("path",nargs="?")
    parser.add_argument("--number",default="");parser.add_argument("--expected",default="")
    args=parser.parse_args();cfg=read(Path(__file__).with_name("settings.json"),{})
    try:
        if args.action=="work":sys.exit(10 if work(cfg) else 0)
        else:
            total,new=enqueue(cfg,Path(args.path),args.number,args.expected)
            print(json.dumps(dict(message=f"发现 {total} 个视频，新排队 {new} 个。可在「本地导入」查看结果。")))
    except (OSError,ValueError,sqlite3.Error) as exc:
        print(json.dumps(dict(error=str(exc))))
        if args.action=="work":sys.exit(1)
