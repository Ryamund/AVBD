"""One local CSJ session. Only the two official MP3 files are read from the fixture directory."""
import argparse
import gc
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from csj_review import pieces, translate_one, checked_srt, wrap
from subtitle_availability import require_game_idle
from subtitle_benchmark import gpu, normalized
from subtitle_trial import ROOT, encode_srt, translator, validate

LAB = Path(__file__).resolve().parents[1] / "SubtitleLab" / "CSJ"
FF = Path(r"D:\Applications\Emby\system")


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")


def supplement(primary, alternate, corroboration):
    result = list(primary)
    for cue in alternate:
        text = normalized(cue["text"])
        if not text or cue["logp"] < -.9 or cue["silence"] > .65:
            continue
        if any(cue["start"] < r["end"] and r["start"] < cue["end"] for r in result):
            continue
        if any(text == normalized(r["text"]) and abs(cue["start"]-r["start"]) < .8
               and r["logp"] >= -.9 and r["silence"] <= .65 for r in corroboration):
            result.append(cue)
    return sorted(result, key=lambda r:r["start"])


def recognize(dest, baseline):
    bins = [p for p in [Path(r"D:\bin"), *(ROOT/"venv/Lib/site-packages/nvidia").glob("*/bin")] if p.is_dir()]
    handles = [os.add_dll_directory(str(p)) for p in bins]
    os.environ["PATH"] = os.pathsep.join([*(str(p) for p in bins),os.environ["PATH"]])
    from faster_whisper import WhisperModel
    import numpy as np
    clips = {}
    for name in ("task-smp","interview_aps-smp"):
        path = LAB/(name+".mp3")
        pcm = subprocess.check_output([
            str(FF / "ffmpeg.exe"), "-nostdin", "-v", "error", "-i", str(path),
            "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1",
        ])
        if not pcm:
            raise ValueError(f"No audio decoded from {path}")
        clips[name] = np.frombuffer(pcm, dtype="<f4").copy()
    runs = {}
    metrics = {"gpuBaselineMiB":baseline,"asr":[],"audioSeconds":{k:len(v)/16000 for k,v in clips.items()}}
    for name in ("large-v3","turbo"):
        require_game_idle(ROOT)
        t = time.monotonic()
        model = WhisperModel(str(ROOT/"models"/name),device="cuda",compute_type="int8_float16",cpu_threads=2,local_files_only=True)
        metrics[name+"LoadSeconds"] = time.monotonic()-t
        for clip,audio in clips.items():
            for vad in (True,False):
                require_game_idle(ROOT)
                t = time.monotonic()
                peak = [gpu()[1]]
                stop = threading.Event()
                def monitor():
                    while not stop.wait(.5):
                        try: peak[0] = max(peak[0],gpu()[1])
                        except (OSError,ValueError,subprocess.SubprocessError): return
                watcher = threading.Thread(target=monitor,daemon=True)
                watcher.start()
                rows = []
                try:
                    stream,_ = model.transcribe(audio,language="ja",temperature=0,beam_size=3,
                        word_timestamps=True,condition_on_previous_text=False,vad_filter=vad,
                        vad_parameters={"threshold":.27,"min_speech_duration_ms":120,"min_silence_duration_ms":650,"speech_pad_ms":400})
                    for s in stream:
                        require_game_idle(ROOT)
                        if s.text.strip():
                            rows.append(dict(text=s.text.strip(),start=s.words[0].start if s.words else s.start,
                                end=s.words[-1].end if s.words else s.end,logp=s.avg_logprob,silence=s.no_speech_prob))
                finally:
                    stop.set()
                    watcher.join()
                elapsed = time.monotonic()-t
                runs[name,clip,vad] = rows
                label = f"{clip}-{name}-vad{int(vad)}"
                save(dest/(label+".json"),rows)
                metrics["asr"].append(dict(run=label,seconds=elapsed,sampledGpuTotalPeakMiB=peak[0]))
                save(dest/"metrics.json",metrics)
                print(label,round(elapsed,2),"seconds",flush=True)
        del model
        gc.collect()
    metrics["afterWhisperMiB"] = gpu()[1]
    return runs, metrics


