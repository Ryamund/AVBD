"""Read exact film and external track matches from the installed Emby database."""
import json
from pathlib import Path
import sqlite3
import sys
from contextlib import closing


def verify(database, entries):
    matched = []
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only = ON")
        for entry in entries:
            items = db.execute(
                "SELECT Id FROM MediaItems WHERE Path = ? COLLATE NOCASE AND type = 5",
                (entry["path"],)
            ).fetchall()
            if len(items) != 1:
                continue
            item_id = items[0][0]
            tracks = db.execute(
                "SELECT Path FROM MediaStreams2 WHERE ItemId = ? AND IsExternal = 1 AND Path IS NOT NULL",
                (item_id,)
            )
            actual = {row[0].casefold() for row in tracks}
            if all(path.casefold() in actual for path in entry["subtitles"]):
                matched.append({"entry": entry["id"], "item": item_id})
    return matched


if __name__ == "__main__":
    try:
        queued = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        print(json.dumps(verify(Path(sys.argv[1]), queued)))
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Library verification failed ({type(exc).__name__}).", file=sys.stderr)
        sys.exit(1)
