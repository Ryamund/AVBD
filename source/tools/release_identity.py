"""Deterministic, relocatable release file identity primitives; no deployment."""
import hashlib
import json
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath

def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()

def sha256(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')

def relative_name(name):
    part = PurePosixPath(name)
    if (not part.parts or part.is_absolute() or part.as_posix() != name or
            '\\' in name or ':' in name or '..' in part.parts or
            any(x.endswith(('.', ' ')) for x in part.parts)):
        raise ValueError('invalid relative path: ' + name)
    return part

def reject_link(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError('symbolic or reparse path not allowed: ' + str(path))

def resolve_relative(root, name):
    part = relative_name(name)
    root = root.resolve()
    candidate = root
    for component in part.parts:
        candidate = candidate / component
        if candidate.exists() or candidate.is_symlink():
            reject_link(candidate)
    path = candidate.resolve()
    if not path.is_relative_to(root):
        raise ValueError('path outside root')
    return path

def manifest(root, paths):
    """Caller supplies reviewed explicit inputs; unknown files cannot be omitted silently."""
    root = Path(root)
    result = {}
    seen = set()
    for name in sorted(paths):
        if name.casefold() in seen:
            raise ValueError('duplicate path: ' + name)
        seen.add(name.casefold())
        path = resolve_relative(root, name)
        if not path.is_file():
            raise ValueError('missing file: ' + name)
        result[name] = sha256(path)
    return result

def manifest_digest(files):
    return digest_bytes(canonical(files))

def verify(root, files, expected):
    if not re.fullmatch('[a-f0-9]{64}', expected):
        raise ValueError('invalid digest')
    if manifest_digest(files) != expected or manifest(root, files) != files:
        raise ValueError('file identity changed')

def write_archive(path, root, record, readme):
    """Archive only the declared payload. Its hash belongs in the outer trace."""
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr('README.md', readme)
        archive.writestr('identity.json', canonical(record))
        for name in record['files']:
            archive.write(resolve_relative(root, name), 'payload/' + name)

def verify_rollback(path, build_id, source_digest, payload_digest, expected_zip_sha):
    path = Path(path)
    if not path.is_file() or sha256(path) != expected_zip_sha:
        raise ValueError('archive missing or ZIP digest mismatch: ' + path.name)
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len({name.casefold() for name in names}):
            raise ValueError('duplicate archive entry')
        record = json.loads(archive.read('identity.json'))
        if (record['buildId'], record['sourceDigest'], record['payloadDigest']) != (build_id, source_digest, payload_digest):
            raise ValueError('rollback identity mismatch')
        files = record['files']
        if manifest_digest(files) != payload_digest:
            raise ValueError('rollback payload digest mismatch')
        if set(names) != {'README.md', 'identity.json'} | {'payload/' + n for n in files}:
            raise ValueError('rollback file set mismatch')
        archive.read('README.md')  # also check its CRC
        for name, expected in files.items():
            relative_name(name)
            with archive.open('payload/' + name) as payload:
                if hashlib.file_digest(payload, 'sha256').hexdigest() != expected:
                    raise ValueError('rollback file digest mismatch: ' + name)
    return record
