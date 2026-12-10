"""Reuse metadata from the AVdb submission for a matching project download."""

import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from amane.plugin import FilmSourcePlugin, FilmSourceProvider, MediaMetadata, SourceCapability, SourceDescriptor


JOURNAL = Path(r"D:\Applications\AVBD-ControlCenter\state\download-intake.json")
DATABASE = Path(r"D:\DockerData\AVdb\data\avdb.db")


def lookup(number, journal=JOURNAL, database=DATABASE):
    number = number.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)+", number):
        return None
    parts = [re.escape(p) for p in number.split("-")]
    fc2 = re.fullmatch(r"FC2-(?:PPV-)?(\d+)", number)
    aliases = (number,) if not fc2 else tuple("FC2"+sep+fc2[1] for sep in ("-","-PPV-","PPV-"))
    pattern = r"FC2[-_ ]?(?:PPV[-_ ]?)?"+fc2[1] if fc2 else r"[-_ ]?".join(parts)
    marker = re.compile(r"(?<![A-Z0-9])" + pattern + r"(?![A-Z0-9])", re.I)
    try:
        records = json.loads(journal.read_text(encoding="utf-8-sig"))
        hashes = set()
        for key, item in records.items():
            digest = key.split("-")[0]
            if (re.fullmatch(r"[0-9a-f]{40,64}-[0-9]+", key) and item.get("hash") == digest
                    and marker.search(Path(item.get("source") or "").stem)):
                hashes.add(digest)
        rows = []
        marks = ",".join("?" for _ in aliases)
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1) as db:
            for digest in hashes:
                rows.extend(db.execute(
                    f"SELECT title,preview_images FROM download_log WHERE number COLLATE NOCASE IN ({marks}) "
                    "AND resource_key=? AND status='submitted' AND title IS NOT NULL ORDER BY id DESC",
                    (*aliases, "magnet:" + digest)))
            if not rows:
                rows = db.execute(f"SELECT title,preview_images FROM article WHERE number COLLATE NOCASE IN ({marks}) AND title IS NOT NULL", aliases).fetchall()
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise RuntimeError("AVdb 本机记录读取失败") from exc
    titles = {title.strip() for title, _ in rows if title and title.strip()}
    if len(titles) != 1:
        if titles:
            raise ValueError("AVdb 同编号存在不同标题，无法唯一匹配")
        return None
    # Only the existing AVdb local cover proxy, with a known public cover host.
    for _, image in rows:
        if not image:
            continue
        proxy = urlsplit(image)
        source = urlsplit(parse_qs(proxy.query).get("url", [""])[0])
        if (not proxy.netloc and not proxy.scheme and proxy.path == "/api/v1/img-proxy/"
                and source.scheme == "https" and source.netloc == "tp.spfcas.com" and "/covers/" in source.path):
            return titles.pop(), ["http://127.0.0.1:8000" + image]
    return titles.pop(), []


class DownloadSource(FilmSourceProvider):
    async def fetch(self, query, options=None):
        match = lookup(query.number)
        if match:
            title, covers = match
            return MediaMetadata(number=query.number, title=title, poster_urls=covers)
        return None


class Plugin(FilmSourcePlugin):
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(id="avbd.download-record", name="AVBD 本机下载记录", version="1.0.0",
                                capabilities=frozenset({SourceCapability.FILM_METADATA}))

    def build(self, context, config):
        return DownloadSource()
