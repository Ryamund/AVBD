"""Read the approved lab item through Emby; exercise a separate headless Chromium player."""
import http.server
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib import parse, request

from subtitle_trial import LAB, ROOT


def run(config):
    human=config.get("scenario")=="existing-human"
    video=Path(r"D:\MediaLibrary\Library\Sintel (2010) - AVBD BT\Sintel (2010).mp4") if human else LAB/"Sintel Evaluation.mp4"
    item=str(int(config["item"]))
    src=parse.quote(str(config["source"]),safe="")
    sub=str(int(config["track"]))
    secret=config["headers"]
    client=request.build_opener(request.ProxyHandler({}))
    base="http://127.0.0.1:8096/emby"
    paths={"video":f"/Videos/{item}/stream.mp4?Static=true&MediaSourceId={src}",
           "track":f"/Videos/{item}/{src}/Subtitles/{sub}/0/Stream.vtt"}
    if Path(config["path"])!=video:raise ValueError("Only the authorized lab film is allowed")
    with client.open(request.Request(base+paths["track"],headers=secret),timeout=15) as r:
        if b"WEBVTT" not in r.read(100):raise RuntimeError("Emby did not return WebVTT")
    done=threading.Event();reports=[];ranges=[];nonce=secrets.token_hex(16)
    page="""<meta charset="utf-8"><video muted preload="auto"><source src="video" type="video/mp4"><track default kind="subtitles" srclang="zh" src="track"></video>
<script>
const v=document.querySelector('video');v.textTracks[0].mode='showing';
async function test(){await v.play();v.currentTime=107.6;
let start=performance.now();while(performance.now()-start<19000){
 let tr=v.textTracks[0], cue=tr.activeCues&&tr.activeCues[0];
 if(v.currentTime>108 && v.currentTime<110.5 && cue && /[\u3400-\u9fff]/.test(cue.text)){
 await fetch('result',{method:'POST',body:JSON.stringify({played:!v.paused,seconds:v.currentTime,track:tr.mode,text:cue.text,frames:v.getVideoPlaybackQuality().totalVideoFrames})});return}
 await new Promise(r=>setTimeout(r,100));}
 await fetch('result',{method:'POST',body:JSON.stringify({error:'cue timeout',at:v.currentTime,state:v.readyState})});}
test().catch(e=>fetch('result',{method:'POST',body:JSON.stringify({error:e.name})}));
</script>"""
    if not human:
        start=page.index("async function test()")
        end=page.index("test().catch",start)
        page=page[:start]+"""async function test(){
 const tr=v.textTracks[0];tr.mode='disabled';await v.play();tr.mode='showing';const observations=[];
 for(const at of [119.0,135.6,119.0]){
   v.currentTime=at;
   const deadline=performance.now()+7000;let cue;
   while(performance.now()<deadline){
     if(!v.seeking && Math.abs(v.currentTime-at)<1 && tr.activeCues?.length){
       cue=tr.activeCues[0];if(/[\u3400-\u9fff]/.test(cue.text))break;
     }
     cue=null;await new Promise(ok=>setTimeout(ok,50));
   }
   if(!cue)throw new Error('No Chinese cue at '+at);
   observations.push({at:v.currentTime,text:cue.text});
 }
 await fetch('result',{method:'POST',body:JSON.stringify({played:!v.paused,seconds:v.currentTime,
   track:tr.mode,frames:v.getVideoPlaybackQuality().totalVideoFrames,observations})});
}
"""+page[end:]
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path=="/"+nonce+"/":
                data=page.encode();self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8")
                self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data);return
            key=self.path.removeprefix("/"+nonce+"/")
            if key not in paths:self.send_error(404);return
            hdr=dict(secret)
            if self.headers.get("Range"):hdr["Range"]=self.headers["Range"]
            try:
                with client.open(request.Request(base+paths[key],headers=hdr),timeout=15) as remote:
                    if key=="video":ranges.append(remote.status)
                    self.send_response(remote.status)
                    for h in ("Content-Type","Content-Length","Content-Range","Accept-Ranges"):
                        if remote.headers.get(h):self.send_header(h,remote.headers[h])
                    self.end_headers()
                    while block:=remote.read(128*1024):self.wfile.write(block)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        def do_POST(self):
            if self.path!="/"+nonce+"/result":self.send_error(404);return
            n=int(self.headers["Content-Length"])
            if not 0<n<4096:self.send_error(400);return
            reports.append(json.loads(self.rfile.read(n)));self.send_response(204);self.end_headers();done.set()
    edge=next(p for p in [Path(os.environ["ProgramFiles(x86)"])/"Microsoft/Edge/Application/msedge.exe",
                Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe"] if p.is_file())
    with http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler) as server, tempfile.TemporaryDirectory(dir=ROOT/"tmp",ignore_cleanup_errors=True) as profile:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        proc=subprocess.Popen([str(edge),"--headless","--disable-gpu","--disable-background-networking","--disable-sync",
            "--disable-extensions","--no-first-run","--no-default-browser-check","--autoplay-policy=no-user-gesture-required",
            "--user-data-dir="+profile,f"http://127.0.0.1:{server.server_port}/{nonce}/"],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            if not done.wait(40):raise TimeoutError("No browser playback evidence")
        finally:
            if proc.poll() is None:proc.terminate()
            proc.wait(timeout=10);server.shutdown()
    result=dict(item=item,track=int(sub),browser=reports[0],httpStatuses=ranges)
    evidence="human-playback.json" if human else "emby-playback.json"
    (ROOT/"reference"/evidence).write_text(json.dumps(result,ensure_ascii=False),encoding="utf8")
    if not reports[0].get("played") or not reports[0].get("frames") or 206 not in ranges:
        raise RuntimeError("Incomplete browser playback evidence: "+str(reports[0]))
    print("Emby item",item,"rendered the selected subtitle during video playback at",round(reports[0]["seconds"],2))


if __name__=="__main__":
    run(json.load(sys.stdin))
