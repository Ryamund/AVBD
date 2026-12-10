"""Reconcile only the project's optional downloader while its AVdb container is stopped."""
import ipaddress
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


def reconcile(database, state, gateway, remove):
    auth = "Bearer " + os.environ.pop("AVBD_XL_AVDB")
    label = [{"path": "avbd-lab-incomplete", "label": "Windows 迅雷 · D 盘本地下载"}]
    cfg = {"authorization": auth, "save_paths": label, "url": f"http://{ipaddress.IPv4Address(gateway)}:18763"}
    with sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=2) as db:
        key = "Downloader.thunder"
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT content FROM config WHERE key=?", (key,)).fetchall()
        if len(rows) > 1:
            raise ValueError("ambiguous downloader configuration")
        old = json.loads(rows[0][0]) if rows else None
        if old and (old.get("authorization") != auth or old.get("save_paths") != label):
            raise ValueError("existing downloader configuration is user-managed")
        if (remove and not rows) or (not remove and old == cfg):
            return
        backup = state / ("avdb-config-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".sqlite")
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as reader, sqlite3.connect(backup) as copy:
            reader.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise OSError("AVdb backup verification failed")
        if remove:
            db.execute("DELETE FROM config WHERE key=? AND content=?", (key, rows[0][0]))
        elif rows:
            db.execute("UPDATE config SET content=? WHERE key=?", (json.dumps(cfg), key))
        else:
            db.execute("INSERT INTO config(key,content) VALUES(?,?)", (key,json.dumps(cfg)))
        db.commit()


if __name__ == "__main__":
    reconcile(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "RemoveConfig")
