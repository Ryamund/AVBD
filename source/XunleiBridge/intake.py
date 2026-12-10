"""Consume verified completion records into an isolated Amane library."""
import argparse
import hashlib
import json
import os
import sqlite3
import time
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

from bridge import clean_path, read_without_writer


def api(base, token, route, body=None):
    headers = {"Authorization": "Bearer " + token}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = urllib.request.Request(base + "/api/" + route, data, headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=8) as response:
        return json.load(response)


def save(file, value):
    temporary = file.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, file)


def consume(root, base, token, library_id):
    journal = root / "Data/intake.sqlite"
    # BEGIN IMMEDIATE serializes consumers across crashes and retries.
    with sqlite3.connect(journal, timeout=1) as state:
        state.execute("create table if not exists events (id text primary key, record text not null)")
        state.commit()
        state.execute("begin immediate")
        with sqlite3.connect((root / "Data/tasks.sqlite").as_uri() + "?mode=ro", uri=True) as jobs:
            rows = jobs.execute("select id,verified from jobs where state='COMPLETED' and verified is not null").fetchall()
        for job_id, proof in rows:
            event = json.loads(proof)
            videos = [f for f in event.get("files", []) if Path(f["relative"]).suffix.lower() in (".mp4", ".mkv", ".webm")]
            if not videos:
                continue
            prior = state.execute("select record from events where id=?", (job_id,)).fetchone()
            record = json.loads(prior[0]) if prior else {"id": job_id, "stage": "scan", "created": time.time()}
            if record["stage"] == "done":
                continue
            for file in event["files"]:
                source = Path(file["path"])
                target = Path(file["completed_path"])
                expected_root = root / "Completed" / job_id
                if expected_root not in target.parents or root / "Incomplete" not in source.parents:
                    raise ValueError("completion record escaped the lab")
                for part in (source, target, target.parent):
                    clean_path(part)
                if not os.path.samefile(source, target):
                    raise ValueError("completed link identity changed")
                with read_without_writer(target) as stream:
                    if hashlib.file_digest(stream, "sha512").hexdigest() != file["sha512"]:
                        raise ValueError("completed bytes changed")
            if record["stage"] == "scan":
                if not record.get("scan_id"):
                    task = api(base, token, "tasks", {
                        "type": "refresh", "library_id": library_id,
                        "path": str(root / "Completed" / job_id), "recursive": True,
                        "scan": ["add"], "scrape": ["pending"], "use_cache": ["metadata", "trans"]
                    })
                    record["scan_id"] = task["id"]
                    record["deadline"] = time.time() + 90
                task = api(base, token, "tasks/" + str(record["scan_id"]))
                active = sum(task.get("child_status", {}).get(key, 0) for key in ("running", "queued", "pending"))
                terminal = task.get("status") in ("done", "failed", "cancelled", "interrupted") and not active
                if terminal or time.time() > record["deadline"]:
                    record["scan_status"] = task.get("status")
                    record["scrape_failures"] = task.get("child_status", {}).get("failed", 0)
                    record["stage"] = "organize" if terminal and task["status"] == "done" else "fallback"
            if record["stage"] == "organize":
                if not record.get("organize_id"):
                    task = api(base, token, "tasks", {"type": "organize", "library_id": library_id,
                                                     "path": str(root / "Completed" / job_id)})
                    record["organize_id"] = task["id"]
                    record["deadline"] = time.time() + 90
                task = api(base, token, "tasks/" + str(record["organize_id"]))
                if task.get("status") in ("done", "failed", "cancelled", "interrupted") or time.time() > record["deadline"]:
                    record["organize_status"] = task.get("status")
                    record["organize_result"] = task.get("result")
                    record["stage"] = "fallback"
            if record["stage"] == "fallback":
                publish = root / "Library" / job_id
                publish.mkdir(parents=True, exist_ok=True)
                clean_path(publish)
                results = []
                for video in videos:
                    target = publish / Path(video["relative"]).name
                    source = Path(video["completed_path"])
                    if target.exists():
                        clean_path(target)
                        if not os.path.samefile(source, target):
                            raise OSError("library target conflict")
                    else:
                        with read_without_writer(source):
                            os.link(source, target)
                    nfo = target.with_suffix(".nfo")
                    if not nfo.exists():
                        with nfo.open("x", encoding="utf-8") as output:
                            output.write("<movie><title>" + escape(target.stem) + "</title></movie>")
                    results.append({"video": str(target), "file_id": target.stat().st_ino,
                                    "source_file_id": source.stat().st_ino, "mode": "hardlink"})
                record.update(stage="done", outcome="amane-attempt-with-verified-local-fallback",
                              published=results, finished=time.time())
                for sidecar in event["files"]:
                    relative = Path(sidecar["relative"])
                    if relative.suffix.lower() not in (".jpg", ".png", ".srt", ".ass", ".ssa", ".vtt"):
                        continue
                    target = publish / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    clean_path(target.parent)
                    source = Path(sidecar["completed_path"])
                    if target.exists():
                        clean_path(target)
                        if not os.path.samefile(source, target):
                            raise OSError("sidecar target conflict")
                    else:
                        with read_without_writer(source):
                            os.link(source, target)
            state.execute("insert into events values(?,?) on conflict(id) do update set record=excluded.record",
                          (job_id, json.dumps(record)))
            save(root / "Logs" / ("intake-" + job_id + ".json"), record)
        state.commit()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/AVBD-DownloaderLab/XunleiBridge"))
    parser.add_argument("--seconds", type=int, default=180)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if root != Path("D:/AVBD-DownloaderLab/XunleiBridge"):
        raise ValueError("only the isolated lab is configured")
    library_id = int((root / "Data/amane-library-id.txt").read_text(encoding="utf-8-sig").strip())
    token = (root / "Data/Amane/token").read_text().strip()
    until = time.monotonic() + min(300, max(0, args.seconds))
    while True:
        consume(root, "http://127.0.0.1:18002", token, library_id)
        if time.monotonic() >= until:
            break
        time.sleep(3)


if __name__ == "__main__":
    main()
