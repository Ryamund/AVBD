"""Bounded loopback-only seeder and HTTP origin for the licensed Sintel intake test."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path


def serve(root, http_name="Sintel-independent-Thunder.mp4"):
    if not re.fullmatch(r"[a-zA-Z0-9-]+\.mp4",http_name):
        raise ValueError("Expected a simple sample filename")
    sys.path.insert(0,r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
    import libtorrent as lt
    root.mkdir(parents=True,exist_ok=False)
    pack=root/"Sintel independent acceptance"
    pack.mkdir()
    ff=r"D:\Applications\Emby\system\ffmpeg.exe"
    src=r"D:\MediaLibrary\Downloads\Completed\Sintel\Sintel.mp4"
    for name,length in [("Sintel independent feature.mp4","188"),("trailer.mp4","4")]:
        subprocess.run([ff,"-v","error","-nostdin","-n","-threads","1","-ss","100","-i",src,"-t",length,
                        "-map","0:v:0","-map","0:a:0","-c","copy","-movflags","+faststart",str(pack/name)],check=True)
    main=pack/"Sintel independent feature.mp4"
    class Origin(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def serve_file(self,body):
            if self.path!="/"+http_name:
                self.send_error(404);return
            size=main.stat().st_size;start=0;end=size-1
            part=self.headers.get("Range")
            if part:
                m=re.fullmatch(r"bytes=(\d+)-(\d*)",part)
                if not m:self.send_error(416);return
                start=int(m[1]);end=min(int(m[2]),end) if m[2] else end
                if not 0<=start<=end:self.send_error(416);return
            self.send_response(206 if part else 200)
            self.send_header("Accept-Ranges","bytes");self.send_header("Content-Type","video/mp4")
            self.send_header("Content-Length",str(end-start+1))
            if part:self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
            self.end_headers()
            if body:
                with main.open("rb") as f:
                    f.seek(start);left=end-start+1
                    while left:
                        buf=f.read(min(65536,left))
                        if not buf:break
                        self.wfile.write(buf);left-=len(buf)
        def do_GET(self):self.serve_file(True)
        def do_HEAD(self):self.serve_file(False)
    http=ThreadingHTTPServer(("127.0.0.1",0),Origin)
    threading.Thread(target=http.serve_forever,daemon=True).start()
    fs=lt.file_storage()
    for p in sorted(pack.iterdir()):fs.add_file(pack.name+"/"+p.name,p.stat().st_size)
    torrent=lt.create_torrent(fs,262144,lt.create_torrent.v1_only)
    torrent.set_priv(True);lt.set_piece_hashes(torrent,str(root))
    raw=lt.bencode(torrent.generate())
    (root/"sample.torrent").write_bytes(raw)
    info=lt.torrent_info(raw)
    session=lt.session(dict(listen_interfaces="127.0.0.1:0",enable_dht=False,enable_lsd=False,enable_upnp=False,
                            enable_natpmp=False,allow_multiple_connections_per_ip=True,upload_rate_limit=3072000))
    handle=session.add_torrent(dict(ti=info,save_path=str(root)))
    cfg=dict(hash=str(info.info_hash()),port=session.listen_port(),url=f"http://127.0.0.1:{http.server_port}/{http_name}",
             sha256=hashlib.sha256(main.read_bytes()).hexdigest(),size=main.stat().st_size)
    (root/"ready.json").write_text(json.dumps(cfg))
    until=time.monotonic()+900
    while time.monotonic()<until and not (root/"finish").exists():
        target=root/"connect-port"
        if target.is_file():
            handle.connect_peer(("127.0.0.1",int(target.read_text().strip())))
        time.sleep(2)
    http.shutdown()


if __name__=="__main__":serve(Path(sys.argv[1]),*sys.argv[2:])
