"""Create an NTFS hard link without replacing a different existing file."""

from contextlib import contextmanager
import ctypes as c
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time


def safe_link(mode, source, target, file_id=None):
    if file_id and str(os.stat(source).st_ino) != str(file_id):
        return "identity-changed"
    if os.path.lexists(target):
        return "same" if os.path.samefile(source, target) else "conflict"
    if mode == "check":
        return "missing"
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        os.link(source, target)
    except FileExistsError:
        return "same" if os.path.samefile(source, target) else "conflict"
    return "linked"


def verify_origin(path, identity, history):
    if Path(history["path"]) != path or any(
            history[key] != identity[key] for key in ("fileId", "size", "created")):
        raise ValueError("IDENTITY_UNPROVEN：原入库授权不适用当前源文件或路径")


@contextmanager
def guarded_directory(path, *, create):
    from deletion_ntfs import fixed_parents

    if create and not path.parent.is_dir():
        existing = next(parent for parent in path.parents if parent.is_dir())
        with fixed_parents(existing / ".authorization"):
            path.parent.mkdir(parents=True, exist_ok=True)
            with fixed_parents(path):
                yield
    else:
        with fixed_parents(path):
            yield


def source_provider(state, asset, source, target, role):
    try:
        journal = json.loads((state/"download-intake.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise ValueError("IDENTITY_UNPROVEN：缺少已登记的入库操作") from error
    row = journal.get(asset) if isinstance(journal, dict) else None
    if not isinstance(row, dict) or row.get("key") != asset or Path(row.get("source") or "") != source:
        raise ValueError("IDENTITY_UNPROVEN：源路径与当前入库操作不匹配")
    if role == "published":
        expected = Path(row.get("target") or "")
    else:
        expected = Path(row.get("stagePath") or (Path(row.get("folder") or "")/source.name))
    if expected != target:
        raise ValueError("IDENTITY_UNPROVEN：目标路径与入库角色不匹配")
    return row.get("provider")


def source_proof(state, asset, source, identity, provider, bridge_root):
    if provider == "local-file":
        from manual_intake import local_authorization

        proof = local_authorization(state, asset, source, identity)
    elif provider == "thunder":
        from thunder_proofs import videos

        if not bridge_root:
            config = Path(__file__).with_name("settings.json")
            if config.is_file():
                bridge_root = json.loads(config.read_text(encoding="utf-8-sig")).get("thunderRoot")
        if not bridge_root:
            raise ValueError("IDENTITY_UNPROVEN：缺少受控桥接目录")
        entries = [entry for entry in videos(Path(bridge_root), asset)
                   if entry["key"] == asset and Path(entry["source"]) == source
                   and entry["size"] == identity["size"] and entry["bridgeNtfsFileId"] == identity["fileId"]]
        proof = entries[0].get("contentProof") if len(entries) == 1 else None
    elif provider == "native-thunder":
        from reconcile_intake import native_authorization

        proof = native_authorization(state, asset, source, identity)
    else:
        raise ValueError("IDENTITY_UNPROVEN：入库来源不受支持")
    algorithm = "sha512" if provider == "thunder" else "sha256"
    width = 128 if algorithm == "sha512" else 64
    if (not isinstance(proof, dict) or proof.get("provider") != provider
            or proof.get("algorithm") != algorithm or Path(proof.get("source") or "") != source
            or not isinstance(proof.get("operation"), str) or not proof["operation"]
            or not re.fullmatch(r"[a-f0-9]{%d}" % width, proof.get("digest") or "")):
        raise ValueError("IDENTITY_UNPROVEN：缺少可信的单文件内容证明")
    try:
        if datetime.fromisoformat(proof.get("timestamp")).utcoffset() is None:
            raise ValueError()
    except (ValueError, TypeError) as error:
        raise ValueError("IDENTITY_UNPROVEN：缺少单文件内容证明时间") from error
    return {key:proof[key] for key in ("provider","algorithm","digest","operation","timestamp","source")}


def source_digests(handle, size, algorithm):
    from deletion_ntfs import (CONTENT_CHUNK, CONTENT_SECONDS, MAX_CONTENT_BYTES, ContentVersionError,
                               content_sha, read_file, w)

    if algorithm == "sha256":
        digest = content_sha(handle, size)
        return digest, digest
    # Bridge validation needs both digests, but shares the exact same protected byte stream.
    if not 0 <= size <= MAX_CONTENT_BYTES:
        raise ContentVersionError("IDENTITY_UNPROVEN：超出内容核验读取预算")
    deadline = time.monotonic() + CONTENT_SECONDS
    sha256, sha512 = hashlib.sha256(), hashlib.sha512()
    buffer = c.create_string_buffer(min(CONTENT_CHUNK, max(1, size)))
    count = w.DWORD()
    remaining = size
    while remaining:
        if time.monotonic() >= deadline:
            raise ContentVersionError("IDENTITY_UNPROVEN：内容核验超时")
        if not read_file(handle, buffer, min(remaining, len(buffer)), c.byref(count), None):
            raise c.WinError(c.get_last_error())
        if not count.value:
            raise ContentVersionError("IDENTITY_UNPROVEN：内容核验提前读到文件结束")
        chunk = memoryview(buffer)[:count.value]
        sha256.update(chunk)
        sha512.update(chunk)
        remaining -= count.value
    if time.monotonic() >= deadline:
        raise ContentVersionError("IDENTITY_UNPROVEN：内容核验超时")
    return sha256.hexdigest(), sha512.hexdigest()


def authorized_link(source, target, state, asset, role, expected_inode=None, bridge_root=None, *, existing_only=False):
    """Verify live source bytes and hold both directory entries during completion."""
    from deletion_ntfs import (ContentVersionError, fixed_parents, opened,
                               require_final_path, safe)
    from deletion_provenance import event_file, finish, prepare, read_event, write_event

    source = safe(source)
    target = Path(target)
    if (not target.is_absolute() or not target.drive or target.drive.startswith("\\\\")
            or ":" in str(target)[2:] or ".." in target.parts):
        raise ValueError("IDENTITY_UNPROVEN：目标不是安全的本地路径")

    state = Path(state)
    path = event_file(state, asset, role)
    with fixed_parents(source), opened(source, content=True) as (handle, identity):
        provider = source_provider(state, asset, source, target, role)
        if (provider != "thunder" and expected_inode and expected_inode != "-"
                and str(source.stat().st_ino) != str(expected_inode)):
            raise ValueError("IDENTITY_UNPROVEN：源对象与接入凭证不一致")
        proof = source_proof(state, asset, source, identity, provider, bridge_root)
        event = read_event(state, asset, role)
        other = read_event(state, asset, "published" if role == "staged" else "staged")
        if event and (event["kind"] != "hardlink" or Path(event["path"]) != target):
            raise ValueError("IDENTITY_UNPROVEN：来源事件的操作或目标路径冲突")
        histories = [receipt["source"] for receipt in (event, other) if receipt is not None]
        for history in histories:
            verify_origin(source, identity, history)

        existing = os.path.lexists(target)
        legacy = event is None and existing
        if existing_only and not existing:
            raise ValueError("IDENTITY_UNPROVEN：待核验的既有目标已消失")
        if event and event["status"] == "COMPLETE" and not existing:
            raise ValueError("IDENTITY_UNPROVEN：已完成操作的目标已消失")

        digest, proof_digest = source_digests(handle, identity["size"], proof["algorithm"])
        if proof_digest != proof["digest"]:
            raise ContentVersionError("CONTENT_VERSION_MISMATCH：当前内容与原始来源证明不一致")
        if any(history["contentSha256"] != digest for history in histories):
            raise ContentVersionError("CONTENT_VERSION_MISMATCH：入库源内容与保存的来源凭证不一致")
        for history in histories:
            original = history.get("sourceProof")
            if original is not None and (not isinstance(original, dict) or any(
                    original.get(key) != proof[key] for key in ("provider","algorithm","digest","operation","source"))):
                raise ValueError("IDENTITY_UNPROVEN：原始来源操作与已保存的授权冲突")
        require_final_path(handle, source)
        if event is None and not legacy:
            event = prepare(asset, role, "hardlink",
                            {**identity, "contentSha256":digest, "sourceProof":proof}, target)
            write_event(path, event)

        create = not legacy and event["status"] == "PREPARED" and not existing_only
        with guarded_directory(target, create=create):
            if create:
                outcome = safe_link("link", source, target)
                if outcome not in ("same", "linked"):
                    raise ValueError("IDENTITY_UNPROVEN：目标已被不同文件占用")
            else:
                outcome = "same"
            with opened(target, content=True) as (target_handle, linked):
                if any(linked[key] != identity[key] for key in ("fileId", "size")):
                    raise ValueError("IDENTITY_UNPROVEN：目标文件对象已变化")
                require_final_path(handle, source)
                require_final_path(target_handle, target)
                if not legacy:
                    completed = finish(event, {**linked, "contentSha256": digest})
                    if event["status"] == "PREPARED":
                        write_event(path, completed)
                return outcome


def main(argv):
    if argv[0] not in ("authorized-link", "authorized-existing-link"):
        print(safe_link(*argv))
        return 0
    try:
        outcome = authorized_link(*argv[1:], existing_only=argv[0] == "authorized-existing-link")
    except (ValueError, OSError) as error:
        message = str(error)
        if not message.startswith(("IDENTITY_UNPROVEN", "CONTENT_VERSION_MISMATCH")):
            message = "IDENTITY_UNPROVEN：" + message
        print(json.dumps({"status": "error", "error": message}))
        return 1
    print(json.dumps({"status": outcome}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
