"""Evaluate contiguous speech windows without joining dialogue across long silences."""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from subtitle_availability import require_workbench
from subtitle_benchmark import checked_timeline, distance, gpu, normalized, working_set_mib
from subtitle_trial import FILM, ROOT, read_srt


def run(name):
    import numpy as np
    require_workbench(ROOT)
    dirs=[Path(r"D:\bin"),*(ROOT/"venv/Lib/site-packages/nvidia").glob("*/bin")]
    handles=[os.add_dll_directory(str(p)) for p in dirs if p.is_dir()]
    os.environ["PATH"]=os.pathsep.join([*(str(p) for p in dirs),os.environ["PATH"]])
    from faster_whisper import WhisperModel
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    before=time.monotonic()
    model=WhisperModel(str(ROOT/"models"/name),device="cuda",compute_type="int8_float16",local_files_only=True)
    # The licensed Sintel master has a discrete 5.1 centre dialogue channel.
    pcm=subprocess.check_output([r"D:\Applications\Emby\system\ffmpeg.exe","-v","error","-nostdin","-i",str(FILM),
        "-map","0:a:0","-af","pan=mono|c0=FC","-ar","16000","-f","f32le","pipe:1"])
    audio=np.frombuffer(pcm,dtype="<f4")
    windows=get_speech_timestamps(audio,VadOptions(threshold=.27,min_speech_duration_ms=120,
                                   min_silence_duration_ms=650,speech_pad_ms=400,max_speech_duration_s=25))
    segments=[]; uncertain=[];peak=0
    for w in windows:
        require_workbench(ROOT)
        first,last=w["start"],w["end"]
        stream,_=model.transcribe(audio[first:last],language="en",vad_filter=False,word_timestamps=True,
                                  condition_on_previous_text=False,beam_size=5)
        for s in stream:
            if s.avg_logprob < -1 or s.no_speech_prob>.65 or not s.words:
                uncertain.append([first/16000,last/16000]);continue
            segments.append(dict(id=len(segments)+1,start=first/16000+s.words[0].start,
                                 end=first/16000+s.words[-1].end,text=s.text.strip()))
        peak=max(peak,gpu()[1])
    ref=read_srt(FILM.with_suffix(".en.srt"))
    reference=normalized(" ".join(r["text"] for r in ref))
    report=dict(model=name,segments=segments,uncertain=uncertain,windows=len(windows),
        bounds=checked_timeline(segments,len(audio)/16000),errors=distance(reference,normalized(" ".join(s["text"] for s in segments))),
        chars=len(reference),seconds=time.monotonic()-before,peakGpuMiB=peak,processMiB=working_set_mib())
    (ROOT/"reference"/(name+"-continuous.json")).write_text(json.dumps(report,ensure_ascii=False),encoding="utf8")
    print(name,report["bounds"],report["errors"],len(segments),round(report["seconds"],2))


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("model",choices=["turbo","large-v3"]);run(p.parse_args().model)
