"""Offline subtitle trial for the openly licensed Sintel release and FLEURS references."""
import argparse
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from subtitle_translation import messages, translated
from subtitle_quality import timeline
from subtitle_translation import PROMPT

STAMP = re.compile(r"(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})")
ROOT = Path(r"D:\Applications\AVBD-AI")
FILM = Path(r"D:\MediaLibrary\Downloads\Completed\Sintel\Sintel.mp4")
LAB = Path(r"D:\AVBD-DownloaderLab\XunleiBridge\Library\AVBD Subtitle Evaluation")
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_srt(path):
    def seconds(text):
        h,m,s,ms=map(int, STAMP.fullmatch(text.strip()).groups())
        if m>=60 or s>=60:
            raise ValueError("Invalid SRT clock")
        return (h*3600+m*60+s)+ms/1000
    out=[]
    for block in re.split(r"\n\s*\n",path.read_text(encoding="utf-8-sig").strip()):
        idx,timing,*words=block.splitlines()
        a,b=timing.split("-->")
        out.append(dict(id=int(idx),start=seconds(a),end=seconds(b),text=" ".join(words)))
    return out


def stamp(sec):
    hrs,rem=divmod(round(sec*1000),3600000)
    mins,rem=divmod(rem,60000)
    s,milli=divmod(rem,1000)
    return f"{hrs:02}:{mins:02}:{s:02},{milli:03}"


def validate(rows,duration):
    timeline(rows,duration)


def write_new(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False,suffix=".tmp") as tmp:
        name=Path(tmp.name)
        try:
            tmp.write(data);tmp.flush();os.fsync(tmp.fileno())
        except BaseException:
            tmp.close();name.unlink();raise
    try:
        os.link(name,path)
    finally:
        name.unlink()


def json_bytes(data):
    return json.dumps(data,ensure_ascii=False,indent=1).encode()


def encode_srt(segments):
    return ("\n\n".join(f"{r['id']}\n{stamp(r['start'])} --> {stamp(r['end'])}\n{r['text']}" for r in segments)+"\n").encode("utf-8")


def choose_recognizer(reference):
    scores=[]
    sample_sets=[]
    for name in ("large-v3","turbo"):
        report=json.loads((reference/(name+"-asr.json")).read_text(encoding="utf8"))
        rows=report["records"]
        sample_sets.append([(r["file"],r.get("offset"),r["samples"],r["reference"]) for r in rows])
        japanese=[r for r in rows if r.get("language")=="ja" and r["refChars"]]
        english=[r for r in rows if r.get("language")=="en" and r["refChars"]]
        if len(japanese)<32 or not english:
            raise ValueError("Incomplete language comparison")
        if not all(r["bounds"] for r in rows) or any(r["segments"] for r in rows if not r["reference"].strip()):
            continue
        def cer(group):
            return sum(r["errors"] for r in group)/sum(r["refChars"] for r in group)
        scores.append(dict(model=name,japaneseCER=cer(japanese),englishCER=cer(english),
                           seconds=sum(r["seconds"] for r in rows)))
    if sample_sets[0]!=sample_sets[1] or not scores:
        raise ValueError("No comparable recognizer passed timing and silence checks")
    # Prefer speed only inside a one-percentage-point error band in both languages.
    best=min(scores,key=lambda r:(r["japaneseCER"],r["englishCER"]))
    comparable=[r for r in scores if r["japaneseCER"]<=best["japaneseCER"]+.01 and r["englishCER"]<=best["englishCER"]+.01]
    choice=min(comparable,key=lambda r:r["seconds"])["model"]
    return choice,scores


