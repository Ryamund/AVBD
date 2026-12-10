"""Read only verified, unchanged completion records from the production bridge."""
from contextlib import closing
from datetime import datetime, timezone
import json
import re
import sqlite3
import stat
import sys
from pathlib import Path

VIDEO = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm", ".ts", ".m2ts", ".wmv"}


def below(root, path):
    if root not in path.parents:
        return False
    return all(not (p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
               for p in (path, *path.parents))


def identity_from_record(member):
    identity = member.get("ntfs_identity")
    if not isinstance(identity, dict) or identity.get("schema") != "ntfs-file-id-128-v1":
        return None
    volume, file_id = identity.get("volume_serial_hex"), identity.get("file_id_128_hex")
    if not isinstance(volume, str) or not re.fullmatch(r"(?:0|[1-9a-f][0-9a-f]{0,15})", volume):
        return None
    if not isinstance(file_id, str) or not re.fullmatch(r"[a-f0-9]{32}", file_id):
        return None
    return f"{volume}:{file_id}"


def verified_paths(source_root, completed_root, src, link, file_id, size, mtime):
    from deletion_ntfs import fixed_parents, opened, require_final_path

    if not below(source_root, src) or not below(completed_root, link):
        return None
    with fixed_parents(src), fixed_parents(link), opened(src, content=True) as (src_handle, original), \
            opened(link, content=True) as (link_handle, completed):
        if any(info["fileId"] != file_id or info["size"] != size for info in (original, completed)):
            return None
        st = link.stat()
        if st.st_size != size or st.st_mtime_ns != mtime:
            return None
        require_final_path(src_handle, src)
        require_final_path(link_handle, link)
        return st


def videos(root, key=None):
    db = root / "Data" / "tasks.sqlite"
    if not db.is_file():
        return
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as con:
        time_table = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='completion_times'").fetchone()
        columns = {row[1] for row in con.execute("PRAGMA table_info(jobs)")}
        worker = "worker_id" if "worker_id" in columns else "NULL"
        sql = f"SELECT id,infohash,verified,{worker} FROM jobs WHERE state='COMPLETED' AND confirmed=1"
        args = ()
        if key:
            sql += " AND infohash=?"
            args = (key.split("-")[0],)
        for job, digest, data, worker_id in con.execute(sql, args):
            if not re.fullmatch("[a-f0-9]{32}", job) or not re.fullmatch("[a-f0-9]{40}", digest):
                continue
            try:
                proof = json.loads(data)
            except (TypeError, ValueError):
                continue
            if (not isinstance(proof, dict) or type(proof.get("proof_schema_version")) is not int
                    or proof["proof_schema_version"] != 2 or not proof.get("downloader_confirmed")
                    or not (proof.get("torrent_pieces_verified") or proof.get("method") == "host-file-list+local-sha512")):
                continue
            files = proof.get("files")
            if not isinstance(files, list) or not all(isinstance(f, dict) and isinstance(f.get("relative"), str)
                                                       and type(f.get("bytes")) is int for f in files):
                continue
            siblings = [f["relative"] for f in files if Path(f["relative"]).suffix.lower() in VIDEO]
            for i, f in enumerate(files):
                item_key = f"{digest}-{i}"
                if key and item_key != key:
                    continue
                if (not isinstance(f.get("path"), str) or not isinstance(f.get("completed_path"), str)
                        or f.get("video_decode") != "passed" or f["relative"] not in siblings):
                    continue
                src, link = Path(f["path"]), Path(f["completed_path"])
                file_id = identity_from_record(f)
                if file_id is None or link.suffix.lower() not in VIDEO:
                    continue
                try:
                    st = verified_paths(root / "Incomplete" / job, root / "Completed" / job, src, link,
                                        file_id, f["bytes"], f.get("mtime_ns"))
                except (OSError, ValueError):
                    continue
                if st is None:
                    continue
                content_proof = None
                if isinstance(f.get("sha512"), str) and re.fullmatch(r"[a-f0-9]{128}", f["sha512"]):
                    try:
                        verified = proof["verified_at"]
                        if type(verified) not in (int, float) or verified <= 0:
                            raise ValueError()
                        timestamp = datetime.fromtimestamp(verified, timezone.utc).isoformat()
                        content_proof = dict(provider="thunder",algorithm="sha512",digest=f["sha512"],
                                             operation=f"{job}:{i}",timestamp=timestamp,source=str(link))
                    except (KeyError, OSError, OverflowError, ValueError):
                        pass
                record=dict(key=item_key, hash=digest, source=str(link), size=st.st_size, provider="thunder",
                           thunderTaskId=worker_id, fileId=str(st.st_ino), mtime=st.st_mtime_ns,
                           bridgeNtfsFileId=file_id, contentProof=content_proof,
                           siblings=siblings, position=siblings.index(f["relative"]), hostJob=job,
                           sizes=[r["bytes"] for r in files if Path(r["relative"]).suffix.lower() in VIDEO],
                           hostDoneUtc=(con.execute("SELECT first_done FROM completion_times WHERE job=?", (job,)).fetchone() or (None,))[0] if time_table else None,
                           payloadCheckedUtc=proof.get("payload_checked_at"),
                           verifiedUtc=proof.get("verified_at"))
                from download_instance import candidate,read
                cfg=read(Path(__file__).with_name('settings.json'),{})
                accepted=candidate(cfg,record) if cfg.get('state') and cfg.get('thunderRoot')==str(root) else record
                if accepted:yield accepted


if __name__ == "__main__":
    print(json.dumps(list(videos(Path(sys.argv[1]), *sys.argv[2:]))))
