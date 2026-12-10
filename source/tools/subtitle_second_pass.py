"""Blind second pass over the licensed Sintel film; never writes to a media library."""
import argparse
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from difflib import SequenceMatcher
from pathlib import Path

from subtitle_availability import require_workbench
from subtitle_quality import audit
from subtitle_benchmark import gpu, normalized
from subtitle_trial import FILM, ROOT, read_srt, translator, validate

LAB = ROOT / "reference" / "second-pass"
TRACKS = {"large-v3": "pan=mono|c0=FC", "turbo": "pan=mono|c0=0.50*FC+0.25*FL+0.25*FR"}
STEP = 15


def save(file, data):
    with tempfile.NamedTemporaryFile("w", dir=LAB, encoding="utf8", delete=False) as stream:
        json.dump(data, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, file)


def load(file):
    return json.loads(file.read_text(encoding="utf8"))


def idle_start():
    require_workbench(ROOT)
    busy, _, free = gpu()
    if busy > 35 or free < 5500:
        raise RuntimeError("GPU in use, experiment deferred")
    # Below-normal Windows process priority is inherited by the FFmpeg children.
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)


def recognize(name):
    idle_start()
    import numpy as np
    bins=[Path(r"D:\bin"),*(ROOT/"venv/Lib/site-packages/nvidia").glob("*/bin")]
    handles=[os.add_dll_directory(str(p)) for p in bins if p.is_dir()]
    os.environ["PATH"]=os.pathsep.join([*(str(p) for p in bins),os.environ["PATH"]])
    from faster_whisper import WhisperModel
    duration=float(subprocess.check_output([r"D:\Applications\Emby\system\ffprobe.exe","-v","error",
        "-select_streams","v:0","-show_entries","stream=duration","-of","csv=p=0",str(FILM)]))
    st=FILM.stat()
    identity=[st.st_ino,st.st_size,st.st_mtime_ns,TRACKS[name],STEP,2]
    LAB.mkdir(exist_ok=True)
    file=LAB/(name+".json")
    data=load(file) if file.exists() else dict(identity=identity,windows={},duration=duration)
    if data["identity"]!=identity:
        raise ValueError("Existing experiment differs from current input")
    model=None
    for i in range(0,int(duration+0.999),STEP):
        if str(i) in data["windows"]:continue
        require_workbench(ROOT)
        if model is None:
            model=WhisperModel(str(ROOT/"models"/name),device="cuda",compute_type="int8_float16",cpu_threads=2,local_files_only=True)
        a=max(0,i-3); b=min(duration,i+STEP+3)
        raw=subprocess.check_output([r"D:\Applications\Emby\system\ffmpeg.exe","-v","error","-nostdin","-threads","1",
            "-ss",str(a),"-i",str(FILM),"-t",str(b-a),"-map","0:a:0","-af",TRACKS[name],"-ar","16000","-f","f32le","pipe:1"])
        audio=np.frombuffer(raw,dtype="<f4")
        output,_=model.transcribe(audio,language="en",beam_size=3,temperature=0,condition_on_previous_text=False,
                                  word_timestamps=True,vad_filter=False)
        detected=[]
        for s in output:
            for w in s.words or []:
                start=a+w.start;end=a+w.end
                if i <= (start+end)/2 < i+STEP and start < end <= duration:
                    detected.append(dict(start=start,end=end,text=w.word.strip(),p=w.probability,logp=s.avg_logprob,
                                         silence=s.no_speech_prob))
        data["windows"][str(i)]=detected
        save(file,data)
    require_workbench(ROOT)
    print(name,len(data["windows"]),"windows")


def words(name):
    data=load(LAB/(name+".json"))
    offsets = range(0,int(data["duration"]+.999),STEP)
    if set(data["windows"]) != {str(i) for i in offsets}:
        raise ValueError("Partial pass; resume before evaluation")
    return [w for i in offsets for w in data["windows"][str(i)]]


def agrees(w, other):
    token=normalized(w["text"])
    return bool(token) and token==normalized(other["text"]) and abs(w["start"]-other["start"])<.8