def run(asr_dir=None, name_confirmed=False):
    require_game_idle(ROOT)
    busy, baseline, free = gpu()
    if busy > 35 or free < 5500:
        raise RuntimeError("GPU busy")
    dest = LAB / ("CSJ-review-" + uuid.uuid4().hex[:12])
    dest.mkdir()
    print("Output:",dest,flush=True)
    save(dest/"review-status.json", {"status":"incomplete","emby":"unverified"})
    if asr_dir is None:
        runs, metrics = recognize(dest, baseline)
    else:
        previous = json.loads((asr_dir / "metrics.json").read_text("utf8"))
        metrics = {key:previous[key] for key in ("asr", "audioSeconds")}
        runs = {}
        for clip in ("task-smp", "interview_aps-smp"):
            expected = previous.get("sourceSha256", {}).get(clip)
            if expected and hashlib.sha256((LAB/(clip+".mp3")).read_bytes()).hexdigest() != expected:
                raise ValueError("Audio differs from saved ASR input: "+clip)
            for model in ("large-v3", "turbo"):
                for vad in (True, False):
                    filename = f"{clip}-{model}-vad{int(vad)}.json"
                    rows = json.loads((asr_dir / filename).read_text("utf8"))
                    runs[model, clip, vad] = rows
                    save(dest / filename, rows)
        metrics["asrDirectory"] = str(asr_dir.resolve())
        print("Reused 8 ASR runs:", asr_dir, flush=True)
    issues = []
    with translator(gate=require_game_idle, structured_requests=True) as (request, stats):
        for clip, duration in metrics["audioSeconds"].items():
            original = [dict(r,id=i) for i,r in enumerate(runs["large-v3",clip,True],1)]
            source = pieces(clip, original, LAB/(clip+".txt"), name_confirmed)
            save(dest/(clip+"-ja-source.json"), source)
            scene = ("Two people comparing a list of names with photos, reading from the top."
                     if clip == "task-smp" else "A linguistics interview about speech and language.")
            rows, audit = [], []
            for i, r in enumerate(source):
                limit = source[i+1]["start"] if i+1<len(source) else duration
                end = min(limit, duration, max(r["end"], min(r["end"]+.85, r["start"]+1.4)))
                event = {"id": r["id"], "parent": r["parent"], "source": r["text"], "attempts": []}
                audit.append(event)
                try:
                    if clip == "task-smp" and r["parent"] == 16 and not name_confirmed:
                        raise ValueError("ASR name question requires listening confirmation")
                    value = translate_one(request, r, {
                        "scene": scene, "previous": source[i-1]["text"] if i else "",
                        "next": source[i+1]["text"] if i+1<len(source) else "",
                    }, end-r["start"], event["attempts"])
                    rows.append(dict(id=r["id"], start=r["start"], end=end,
                                     source=r["text"], text=wrap(value)))
                except ValueError as error:
                    event["failure"] = str(error)
                    issues.append({"clip": clip, "parent": r["parent"], "id": r["id"], "reason": str(error)})
                    marker = "〔人名待核听〕" if clip == "task-smp" and r["parent"] == 16 else "〔待复核〕"
                    rows.append(dict(id=r["id"], start=r["start"], end=end,
                                     source=r["text"], text=marker))
                save(dest/(clip+"-translation-audit.json"), audit)
            if len(rows) != len(source):
                print("Review failed:", clip, flush=True)
                continue
            sub = checked_srt(dest, clip, rows, duration)
            require_game_idle(ROOT)
            style = "FontName=Microsoft YaHei,FontSize=16,MarginL=18,MarginR=18,MarginV=22,Outline=1"
            video = clip+".review.mp4"
            subprocess.run([str(FF/"ffmpeg.exe"),"-v","error","-nostdin","-n","-filter_threads","1",
                "-f","lavfi","-i","color=c=black:s=800x320:r=25","-i",str(LAB/(clip+".mp3")),
                "-map","0:v","-map","1:a","-vf","subtitles="+sub.name+":force_style='"+style+"'",
                "-t",str(duration),"-c:v","libx264","-threads","1","-preset","veryfast","-pix_fmt","yuv420p",
                "-c:a","aac","-movflags","+faststart",video],cwd=dest,check=True)
            # Inspect the actual encoded pixels at the midpoint of every displayed cue.
            for r in rows:
                require_game_idle(ROOT)
                frame = subprocess.check_output([str(FF/"ffmpeg.exe"),"-v","error","-ss",
                    str((r["start"]+r["end"])/2),"-i",video,"-frames:v","1","-f","rawvideo",
                    "-pix_fmt","gray","pipe:1"],cwd=dest)
                lit = [j for j,v in enumerate(frame) if v>65]
                if len(frame)!=800*320 or not lit or any(
                        j%800<10 or j%800>=790 or j//800<8 or j//800>=312 for j in lit):
                    issues.append({"clip":clip,"id":r["id"],"reason":"Encoded glyph bounds failed"})
            print("Rendered for playback review:",clip,flush=True)
        metrics["qwen"] = dict(stats)
    save(dest/"review-status.json", {"status":"failed" if issues else "awaiting_playback_review",
                                     "issues":issues,"emby":"unverified"})
    metrics["afterQwenMiB"]=gpu()[1]
    metrics["sourceSha256"]={k:hashlib.sha256((LAB/(k+".mp3")).read_bytes()).hexdigest() for k in metrics["audioSeconds"]}
    save(dest/"metrics.json",metrics)
    if issues:
        raise RuntimeError(f"{len(issues)} unresolved issue(s); see {dest / 'review-status.json'}")
    print("Awaiting playback review:", dest, flush=True)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--asr-dir", type=Path, help="Reuse completed ASR for these two CSJ recordings")
    parser.add_argument("--name-confirmed", action="store_true", help="Reviewer heard the name question and confirmed CSJ units 27/29")
    args = parser.parse_args()
    run(args.asr_dir, args.name_confirmed)