def request_translation(api, stats, rows, before, after, independent, repair):
    prompt = messages(rows, before, after, independent)
    payload = {"model": "local", "temperature": 0, "seed": 17, "max_tokens": 1300,
               "chat_template_kwargs": {"enable_thinking": False}, "messages": prompt}
    if repair:
        if len(rows) != 1:
            raise ValueError("Single-cue repair requires one target")
        source = rows[0]
        prompt = [
            {"role": "system", "content": "Translate the target Japanese subtitle into concise Simplified Chinese. "
             "Use the surrounding lines only for context. Render spoken interjections in Chinese. "
             "Use conventional Chinese names or transliterate them. Return one JSON object with only a text field."},
            {"role": "user", "content": json.dumps({
                "before": [r["text"] for r in before], "target": source["text"],
                "after": [r["text"] for r in after]}, ensure_ascii=False)}]
        schema = {"type": "object", "properties": {"text": {"type": "string"}},
                  "required": ["text"], "additionalProperties": False}
        payload.update(messages=prompt, response_format={"type": "json_object", "schema": schema})
    else:
        payload["response_format"] = {"type": "json_object"}
    answer = api("/v1/chat/completions", payload)
    stats["inputTokens"] += answer["usage"]["prompt_tokens"]
    stats["outputTokens"] += answer["usage"]["completion_tokens"]
    raw = answer["choices"][0]["message"]["content"]
    try:
        obj = json.loads(raw)
        if repair:
            result = [{"id": source["id"], "text": obj["text"]}]
        else:
            result = obj["rows"]
        return translated(rows, result)
    except (ValueError, KeyError, TypeError) as error:
        targets = [(r["id"], r["text"]) for r in rows]
        raise ValueError(f"{error}; targets={targets!r}; model reply={raw!r}") from error


