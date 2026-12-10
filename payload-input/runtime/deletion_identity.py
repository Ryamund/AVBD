"""Read-only identity fields for the deletion UI, outside the persisted transaction."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from deletion_catalog import db, read

BEIJING = timezone(timedelta(hours=8))
UNKNOWN = "无记录"


def minute(value, scale=1):
    try:
        if isinstance(value, (float, int)) and value > 0:
            instant = datetime.fromtimestamp(value / scale, timezone.utc)
        elif isinstance(value, str):
            instant = datetime.fromisoformat(value)
            if instant.tzinfo is None:
                return UNKNOWN
        else:
            return UNKNOWN
        return instant.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return UNKNOWN


def query(path, sql, args):
    try:
        with db(path) as conn:
            return conn.execute(sql, args).fetchall()
    except (sqlite3.Error, OSError):
        return []


def identify(catalog, film, publications):
    row = catalog.rows[film["key"]]
    provider = row["provider"]
    source = {"local-file": "本地导入", "native-thunder": "Windows 迅雷",
              "thunder": "Windows 迅雷桥接"}.get(provider, "未知")
    number = "未知"
    original = film["source"]
    imported = created = finished = native_id = scraped = indexed = UNKNOWN
    if provider == "local-file":
        proof = read(catalog.state / "local-imports" / (Path(original).parent.name + ".json"), {})
        if proof.get("key") == film["key"] and proof.get("source") == original:
            number = proof.get("number") or number
            imported = minute(proof.get("verifiedUtc"))
            original = proof.get("originalSource") or original
    host = row.get("thunderTaskId") or row.get("hostJob")
    if host is not None and str(host).isdigit():
        native_id = str(host)
    created = minute(row.get("hostCreatedUtc"))
    finished = minute(row.get("hostDoneUtc"))
    if provider == "local-file" and row.get("originalProvider") == "迅雷":
        source = "本地导入（Windows 迅雷）"
    records = query(catalog.amane, """select m.field_sources,m.source_urls,m.number from metadata m join media_files f
                    on f.metadata_id=m.id where f.id=? and m.id=? and f.path=? collate nocase""",
                    (film["media"],film["meta"],film["staged"]))
    if records:
        number = records[0]["number"] or number
        names=set()
        for raw, take_values in zip(records[0], (True, False)):
            try:
                data=json.loads(raw or "{}")
                if isinstance(data,dict):
                    names.update(s for s in (data.values() if take_values else data.keys()) if isinstance(s,str) and s)
            except ValueError:
                pass
        scraped = "、".join(sorted(names)) or UNKNOWN
    receipt=publications.get(film["target"],{})
    if film["item"] and str(receipt.get("item"))==film["item"]:
        indexed=minute(receipt.get("firstObservedUtc"))
    return dict(number=number, origin=source, created=created, finished=finished, imported=imported, nativeId=native_id,
                scraped=scraped, indexed=indexed, original=original)