def evaluate():
    # No references are used to choose candidate words. Only previously uncovered gaps are supplemented.
    prior=load(ROOT/"reference/large-v3-continuous.json")["segments"]
    main=words("large-v3"); corroboration=words("turbo")
    groups=[]
    for w in main:
        if w["p"]<.60 or w["logp"]<-.9 or w["silence"]>.65:continue
        if any(w["start"] < s["end"]+.15 and s["start"]-.15 < w["end"] for s in prior):continue
        if not any(agrees(w,t) and t["p"]>=.55 and t["logp"]>=-.9 and t["silence"]<=.65 for t in corroboration):continue
        if not groups or w["start"]-groups[-1][-1]["end"]>.65:groups.append([])
        groups[-1].append(w)
    extra=[dict(start=g[0]["start"],end=g[-1]["end"],text=" ".join(w["text"] for w in g)) for g in groups]
    candidates=sorted(prior+extra,key=lambda s:s["start"])
    for i,s in enumerate(candidates,1):s["id"]=i
    validate(candidates,888.0)
    reference=read_srt(FILM.with_suffix(".en.srt"))
    def score(segments):
        hits=timed=aligned=0
        for r in reference:
            nearby=[s for s in segments if r["start"]<s["end"] and s["start"]<r["end"]]
            timed+=bool(nearby)
            # Allow a neighbouring line to spill across a reference boundary.
            ref=normalized(r["text"]); hyp=normalized(" ".join(s["text"] for s in nearby))
            hits+=bool(ref and sum(m.size for m in SequenceMatcher(None,ref,hyp,autojunk=False).get_matching_blocks())/len(ref)>=.70)
            supported=[s for s in nearby if min(s["end"],r["end"])-max(s["start"],r["start"])>=.25]
            text=normalized(" ".join(s["text"] for s in supported))
            aligned+=bool(ref and sum(m.size for m in SequenceMatcher(None,ref,text,autojunk=False).get_matching_blocks())/len(ref)>=.70)
        outside=[s for s in segments if not any(r["start"]<s["end"] and s["start"]<r["end"] for r in reference)]
        return dict(reference=len(reference),timeOverlap=timed,textCoverage70=hits,alignedText70=aligned,outsideReference=outside)
    # A partial cue can hide missing words. Keep disputed words for listening;
    # never splice them into an accepted subtitle using word probability alone.
    review=[]
    for w in main:
        nearby=[s for s in prior if w["start"] < s["end"]+.15 and s["start"]-.15 < w["end"]]
        token=normalized(w["text"])
        if not token:
            continue
        retained=any(token in [normalized(t) for t in s["text"].split()] for s in nearby)
        if retained or any(w in group for group in groups):
            continue
        review.append(dict(word=w, overlappingCueIds=[s["id"] for s in nearby],
                           corroborated=any(agrees(w,t) for t in corroboration)))
    rejected=load(ROOT/"reference/large-v3-continuous.json").get("uncertain",[])
    result=dict(before=score(prior),after=score(candidates),added=extra,segments=candidates,
                strictBefore=audit(reference,prior,rejected), strictAfter=audit(reference,candidates,rejected),
                wordReview=review)
    save(LAB/"evaluation.json",result)
    print(json.dumps({k:result[k] for k in ("before","after","added")},ensure_ascii=False))


def translate_reference():
    # Separate translation error from ASR omissions using the authorized, complete human English reference.
    rows=read_srt(FILM.with_suffix(".en.srt"));dest=LAB/"translation-reference.json"
    from subtitle_translation import PROMPT
    signature=hashlib.sha256(FILM.with_suffix(".en.srt").read_bytes()+PROMPT.encode()).hexdigest()
    dest=LAB/("translation-reference-"+signature[:16]+".json")
    state=load(dest) if dest.exists() else dict(source=signature,rows=[])
    if state["source"]!=signature:raise ValueError("Reference changed")
    if len(state["rows"])==len(rows):return
    idle_start()
    with translator(gate=require_workbench) as (translate,stats):
        for i in range(len(state["rows"]),len(rows),6):
            state["rows"].extend(translate(rows[i:i+6], rows[max(0,i-2):i], rows[i+6:i+8]))
            validate(state["rows"],888.0)
            save(dest,state)
    print("Reference translation",len(state["rows"]))


@contextmanager
def experiment_lock():
    import msvcrt
    with (ROOT/"experiment.lock").open("a+b") as handle:
        handle.seek(0)
        msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)


if __name__=="__main__":
    action=argparse.ArgumentParser()
    action.add_argument("action",choices=[*TRACKS,"evaluate","translate"])
    choice=action.parse_args().action
    with experiment_lock():
        if choice=="evaluate":evaluate()
        elif choice=="translate":translate_reference()
        else:recognize(choice)
