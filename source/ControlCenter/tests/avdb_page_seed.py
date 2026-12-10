"""Supply three licensed local samples to production AVdb. Never create a downloader task."""
import csv
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlencode

sys.path.insert(0, r"D:\MediaLibrary\Downloads\WindowsThunder\dependencies")
import libtorrent as lt


def main(lab, sources, peer_port, first):
    lab.mkdir(exist_ok=False)
    seeder = lt.session(dict(listen_interfaces="127.0.0.1:0", outgoing_interfaces="127.0.0.1",
                             enable_dht=False, enable_lsd=False, enable_upnp=False, enable_natpmp=False,
                             allow_multiple_connections_per_ip=True))
    handles, records = [], []
    for offset in range(3):
        code = f"AVBDQA-{first + offset}"
        name = code + "-Sintel.mp4"
        source = sources / f"AVBDQA-{201 + offset}-Sintel.mp4"
        path = lab / name
        os.link(source, path)
        files = lt.file_storage()
        files.add_file(name, path.stat().st_size)
        torrent = lt.create_torrent(files, 262144, lt.create_torrent.v1_only)
        lt.set_piece_hashes(torrent, str(lab))
        info = lt.torrent_info(lt.bencode(torrent.generate()))
        handle = seeder.add_torrent(dict(ti=info, save_path=str(lab)))
        handles.append(handle)
        digest = str(info.info_hash())
        magnet = "magnet:?xt=urn:btih:" + digest + "&" + urlencode(dict(dn=name, **{"x.pe": f"127.0.0.1:{seeder.listen_port()}"}))
        records.append(dict(code=code, name=name, hash=digest, magnet=magnet, route="AVdb"))
    deadline = time.monotonic() + 90
    while not all(h.status().is_seeding for h in handles):
        if time.monotonic() > deadline:
            raise TimeoutError("Source verification failed")
        time.sleep(.5)
    with (lab / "licensed.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["tid", "number", "title", "magnet", "website", "section", "category"])
        for i, r in enumerate(records):
            writer.writerow([9800000+first+i, r["code"], r["name"][:-4], r["magnet"], "AVBD QA", "CC BY Sintel", "Authorized excerpt"])
    (lab / "ready.json").write_text(json.dumps(records), encoding="utf8")
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline and not (lab / "finish").exists():
        for h in handles:
            h.connect_peer(("127.0.0.1", peer_port))
        time.sleep(3)


def serve_recorded(lab, port):
    """Re-arm an existing sample origin without changing any receiving client or task."""
    sessions = []
    for i, record in enumerate(json.loads((lab/"ready.json").read_text())):
        path = lab/record["name"]
        files = lt.file_storage()
        files.add_file(path.name, path.stat().st_size)
        torrent = lt.create_torrent(files, 262144, lt.create_torrent.v1_only)
        lt.set_piece_hashes(torrent, str(lab))
        info = lt.torrent_info(lt.bencode(torrent.generate()))
        if str(info.info_hash()) != record["hash"]:
            raise ValueError("Source no longer matches submitted magnet")
        address = f"127.0.0.{i+2}"
        sess = lt.session(dict(listen_interfaces=f"{address}:0", outgoing_interfaces=address,
            enable_dht=False,enable_lsd=False,enable_upnp=False,enable_natpmp=False,
            enable_outgoing_utp=False,enable_incoming_utp=False,
            alert_mask=int(lt.alert.category_t.error_notification | lt.alert.category_t.connect_notification)))
        h = sess.add_torrent(dict(ti=info,save_path=str(lab)))
        h.unset_flags(lt.torrent_flags.auto_managed)
        h.resume()
        sessions.append((sess,h))
    until = time.monotonic()+1800
    while time.monotonic()<until and not (lab/"finish").exists():
        states = []
        for sess,h in sessions:
            h.connect_peer(("127.0.0.1",port))
            s = h.status()
            states.append(dict(name=s.name, state=str(s.state), sent=s.total_payload_upload,
                error=s.errc.message(), port=sess.listen_port(), peers=s.num_peers,
                events=[a.message() for a in sess.pop_alerts()][-8:]))
        (lab/"source-status.json").write_text(json.dumps(states),encoding="utf8")
        time.sleep(2)


if __name__ == "__main__":
    if sys.argv[1] == "--serve":
        serve_recorded(Path(sys.argv[2]),int(sys.argv[3]))
    else:
        main(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
