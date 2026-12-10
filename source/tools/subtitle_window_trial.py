"""Independent windowed ASR trial. Writes only to the subtitle experiment.

Example: subtitle_window_trial.py clip.mp4 --language ja --model turbo --vad
Run again with identical arguments to resume. Each configuration has its own queue.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path

from subtitle_availability import require_workbench
from subtitle_benchmark import gpu
from subtitle_second_pass import experiment_lock
from subtitle_trial import ROOT
from subtitle_quality import timeline

FF = Path(r"D:\Applications\Emby\system")
STEP = 20


def export(db,duration):
    segments=[]
    review=[]
    for offset, result in db.execute("SELECT offset,result FROM windows ORDER BY offset"):
        if result is None:
            raise ValueError(f"Missing window {offset}")
        for rec in json.loads(result):
            words=rec["words"]
            if rec["review"]:
                review.append(dict(offset=offset,**rec))
                continue
            start,end=words[0]["start"],words[-1]["end"]
            text="".join(w["text"] for w in words).strip()
            if not text or (segments and start<segments[-1]["end"]):
                review.append(dict(offset=offset,**rec))
                continue
            segments.append(dict(id=len(segments)+1,start=start,end=end,text=text))
    if segments:
        timeline(segments,duration)
    return dict(segments=segments,review=review,uncertain=[[r["start"],r["end"]] for r in review],
                duration=duration,windows=db.execute("SELECT count(*) FROM windows").fetchone()[0])


def drain(db, offsets, process, gate):
    db.execute("CREATE TABLE IF NOT EXISTS windows (offset INTEGER PRIMARY KEY, result TEXT, failures INTEGER DEFAULT 0)")
    with db:
        db.executemany("INSERT OR IGNORE INTO windows(offset) VALUES (?)", ((i,) for i in offsets))
    while True:
        job = db.execute("SELECT offset FROM windows WHERE result IS NULL AND failures < 3 ORDER BY failures,offset LIMIT 1").fetchone()
        if not job:
            break
        gate()
        try:
            result = process(job[0])
        except (OSError, subprocess.CalledProcessError) as exc:
            with db:
                db.execute("UPDATE windows SET failures=failures+1 WHERE offset=?", job)
            print("Window I/O failed", job[0], type(exc).__name__)
            continue
        with db:
            db.execute("UPDATE windows SET result=? WHERE offset=?", (json.dumps(result,ensure_ascii=False),job[0]))
    if db.execute("SELECT COUNT(*) FROM windows WHERE result IS NULL").fetchone()[0]:
        raise RuntimeError("Window retries exhausted. Inspect input before rerunning.")


def run(args):
    require_workbench(ROOT)
    busy, _, free = gpu()
    if busy > 35 or free < 5500:
        raise RuntimeError("GPU busy")
    source = args.video.resolve(strict=True)
    info = json.loads(subprocess.check_output([str(FF/"ffprobe.exe"),"-v","error","-show_streams","-show_format","-of","json",str(source)]))
    streams = [s for s in info["streams"] if s["codec_type"]=="audio"]
    stream = streams[args.track]
    if args.mix=="center" and stream.get("channel_layout","") not in {"5.1","5.1(side)","7.1","3.0"}:
        raise ValueError("No verified discrete centre channel")
    duration = float(info["format"]["duration"])
    stat = source.stat()
    signature = [2,str(source),stat.st_ino,stat.st_size,stat.st_mtime_ns,args.language,args.model,args.track,args.mix,args.vad,STEP]
    trial = ROOT/"reference"/"window-trials"/hashlib.sha256(json.dumps(signature).encode()).hexdigest()
    trial.mkdir(parents=True,exist_ok=True)
    (trial/"input.json").write_text(json.dumps(signature,ensure_ascii=False),"utf8")
    bins=[p for p in [Path(r"D:\bin"),*(ROOT/"venv/Lib/site-packages/nvidia").glob("*/bin")] if p.is_dir()]
    handles=[os.add_dll_directory(str(p)) for p in bins]
    os.environ["PATH"]=os.pathsep.join([*(str(p) for p in bins),os.environ["PATH"]])
    import numpy as np
    from faster_whisper import WhisperModel
    model=None

    def process(offset):
        nonlocal model
        left=max(0,offset-3)
        end=min(duration,offset+STEP+3)
        cmd=[str(FF/"ffmpeg.exe"),"-nostdin","-v","error","-threads","1","-ss",str(left),"-i",str(source),
             "-t",str(end-left),"-map",f"0:{stream['index']}","-filter_threads","1"]
        if args.mix=="center":
            cmd.extend(["-af","pan=mono|c0=FC"])
        raw=subprocess.check_output(cmd+["-ac","1","-ar","16000","-f","f32le","pipe:1"],timeout=45)
        require_workbench(ROOT)
        if model is None:
            model=WhisperModel(str(ROOT/"models"/args.model),device="cuda",compute_type="int8_float16",cpu_threads=2,local_files_only=True)
        segments,_=model.transcribe(np.frombuffer(raw,dtype="<f4"),language=args.language,beam_size=3,
                    condition_on_previous_text=False,temperature=0,word_timestamps=True,vad_filter=args.vad)
        records=[]
        for s in segments:
            require_workbench(ROOT)
            retained=[]
            for w in s.words or []:
                start,end=left+w.start,left+w.end
                if offset <= (start+end)/2 < offset+STEP and start<end<=duration:
                    retained.append(dict(start=start,end=end,text=w.word,p=w.probability))
            records.append(dict(start=left+s.start,end=left+s.end,text=s.text,words=retained,
                                logp=s.avg_logprob,silence=s.no_speech_prob,
                                review=not retained or s.avg_logprob < -1 or s.no_speech_prob > .65
                                or any(w["p"] < .6 for w in retained)))
        return records

    import math
    with sqlite3.connect(trial/"queue.sqlite") as db:
        drain(db,range(0,math.ceil(duration),STEP),process,lambda:require_workbench(ROOT))
        report=export(db,duration)
        temporary=trial/"recognition.tmp"
        temporary.write_text(json.dumps(report,ensure_ascii=False),"utf8")
        temporary.replace(trial/"recognition.json")
    print("Completed window evidence:",trial)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("video",type=Path)
    cli.add_argument("--language",choices=["ja","en"],default="ja")
    cli.add_argument("--model",choices=["turbo","large-v3"],default="large-v3")
    cli.add_argument("--track",type=int,choices=range(32),default=0)
    cli.add_argument("--mix",choices=["mono","center"],default="mono")
    cli.add_argument("--vad",action="store_true")
    options=cli.parse_args()
    require_workbench(ROOT)
    with experiment_lock():
        run(options)
