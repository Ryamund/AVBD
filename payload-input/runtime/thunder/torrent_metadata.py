"""Resolve v1 metadata without fetching payloads; verify pieces across file boundaries."""
import hashlib
import os
import re
import tempfile
import urllib.request
from pathlib import Path, PureWindowsPath
from urllib.parse import parse_qs, urlsplit

MAX_METADATA = 8 * 1024 * 1024


def safe_component(value):
    return (isinstance(value, str) and 0 < len(value) <= 240 and
            not re.search(r'[<>:"/\\|?*\x00-\x1f]', value) and
            not value.endswith((" ", ".")) and not PureWindowsPath(value).is_reserved())


def checked_info(raw, digest):
    import libtorrent as lt
    if not 0 < len(raw) <= MAX_METADATA:
        raise ValueError("torrent metadata size is out of bounds")
    info = lt.torrent_info(lt.bdecode(raw))
    if str(info.info_hashes().v1) != digest:
        raise ValueError("metadata does not match the submitted infohash")
    return info


def manifest(raw, digest, magnet):
    import libtorrent as lt
    torrent = checked_info(raw, digest)
    files = torrent.files()
    name = torrent.name()
    if not safe_component(name) or not 0 < files.num_files() <= 512:
        raise ValueError("unsupported torrent name or file count")
    entries, seen = [], set()
    for i in range(files.num_files()):
        parts = files.file_path(i).replace("\\", "/").split("/")
        if parts[0] == name and len(parts) > 1:
            parts = parts[1:]
        path = "/".join(parts)
        flags = files.file_flags(i)
        if (not all(map(safe_component, parts)) or path.casefold() in seen or
                flags & (lt.file_storage.flag_pad_file | lt.file_storage.flag_symlink)):
            raise ValueError("unsupported or ambiguous torrent file")
        seen.add(path.casefold())
        entries.append({"path": path, "size": files.file_size(i)})
    size = sum(f["size"] for f in entries)
    if size <= 0 or size != torrent.total_size():
        raise ValueError("inconsistent torrent size")
    return {"name": name, "size": size, "files": entries, "magnet": magnet,
            "generic": True, "single": files.num_files() == 1 and entries[0]["path"] == name}


def resolve(cache, digest, magnet):
    cache.mkdir(exist_ok=True)
    dest = cache / (digest + ".torrent")
    if dest.is_file():
        return manifest(dest.read_bytes(), digest, magnet)
    raw = None
    # Without publisher metadata the host supplies its torrent after resolving the magnet.
    for source in parse_qs(urlsplit(magnet).query).get("xs", []):
        if re.fullmatch(r"https://webtorrent\.io/torrents/[A-Za-z0-9_.-]+\.torrent", source):
            try:
                with urllib.request.urlopen(source, timeout=8) as response:
                    raw = response.read(MAX_METADATA + 1)
            except OSError:
                pass
            break
    if raw is None:
        # AVdb expects a numeric estimate. Zero is its unknown-size sentinel.
        # Only Xunlei's subsequently verified torrent can supply the file manifest.
        title = parse_qs(urlsplit(magnet).query).get("dn", [digest])[0]
        return {"name": title if safe_component(title) else digest, "size": 0, "magnet": magnet,
                "generic": True, "pending_metadata": True}
    return cache_metadata(cache, raw, digest, magnet)


def cache_metadata(cache, raw, digest, magnet):
    dest = cache / (digest + ".torrent")
    spec = manifest(raw, digest, magnet)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        except BaseException:
            output.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    return spec


class Pieces:
    def __init__(self, info):
        self.info = info
        self.index = self.used = 0
        self.digest = hashlib.sha1()

    def update(self, data):
        rest = memoryview(data)
        while rest:
            if self.index >= self.info.num_pieces():
                raise ValueError("excess payload bytes")
            expected = self.info.piece_size(self.index)
            chunk = rest[:expected - self.used]
            self.digest.update(chunk)
            self.used += len(chunk)
            rest = rest[len(chunk):]
            if self.used == expected:
                if self.digest.digest() != self.info.hash_for_piece(self.index):
                    raise ValueError("BitTorrent piece mismatch")
                self.index += 1
                self.used = 0
                self.digest = hashlib.sha1()

    def finish(self):
        if self.used or self.index != self.info.num_pieces():
            raise ValueError("incomplete payload")
