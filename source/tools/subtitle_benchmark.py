"""Offline ASR evaluation. Inputs and output files stay in the D-drive experiment."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
import wave
import ctypes
from ctypes import wintypes
from pathlib import Path


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC",text).casefold() if c.isalnum())


def distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        previous=row;row=[i]
        for j,y in enumerate(b,1):
            row.append(min(previous[j]+1,row[-1]+1,previous[j-1]+(x!=y)))
    return row[-1]


def gpu():
    result=subprocess.check_output(["nvidia-smi","--query-gpu=utilization.gpu,memory.used,memory.free",
                                    "--format=csv,noheader,nounits"],text=True)
    return tuple(map(int,result.strip().splitlines()[0].split(",")))


def working_set_mib():
    class Counters(ctypes.Structure):
        _fields_=[("cb",wintypes.DWORD),("faults",wintypes.DWORD)]+[(name,ctypes.c_size_t) for name in
                  ("peak","current","p1","p2","p3","p4","p5","p6")]
    data=Counters();data.cb=ctypes.sizeof(data)
    if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1),ctypes.byref(data),data.cb):
        return data.current/1048576
    return 0


def checked_timeline(lines,duration):
    end=0.0
    for idx,line in enumerate(lines):
        finish=line["end"]
        if idx==len(lines)-1 and duration<finish<=duration+.001:
            finish=duration  # At most the precision of an SRT millisecond.
        if not end<=line["start"]<finish<=duration:return False
        line["end"]=end=finish
    return True


def run(root, model_name):
    from subtitle_availability import require_workbench
    require_workbench(root)
    # CUDA runtime wheels and the already installed toolkit use different layouts.
    dlls=[]
    for p in [Path(r"D:\bin"), *list((root/"venv/Lib/site-packages/nvidia").glob("*/bin"))]:
        if p.is_dir():
            dlls.append(os.add_dll_directory(str(p)))
            os.environ["PATH"]=str(p)+os.pathsep+os.environ["PATH"]
    from faster_whisper import WhisperModel
    start=time.monotonic()
    util,_,free=gpu()
    if util>35 or free<5500:raise RuntimeError("GPU busy or insufficient free VRAM")
    samples=[];stop=threading.Event()
    def monitor():
        while not stop.is_set():
            try:samples.append((*gpu()[:2],working_set_mib()))
            except (ValueError,OSError,subprocess.SubprocessError):pass
            stop.wait(1)
    threading.Thread(target=monitor,daemon=True).start()
    model=WhisperModel(str(root/"models"/model_name),device="cuda",compute_type="int8_float16",
                       local_files_only=True)
    folder=root/"reference";items=json.loads((folder/"ja-expanded.json").read_text(encoding="utf-8"))
    for f in ("silence.wav","room-noise.wav"):
        p=folder/f
        if not p.exists():
            import random, array
            rng=random.Random(127)
            sound=array.array("h",(rng.randrange(-130,131) if f.startswith("room") else 0 for _ in range(16000*5)))
            with wave.open(str(p),"wb") as w:
                w.setparams((1,2,16000,0,"NONE","not compressed")); w.writeframes(sound.tobytes())
        items.append({"file":f,"text":""})
    film=Path(r"D:\MediaLibrary\Downloads\Completed\Sintel\Sintel.mp4")
    if film.is_file():
        from subtitle_trial import read_srt
        refs=read_srt(film.with_suffix(".en.srt"))
        for start_at,stop_at in [(0,15),(105,126),(105,127),(300,345),(515,568),(0,888)]:
            selected=[r for r in refs if start_at<r["end"] and r["start"]<stop_at]
            items.append({"file":film.name,"path":str(film),"offset":start_at,"length":stop_at-start_at,
                          "language":"en","text":" ".join(r["text"] for r in selected),"referenceSegments":selected})
    checkpoint=folder/(model_name+"-asr-progress.json")
    model_file=root/"models"/model_name/"model.bin"
    evaluation=hashlib.sha256(json.dumps([items,model_file.stat().st_size,model_file.stat().st_mtime_ns,
        "v2-word-alignment-int8_float16-vad-beam5"],ensure_ascii=False).encode("utf8")).hexdigest()
    records=[]
    prior_seconds=0
    prior_peak=0
    if checkpoint.exists():
        previous=json.loads(checkpoint.read_text(encoding="utf8"))
        if previous.get("evaluation")==evaluation:
            records=previous["records"]
            prior_seconds=previous["elapsed"]
            prior_peak=previous["peak"]
    try:
        for r in items[len(records):]:
            require_workbench(root)
            before=time.monotonic();cpu=time.process_time()
            import numpy as np
            clip=["-ss",str(r["offset"]),"-t",str(r["length"])] if "offset" in r else []
            pcm=subprocess.run([r"D:\Applications\Emby\system\ffmpeg.exe","-nostdin","-v","error",*clip,
                "-i", r.get("path",str(folder/r["file"])),"-vn","-ac","1","-ar","16000","-f","f32le","pipe:1"],
                capture_output=True,check=True,timeout=90).stdout
            audio=np.frombuffer(pcm,dtype="<f4").copy();duration=len(audio)/16000
            def transcribe(vad):
                waves,info=model.transcribe(audio,language=r.get("language","ja"),vad_filter=vad,
                                            word_timestamps=True,condition_on_previous_text=False,beam_size=5)
                segments=[]
                last_check=time.monotonic()
                for i,s in enumerate(waves,1):
                    if time.monotonic()-last_check>8:
                        require_workbench(root)
                        last_check=time.monotonic()
                    segments.append(dict(id=i,start=s.start,end=s.end,text=s.text))
                return segments,info
            lines,info=transcribe(True)
            original_bounds=[(s["start"],s["end"]) for s in lines]
            retried=not checked_timeline(lines,duration)
            if retried:
                require_workbench(root)
                lines,info=transcribe(False)
            valid=checked_timeline(lines,duration)
            ref=normalized(r["text"]);hyp=normalized("".join(s["text"] for s in lines))
            records.append(dict(file=r["file"],duration=info.duration,seconds=time.monotonic()-before,
                cpuSeconds=time.process_time()-cpu,refChars=len(ref),errors=distance(ref,hyp),segments=lines,
                reference=r["text"],language=r.get("language","ja"),offset=r.get("offset"),referenceSegments=r.get("referenceSegments"),
                bounds=valid,originalBounds=original_bounds,alignmentRetry=retried,samples=len(audio)))
            current=dict(evaluation=evaluation,records=records,elapsed=prior_seconds+time.monotonic()-start,
                         peak=max([prior_peak]+[s[1] for s in samples]))
            tmp=checkpoint.with_suffix(".tmp")
            tmp.write_text(json.dumps(current,ensure_ascii=False),encoding="utf8");os.replace(tmp,checkpoint)
    finally:
        stop.set()
    report=dict(model=model_name,totalSeconds=prior_seconds+time.monotonic()-start,peakUsedMiB=max([prior_peak]+[s[1] for s in samples]),
                peakGpuPercent=max((s[0] for s in samples),default=None),peakProcessMemoryMiB=max((s[2] for s in samples),default=None),
                evaluation=evaluation,records=records)
    out=root/"reference"/(model_name+"-asr.json")
    tmp=out.with_suffix(".tmp");tmp.write_text(json.dumps(report,ensure_ascii=False),encoding="utf8");os.replace(tmp,out)
    print(model_name,"finished",len(records))


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root",type=Path);p.add_argument("model",choices=["turbo","large-v3"])
    a=p.parse_args();run(a.root,a.model)
