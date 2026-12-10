"""Loopback-only licensed media and private torrents for production downloader acceptance."""
import hashlib
import json
import os
import re
import struct
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


def main(root):
    sys.path.insert(0,r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
    import libtorrent as lt
    source=root/"licensed-source.mp4"
    if hashlib.file_digest(source.open("rb"),"sha256").hexdigest()!="19298bcc00ccacb777c002bfa32dd459a385715a03b8f3c1358b818adf6c92cd":
        raise ValueError("unexpected fixture")
    files={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def transfer(self,body):
            path=files.get(unquote(urlsplit(self.path).path))
            if not path:
                self.send_error(404)
                return
            length=path.stat().st_size
            start,end=0,length-1
            if "Range" in self.headers:
                m=re.fullmatch(r"bytes=(\d+)-(\d*)",self.headers["Range"])
                if not m:return self.send_error(416)
                start=int(m[1]);end=min(int(m[2]) if m[2] else end,end)
                if start>end:return self.send_error(416)
            self.send_response(206 if "Range" in self.headers else 200)
            self.send_header("Content-Length",str(end-start+1))
            self.send_header("Accept-Ranges","bytes")
            if "Range" in self.headers:self.send_header("Content-Range",f"bytes {start}-{end}/{length}")
            self.end_headers()
            if body:
                with path.open("rb") as stream:
                    stream.seek(start)
                    while start<=end:
                        data=stream.read(min(65536,end-start+1))
                        if not data:break
                        try:self.wfile.write(data)
                        except (ConnectionError,OSError):break
                        start+=len(data)
        def do_HEAD(self):self.transfer(False)
        def do_GET(self):self.transfer(True)
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    url=f"http://127.0.0.1:{server.server_port}"
    jobs=[]
    long="日本語 中文 长目录 "+("长" * 66)
    for code,sub in [(411,[]),(412,["日本語 中文"]),(413,[long,long,"多层 空格"]),(414,["重启 对账"])]:
        label=f"AVBDQA-{code}"
        name=label+"-Sintel.mp4"
        files["/"+name]=source
        torrent_name=label+"-下载验收"
        full=[[*sub,name]]
        if code==413:full.append([*sub,"extras","trailer.mp4"])
        storage=lt.file_storage()
        for parts in full:
            rel=Path(torrent_name,*parts)
            p=root/rel
            p.parent.mkdir(parents=True,exist_ok=True)
            if not p.exists():os.link(source,p)
            files["/"+rel.as_posix()]=source
            storage.add_file(str(rel),source.stat().st_size)
        t=lt.create_torrent(storage,256*1024,flags=lt.create_torrent.v1_only)
        t.set_priv(True)
        t.add_url_seed(url+"/")
        lt.set_piece_hashes(t,str(root))
        data=lt.bencode(t.generate())
        tf=root/(label+".torrent")
        tf.write_bytes(data)
        jobs.append(dict(code=code,hash=str(lt.torrent_info(data).info_hash()),torrent=str(tf),url=url+"/"+name,sub=sub))
    (root/"nested-ready.json").write_text(json.dumps(jobs),encoding="utf8")
    server.timeout=1
    deadline=time.monotonic()+3600
    while time.monotonic()<deadline and not (root/"finish").exists():server.handle_request()
    server.server_close()


def thunder_seed(root):
    sys.path.insert(0,r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
    import libtorrent as lt
    session=lt.session(dict(listen_interfaces="127.0.0.1:0",outgoing_interfaces="127.0.0.1",
        enable_dht=False,enable_upnp=False,enable_natpmp=False,enable_lsd=False))
    class Tracker(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if urlsplit(self.path).path!="/announce":return self.send_error(404)
            peer=socket.inet_aton("127.0.0.1")+struct.pack(">H",session.listen_port())
            data=lt.bencode({b"interval":10,b"peers":peer})
            self.send_response(200);self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(("127.0.0.1",0),Tracker)
    torrent=lt.bdecode((root/"AVBDQA-413.torrent").read_bytes())
    torrent[b"info"][b"source"]=b"AVBDQA-native-Thunder"
    torrent[b"announce"]=f"http://127.0.0.1:{server.server_port}/announce".encode()
    raw=lt.bencode(torrent)
    info=lt.torrent_info(raw)
    handle=session.add_torrent(dict(ti=info,save_path=str(root)))
    tf=root/"AVBDQA-413-native.torrent"
    tf.write_bytes(raw)
    (root/"native-seed.json").write_text(json.dumps(dict(hash=str(info.info_hash()),port=session.listen_port())))
    server.timeout=1
    until=time.monotonic()+1800
    while time.monotonic()<until and not (root/"finish").exists():
        server.handle_request()
        if (root/"thunder-port").exists():
            handle.connect_peer(("127.0.0.1",int((root/"thunder-port").read_text())))
    server.server_close()


if __name__=="__main__":
    (thunder_seed if "--thunder" in sys.argv else main)(Path(sys.argv[1]))