@contextmanager
def translator(gate=None, *, structured_requests=False):
    from subtitle_availability import require_workbench
    gate=gate or require_workbench
    gate(ROOT)
    model=ROOT/"models/Qwen3-8B-Q4_K_M.gguf"
    if not model.is_file():raise FileNotFoundError(model)
    from subtitle_benchmark import gpu
    busy,base,free=gpu()
    if busy>35 or free<5500:raise RuntimeError("GPU busy; translation deferred")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0)); port=sock.getsockname()[1]
    secret=secrets.token_urlsafe(32)
    env=dict(os.environ,PATH=r"D:\bin"+os.pathsep+os.environ["PATH"],LLAMA_CACHE=str(ROOT/"tmp"))
    with tempfile.TemporaryDirectory(dir=ROOT/"tmp") as temp:
        key=Path(temp)/"local.key";key.write_text(secret,encoding="ascii")
        args=[str(ROOT/"llama/llama-server.exe"),"-m",str(model),"--host","127.0.0.1","--port",str(port),
              "--api-key-file",str(key),"--no-webui","--reasoning-budget","0","-ngl","99","-c","4096","-np","1","--no-warmup"]
        proc=subprocess.Popen(args,env=env,cwd=temp,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        stopped=threading.Event()
        stats={"baselineMiB":base,"peakUsedMiB":base,"inputTokens":0,"outputTokens":0}
        def sample():
            while not stopped.wait(1):
                try:
                    gate(ROOT)
                except (OSError,ValueError,RuntimeError,KeyError):
                    if proc.poll() is None:
                        proc.terminate()
                    return
                try: stats["peakUsedMiB"]=max(stats["peakUsedMiB"],gpu()[1])
                except (OSError,ValueError,subprocess.SubprocessError):return
        observer=threading.Thread(target=sample,daemon=True);observer.start()
        url=f"http://127.0.0.1:{port}"
        def api(endpoint,payload=None):
            request=urllib.request.Request(url+endpoint,data=json_bytes(payload) if payload else None,
                headers={"Content-Type":"application/json","Authorization":"Bearer "+secret})
            with LOCAL.open(request,timeout=75) as response:return json.load(response)
        try:
            deadline=time.monotonic()+90
            while time.monotonic()<deadline:
                if proc.poll() is not None:raise RuntimeError(f"Local model exited with {proc.returncode}")
                try:
                    if api("/health").get("status")=="ok":break
                except (OSError,urllib.error.URLError):pass
                time.sleep(.5)
            else:raise TimeoutError("Local model startup timeout")
            def translate(rows, before=(), after=(), independent=False, *, repair=False):
                gate(ROOT)
                return request_translation(api, stats, rows, before, after, independent, repair)

            def structured(prompt, data, schema):
                gate(ROOT)
                answer = api("/v1/chat/completions", {
                    "model": "local", "temperature": 0, "seed": 17, "max_tokens": 800,
                    "chat_template_kwargs": {"enable_thinking": False},
                    "response_format": {"type": "json_object", "schema": schema},
                    "messages": [{"role": "system", "content": prompt},
                                 {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
                })
                stats["inputTokens"] += answer["usage"]["prompt_tokens"]
                stats["outputTokens"] += answer["usage"]["completion_tokens"]
                return json.loads(answer["choices"][0]["message"]["content"])

            yield (structured if structured_requests else translate), stats
        finally:
            stopped.set()
            if proc.poll() is None:proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            observer.join(timeout=3)


def run():
    from subtitle_availability import require_workbench
    require_workbench(ROOT)
    target=LAB/"Sintel Evaluation.mp4"
    ffprobe=Path(r"D:\Applications\Emby\system\ffprobe.exe")
    info=json.loads(subprocess.check_output([str(ffprobe),"-v","error","-show_streams","-show_format","-of","json",str(FILM)]))
    duration=float(info["format"]["duration"])
    if any(s.get("codec_type")=="subtitle" and s.get("tags",{}).get("language","").lower() in ("chi","zho","zh","zh-cn","chs") for s in info["streams"]):
        raise RuntimeError("Existing Chinese subtitle stream, skipping generation")
    LAB.mkdir(parents=True,exist_ok=True)
    if not target.exists():os.link(FILM,target)
    if not os.path.samefile(FILM,target):raise ValueError("Version identity mismatch")
    # This experiment uses only the subtitle delivered in the verified Sintel torrent, adjacent to its video.
    human=FILM.with_suffix(".en.srt")
    rows=read_srt(human);validate(rows,duration)
    dest=target.with_suffix(".AI.zh-CN.srt")
    existing=[p for p in LAB.glob(target.stem+".*") if p.suffix.lower() in (".ass",".srt",".ssa",".vtt")]
    if existing:
        print("Existing subtitle; no model loaded and nothing overwritten.");return
    start=time.monotonic()
    checkpoint=ROOT/"reference/translation-progress.json"
    identity=hashlib.sha256(human.read_bytes()+PROMPT.encode()).hexdigest()
    completed=[]
    if checkpoint.is_file():
        state=json.loads(checkpoint.read_text(encoding="utf8"))
        if state["referenceSha256"]==identity:completed=state["rows"]
    choice,comparison=choose_recognizer(ROOT/"reference")
    with translator() as (translate,stats):
        from subtitle_cloud_trial import comparison_rows
        public_rows=comparison_rows()
        tick=time.monotonic()
        public_result=translate(public_rows,independent=True)
        public_report=dict(rows=public_result,seconds=time.monotonic()-tick,statistics=dict(stats))
        (ROOT/"reference/local-public-comparison.json").write_bytes(json_bytes(public_report))
        ja=json.loads((ROOT/"reference"/(choice+"-asr.json")).read_text(encoding="utf8"))
        jp=[]
        for rec in ja["records"]:
            if rec.get("language")!="ja" or not rec["segments"]:continue
            if not rec.get("bounds"):raise ValueError("ASR timing requires review before translation")
            validate(rec["segments"],rec["duration"])
            segments=translate(rec["segments"])
            validate(segments,rec["duration"])
            jp.append(dict(file=rec["file"],segments=segments))
            output=ROOT/"reference"/(Path(rec["file"]).stem+".AI.zh-CN.srt")
            data=encode_srt(segments)
            if not output.exists():write_new(output,data)
            elif output.read_bytes()!=data:raise ValueError("Conflicting existing trial subtitle")
        for i in range(len(completed),len(rows),7):
            completed.extend(translate(rows[i:i+7],rows[max(0,i-2):i],rows[i+7:i+9]))
            temp=checkpoint.with_suffix(".tmp")
            temp.write_bytes(json_bytes({"referenceSha256":identity,"rows":completed}));os.replace(temp,checkpoint)
    validate(completed,duration)
    if [r["id"] for r in rows]!=[r["id"] for r in completed]:raise ValueError("Missing or duplicated lines")
    write_new(dest,encode_srt(completed))
    report=dict(model="Qwen3-8B Q4_K_M",sourceSha256=identity,duration=duration,lines=len(rows),seconds=time.monotonic()-start,
                japanese=jp,recognizer=choice,comparison=comparison,statistics=stats,subtitle=str(dest),provenance="existing matched human English / AI simplified Chinese")
    (ROOT/"reference/translation-result.json").write_bytes(json_bytes(report))
    print("Published isolated subtitle; verified lines:",len(rows))


def asr_playback_trial():
    reference=ROOT/"reference"
    result=json.loads((reference/"large-v3-continuous.json").read_text(encoding="utf8"))
    target=LAB/"Sintel Evaluation.mp4"
    if not os.path.samefile(FILM,target) or not result["bounds"]:
        raise ValueError("Test media identity or ASR timeline not verified")
    dest=target.with_suffix(".AI.zh-CN.srt")
    for candidate in target.parent.glob(target.stem+".*"):
        if candidate!=dest and candidate.suffix.lower() in {".srt",".ass",".ssa",".vtt",".sub",".sup"}:
            raise FileExistsError("Existing lab subtitle requires matching before AI publication")
    receipt=reference/"asr-translation-playback-trial.json"
    rows=result["segments"]
    duration=float(subprocess.check_output([r"D:\Applications\Emby\system\ffprobe.exe","-v","error",
        "-select_streams","v:0","-show_entries","stream=duration","-of","default=nw=1:nk=1",str(target)]))
    validate(rows,duration)
    def alignment(data):
        return [(r["id"],r["start"],r["end"]) for r in data]
    if receipt.exists():
        records=json.loads(receipt.read_text(encoding="utf-8-sig"))
        translated=records["segments"]
        source_hash=hashlib.sha256(json_bytes(rows)).hexdigest()
        if alignment(translated)!=alignment(rows) or Path(records["subtitle"])!=dest:
            raise ValueError("Existing trial receipt differs from this recognition")
        if records.get("sourceHash")!=source_hash:
            if "sourceHash" not in records and dest.is_file() and dest.read_bytes()==encode_srt(translated):
                validate(translated,duration)
                print("Verified existing legacy playback artifact; no new quality result.")
                return
            raise ValueError("Unverified recognition source")
    else:
        if dest.exists():raise FileExistsError("Unattributed subtitle already exists")
        translated=[]
        source_hash=hashlib.sha256(json_bytes(rows)).hexdigest()
        signature=hashlib.sha256(json_bytes([rows,PROMPT,"Qwen3-8B",6])).hexdigest()
        checkpoint=reference/("translation-"+signature+".json")
        if checkpoint.exists():
            translated=json.loads(checkpoint.read_text(encoding="utf8"))
            validate(translated,duration)
            if alignment(translated)!=alignment(rows[:len(translated)]):
                raise ValueError("Checkpoint cue correspondence failed")
        with translator() as (translate,stats):
            for i in range(len(translated),len(rows),6):
                translated.extend(translate(rows[i:i+6],rows[max(0,i-2):i],rows[i+6:i+8]))
                validate(translated,duration)
                with tempfile.NamedTemporaryFile(dir=reference,delete=False) as tmp:
                    tmp.write(json_bytes(translated))
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name,checkpoint)
        validate(translated,duration)
        records=dict(model="Whisper large-v3 / Qwen3-8B Q4_K_M",quality="incomplete; isolated playback only",
                     segments=translated,sourceHash=source_hash,statistics=stats,subtitle=str(dest))
        write_new(receipt,json_bytes(records))
    validate(translated,duration)
    data=encode_srt(translated)
    if not dest.exists():write_new(dest,data)
    if dest.read_bytes()!=data:raise ValueError("Existing subtitle differs; preserved")
    print("Validated isolated ASR playback trial:",len(translated),"segments")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--asr-playback",action="store_true")
    if parser.parse_args().asr_playback:asr_playback_trial()
    else:run()
