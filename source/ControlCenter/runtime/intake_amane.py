"""Read receipts from the pinned Amane task store; never change its queue."""
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def receipt(db, library, folder, stage_path, media_id, scan_id, scrape_id, scan_floor, scrape_floor):
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    high = db.execute("SELECT coalesce(max(id),0) FROM tasks").fetchone()[0]
    media = [dict(row) for row in db.execute(
        "SELECT id, size, metadata_id FROM media_files WHERE library_id=? AND path=? COLLATE NOCASE",
        (library, stage_path))]
    if not media_id and len(media) == 1:
        media_id = media[0]["id"]

    def task_rows(kind, task_id, floor, predicate, params):
        if not task_id and floor is None:
            return []
        where, args = ("id>?", [floor]) if floor is not None else ("id=?", [task_id])
        rows = db.execute(
            f"""SELECT id, status, created_at, started_at, finished_at, result, error
                FROM tasks WHERE type=? COLLATE NOCASE AND {where} AND {predicate}
                ORDER BY id LIMIT 2""", [kind, *args, *params])
        tasks = []
        for row in rows:
            task = dict(row)
            task["result"] = json.loads(task["result"]) if task["result"] else {}
            tasks.append(task)
        if task_id and len(tasks) == 1 and tasks[0]["id"] != task_id:
            return []
        return tasks

    scans = task_rows("REFRESH", scan_id, scan_floor,
                      "json_extract(payload,'$.library_id')=? AND json_extract(payload,'$.path')=? COLLATE NOCASE",
                      [library, folder])
    scrapes = task_rows("SCRAPE", scrape_id, scrape_floor,
                        "json_extract(payload,'$.media_file_id')=?", [media_id])
    if len(scrapes) == 1:
        parent = scrapes[0]["id"]
        organized = task_rows("ORGANIZE", None, parent,
                              """root_task_id=(SELECT root_task_id FROM tasks WHERE id=?)
                                 AND EXISTS (SELECT 1 FROM task_links k
                                      WHERE k.parent_task_id=? AND k.child_task_id=tasks.id)
                                 AND json_extract(payload,'$.library_id')=?
                                 AND json_array_length(payload,'$.media_file_ids')=1
                                 AND json_extract(payload,'$.media_file_ids[0]')=?""",
                              [parent, parent, library, media_id])
    else:
        organized = []
    return dict(high=high, media=media, scans=scans, scrapes=scrapes, organized=organized)


if __name__ == "__main__":
    database, library, folder, stage_path, *values = sys.argv[1:]
    numbers = [int(value) if value else None for value in values]
    path = Path(database).resolve()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=2)) as conn:
        conn.execute("PRAGMA query_only=ON")
        print(json.dumps(receipt(conn, int(library), folder, stage_path, *numbers)))
