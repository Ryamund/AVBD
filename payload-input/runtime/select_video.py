"""Decide publication from the complete video list, submission identity and a local media probe."""
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

EXTRA = re.compile(r"(?:^|[\\/_. -])(?:sample|trailer|teaser|promo|bonus|extras?)(?:$|[\\/_. -])|广告|廣告|推广|推廣|预告|預告|游戏大全|遊戲大全|信誉保证|信譽保證|社\s*[區区]\s*最\s*新\s*情\s*[報报]", re.I)
PART = re.compile(r"(?:^|[^a-z0-9])(?:cd|disc|disk|part|pt)[ _.-]*0*(\d+)(?!\d)", re.I)
VERSION = re.compile(r"(?:2160p|1080p|720p|4k|hevc|x26[45]|h[.]?26[45])", re.I)
CODE = re.compile(r"(?<![a-z0-9])(?:FC2[-_ ]?(?:PPV[-_ ]?)?(\d{5,9})|([a-z]{2,10})[-_](\d{2,7}))(?![a-z0-9])", re.I)


def codes(text):
    return {("FC2-" + m[1]) if m[1] else (m[2].upper() + "-" + m[3]) for m in CODE.finditer(text)}


def decide(names, index, number, title, duration, height, codec, sizes=None):
    stems = [Path(n).stem for n in names]
    stem = stems[index]
    if EXTRA.search(names[index]):
        return "excluded", "样片、预告或推广标记"
    if not duration or not height or not codec:
        return "review", "缺少可验证的视频流或时长"
    peers = [i for i, n in enumerate(names) if not EXTRA.search(n)]
    if number:
        pattern = re.compile(r"(?<![a-z0-9])" + r"[-_ .]?".join(re.escape(t) for t in re.split(r"[-_ ]+",number)) + r"(?![a-z0-9])",re.I)
        hits = [i for i in peers if pattern.search(stems[i]) or codes(stems[i]) == {number}]
        canonical = lambda text: "".join(c for c in text.casefold() if c.isalnum())
        if not hits and len(peers)==1 and len(canonical(stem))>=5 and canonical(title or "").startswith(canonical(stem)):
            return "main", "下载记录标题与唯一视频相符"
        if index not in hits:
            return "review", "文件名与投递编号不一致，可能是附带视频或合集"
    else:
        hits = peers
    if len(hits)==1 and PART.search(stem) and int(PART.search(stem)[1])>1:
        return "review", "分段标记存在但第一段缺失"
    if len(hits) == 1 and (number or (title and title.casefold() in stem.casefold()) or (len(peers)==1 and duration>=180)):
        return "main", "单个匹配的视频流"
    parts = [PART.search(stems[i]) for i in hits]
    if number and parts and all(parts) and sorted(int(m[1]) for m in parts) == list(range(1,len(parts)+1)):
        if sizes and len(sizes)==len(names) and max(sizes[i] for i in hits)>0:
            if duration<120 and sizes[index]<max(sizes[i] for i in hits)/20:
                return "review", "分段长度和相对大小异常，保留待确认"
        return "main", "连续分段且影片编号一致"
    if any(VERSION.search(stems[i]) for i in hits):
        return "review", "可能有多个清晰度或编码版本"
    return "review", "多影片或文件归属不能唯一确认"


def inspect(request, database, ffprobe):
    digest=request["hash"]
    with sqlite3.connect(database.as_uri()+"?mode=ro",uri=True,timeout=2) as db:
        rows=db.execute("SELECT DISTINCT number,title FROM download_log WHERE resource_key=? AND status='submitted'",("magnet:"+digest,)).fetchall()
    numbers={n.strip().upper() for n,t in rows if n and n.strip()}
    title=rows[0][1] if len(rows)==1 else ""
    names=request["siblings"]
    index=request["position"]
    if not names or not 0<=index<len(names) or Path(names[index]).name.casefold()!=Path(request["source"]).name.casefold() or len(numbers)>1:
        return {"decision":"review","reason":"文件清单或下载记录不唯一"}
    duration=height=codec=None
    if True:
        try:
            proc=subprocess.run([str(ffprobe),"-v","error","-protocol_whitelist","file,pipe","-select_streams","v:0",
                  "-show_entries","stream=height,codec_name:format=duration","-of","json",request["source"]],
                  capture_output=True,check=True,timeout=4,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            info=json.loads(proc.stdout); stream=info["streams"][0]
            duration=float(info["format"]["duration"]);height=stream["height"];codec=stream["codec_name"]
        except (OSError,subprocess.SubprocessError,ValueError,KeyError,IndexError):
            pass
    number=next(iter(numbers),"")
    if request.get("provider")=="local-file" and request.get("number"):
        number=request["number"]
    if not number and request.get("provider") == "native-thunder" and request.get("taskName"):
        task_codes = codes(request["taskName"])
        if len(task_codes) == 1 and duration and duration >= 180:
            number = next(iter(task_codes))
    decision,reason=decide(names,index,number,title,duration,height,codec,request.get("sizes"))
    # BT input sizes are original expected member sizes, never current disk sizes.
    if request.get('provider') in ('thunder','native-thunder') or request.get('originalProvider')=='迅雷':
        sizes=request.get('sizes')
        if sizes and len(sizes)==len(names) and all(type(s) is int and s>0 for s in sizes):
            winner=max(range(len(sizes)),key=lambda i:(sizes[i],-i))
            decision,reason=('main','原始 BT 文件清单中预期体积最大的视频') if index==winner else ('excluded','不是原始 BT 清单中最大的视频')
            if index==winner and not(duration and height and codec):decision,reason='review','缺少可验证的视频流或时长'
        else:decision,reason='review','缺少原始视频文件预期大小，请重新确认主视频'
    return dict(decision=decision,reason=reason,number=number,seconds=duration,height=height,codec=codec)


if __name__=="__main__":
    with open(sys.argv[1],encoding="utf-8-sig") as f: req=json.load(f)
    print(json.dumps(inspect(req,Path(sys.argv[2]),Path(sys.argv[3]))))
