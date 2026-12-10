"""Serve licensed test excerpts to real client UIs. This process never submits a task."""
import csv
import hashlib
import json
import os
import sys
import time
import threading
import subprocess
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import quote,urlsplit


def main(root,peer_port):
    sys.path.insert(0,r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
    import libtorrent as lt
    root.mkdir(exist_ok=False)
    allowed={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def transfer(self,content):
            path=allowed.get(urlsplit(self.path).path)
            if not path:self.send_error(404);return
            start=0;end=path.stat().st_size-1
            part=self.headers.get("Range","")
            if part:
                import re
                m=re.fullmatch(r"bytes=(\d+)-(\d*)",part)
                if not m:self.send_error(416);return
                start=int(m[1]);end=min(end,int(m[2])) if m[2] else end
                if start>end:self.send_error(416);return
            self.send_response(206 if part else 200)
            self.send_header("Content-Type","application/x-bittorrent" if path.suffix==".torrent" else "video/mp4")
            self.send_header("Content-Length",str(end-start+1));self.send_header("Accept-Ranges","bytes")
            if part:self.send_header("Content-Range",f"bytes {start}-{end}/{path.stat().st_size}")
            self.end_headers()
            if content:
                with path.open("rb") as f:
                    f.seek(start);left=end-start+1
                    while left:
                        chunk=f.read(min(left,65536))
                        if not chunk:break
                        self.wfile.write(chunk);left-=len(chunk)
        def do_HEAD(self):self.transfer(False)
        def do_GET(self):self.transfer(True)
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    http=f"http://127.0.0.1:{server.server_port}"
    session=lt.session(dict(listen_interfaces="127.0.0.1:0",enable_dht=False,enable_upnp=False,enable_natpmp=False,
                            enable_lsd=False,allow_multiple_connections_per_ip=True,upload_rate_limit=3500000))
    handles=[]; specs=[]
    for pos in range(9):
        route=["AVdb","Thunder","qB"][pos//3];code=f"AVBDQA-{201+pos}";stem=code+"-Sintel"
        dest=root/(stem+".mp4")
        subprocess.run([r"D:\Applications\Emby\system\ffmpeg.exe","-loglevel","error","-threads","1","-nostdin","-n",
                        "-ss",str(80+pos*48),"-i",r"D:\MediaLibrary\Downloads\Completed\Sintel\Sintel.mp4","-t","183",
                        "-map","0:v:0","-map","0:a:0","-c","copy","-movflags","+faststart",str(dest)],check=True)
        files=lt.file_storage();files.add_file(dest.name,dest.stat().st_size)
        t=lt.create_torrent(files,262144,lt.create_torrent.v1_only);t.set_priv(True);lt.set_piece_hashes(t,str(root))
        raw=lt.bencode(t.generate());info=lt.torrent_info(raw)
        tf=root/(stem+".torrent");tf.write_bytes(raw)
        handle=session.add_torrent(dict(ti=info,save_path=str(root)));handles.append(handle)
        for p in (dest,tf):allowed["/"+p.name]=p
        digest=str(info.info_hash())
        specs.append(dict(route=route,code=code,name=dest.name,bytes=dest.stat().st_size,hash=digest,
                          magnet=f"magnet:?xt=urn:btih:{digest}&dn={quote(dest.name)}&x.pe=127.0.0.1:{session.listen_port()}",
                          url=http+"/"+dest.name,torrent=str(tf)))
    with (root/"licensed.csv").open("x",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f);writer.writerow(["tid","number","title","magnet","website","section","category"])
        for i,s in enumerate(specs[:3]):writer.writerow([9800201+i,s["code"],s["name"][:-4],s["magnet"],"AVBD QA","CC BY Sintel","Authorized excerpt"])
    (root/"ready.json").write_text(json.dumps(specs),"utf8")
    threading.Thread(target=server.serve_forever,daemon=True).start()
    deadline=time.monotonic()+3600
    while time.monotonic()<deadline and not (root/"finish").exists():
        for h in handles:h.connect_peer(("127.0.0.1",peer_port))
        time.sleep(3)
    server.shutdown()


def serve_existing(root, port):
    sys.path.insert(0,r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
    import libtorrent as lt
    seeder=lt.session(dict(listen_interfaces="127.0.0.1:0",outgoing_interfaces="127.0.0.1",
                           enable_dht=False,enable_upnp=False,enable_natpmp=False,enable_lsd=False,
                           active_seeds=10,active_limit=10,allow_multiple_connections_per_ip=True))
    handles=[]
    for entry in json.loads((root/"ready.json").read_text()):
        if entry["route"]=="Thunder":continue
        h=seeder.add_torrent(dict(ti=lt.torrent_info(entry["torrent"]),save_path=str(root)))
        h.unset_flags(lt.torrent_flags.auto_managed)
        h.resume()
        handles.append(h)
    until=time.monotonic()+1800
    while time.monotonic()<until and not (root/"finish").exists():
        for h in handles:h.connect_peer(("127.0.0.1",port))
        (root/"seed-state.json").write_text(json.dumps([dict(name=h.status().name,state=str(h.status().state),
                    error=h.status().errc.message(),port=seeder.listen_port(),sent=h.status().total_payload_upload,
                    peers=h.status().num_peers) for h in handles]))
        time.sleep(3)

def file_inputs(root, unused_port):
    sys.path.insert(0,r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
    import libtorrent as lt
    rows=[]
    for original in json.loads((root/"ready.json").read_text()):
        if original["route"]!="qB":continue
        record=dict(original)
        record["code"]="AVBDQA-"+str(210+len(rows))
        record["name"]=record["code"]+"-Sintel.mp4"
        data=lt.bdecode(Path(original["torrent"]).read_bytes())
        data[b"info"][b"name"]=record["name"].encode()
        data[b"url-list"]=[original["url"].encode()]
        raw=lt.bencode(data)
        record["torrent"]=str(root/(record["code"]+".torrent"))
        with open(record["torrent"],"xb") as f:f.write(raw)
        record["hash"]=str(lt.torrent_info(raw).info_hash())
        rows.append(record)
    with (root/"file-inputs.json").open("x") as f:json.dump(rows,f)

if __name__=="__main__":
    action=file_inputs if "--files" in sys.argv else serve_existing if "--existing" in sys.argv else main
    action(Path(sys.argv[1]),int(sys.argv[2]))
