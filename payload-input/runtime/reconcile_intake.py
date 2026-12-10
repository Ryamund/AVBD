"""Reconcile project submissions with local completion records using file identity."""
import json
import hashlib
import os
import re
import sqlite3
import sys
from time import monotonic
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from thunder_proofs import VIDEO, below
from manual_intake import native_tasks, local_receipts


def read(path, default):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def database(p):
    return closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=3))


def native_database():
    return Path(os.environ["ProgramFiles(x86)"])/"Thunder Network/Thunder/Profiles/TaskDb.dat"


def manual_ready(cfg, native):
    """Fast event check. The full reconciliation still enforces identity and publication history."""
    root = Path(cfg["completedRoot"])/"Manual"/"Thunder"
    if not root.is_dir() or not native.is_file():
        return False
    state = Path(cfg["state"])
    receipts = read(state/"native-completion.json", {})
    seen = set(read(state/"download-intake.json", {})) | receipts.keys()
    for path in state.glob("confirmed-library-removal-*.json"):
        seen.update(row["key"] for row in read(path, []))
    with database(native) as db:
        return any(row["key"] not in seen or
                   (row["key"] in receipts and row["source"] != receipts[row["key"]]["source"])
                   for row in native_tasks(db, root, receipts=receipts))


def scan_receipt(cfg, folder, library_id, since):
    with database(Path(cfg["amaneData"])/"amane.db") as db:
        rows=db.execute("""SELECT id,created_at FROM tasks WHERE type='refresh' COLLATE NOCASE
            AND json_extract(payload,'$.library_id')=? AND json_extract(payload,'$.path')=? COLLATE NOCASE
            AND julianday(created_at)>=julianday(?) ORDER BY id DESC LIMIT 1""",
            (int(library_id),folder,since)).fetchone()
    return {"id":rows[0],"created":rows[1]} if rows else {}


def event_plan(cfg, native=None):
    """Admit current local/host proofs without scanning the library or opening downstream databases."""
    state = Path(cfg["state"])
    completed = Path(cfg["completedRoot"])
    manual = completed / "Manual" / "Thunder"
    native = native or native_database()
    result = dict(candidates=list(local_receipts(state, completed)), retry=[], refresh=[],
                  unconfirmed=[], manualIssues=[], cancelled=[])
    if native.is_file() and manual.is_dir():
        try:
            with database(native) as db:
                receipts = read(state/"native-completion.json", {})
                result["candidates"].extend(native_tasks(db, manual, result["manualIssues"], receipts))
        except (OSError, sqlite3.Error) as exc:
            result["manualIssues"].append({"reason": type(exc).__name__})
    return result


def clean(s):
    return (s or "").rstrip("\x00")


NATIVE_PROOF_VERSION = 1
PIECE_ALGORITHM = "torrent-v1-pieces"


def native_proof_path(state, asset, source=None):
    if not re.fullmatch(r"[a-f0-9]{40}-[0-9]+", asset):
        raise ValueError("IDENTITY_UNPROVEN：原生任务不是可核验的 v1 BT 成员")
    suffix = "" if source is None else "-move-" + hashlib.sha256(
        os.path.normcase(str(source)).encode("utf-8")).hexdigest()
    return Path(state) / "native-piece-proofs" / (asset + suffix + ".json")


def read_native_proof(path, asset):
    record = read(path, None)
    if record is None:
        return None
    if (not isinstance(record, dict) or record.get("version") != NATIVE_PROOF_VERSION
            or record.get("asset") != asset
            or record.get("provider") != "native-thunder" or record.get("proofSource") != PIECE_ALGORITHM
            or record.get("algorithm") != "sha256"
            or record.get("infoHash") != asset.split("-")[0]
            or record.get("index") != int(asset.split("-")[1])
            or not re.fullmatch(r"[a-f0-9]{64}", record.get("digest", ""))
            or not re.fullmatch(r"[a-f0-9]+:[a-f0-9]{32}", record.get("fileId", ""))
            or not record.get("task") or not record.get("timestamp") or not record.get("source")
            or record.get("operation") != f"native-thunder:{record.get('task')}:{record.get('index')}"):
        raise ValueError("IDENTITY_UNPROVEN：原生 BT 内容凭证格式无效")
    return record


def native_authorization(state, asset, source, identity):
    """Read the historical proof; the protected consumer must compare current file bytes."""
    source = Path(source)
    original = read_native_proof(native_proof_path(state, asset), asset)
    if original is None:
        raise ValueError("IDENTITY_UNPROVEN：没有经分片校验的原生文件内容凭证")
    if Path(original["source"]) == source:
        record = original
    else:
        record = read_native_proof(native_proof_path(state, asset, source), asset)
        if (record is None or Path(record["source"]) != source
                or any(record[field] != original[field] for field in
                       ("operation", "infoHash", "task", "index", "fileId", "size", "created", "digest"))):
            raise ValueError("IDENTITY_UNPROVEN：原生文件路径变化无有效来源事件")
    if any(record[field] != identity[field] for field in ("fileId", "size", "created")):
        raise ValueError("IDENTITY_UNPROVEN：原生内容凭证与当前文件对象不一致")
    return {field: record[field] for field in
            ("algorithm", "digest", "provider", "operation", "timestamp", "source", "proofSource")}


def torrent_identity(source, seed, digest, index, size, cfg, directory, *, deadline=None):
    """Verify complete v1 pieces and hash the same protected file bytes once."""
    import ctypes
    from time import monotonic
    from deletion_ntfs import (
        CONTENT_CHUNK, CONTENT_SECONDS, MAX_CONTENT_BYTES, fixed_parents, opened, read_file,
        require_final_path, safe, w,
    )

    metadata = Path(clean(seed))
    if (not metadata.is_file() or metadata.parent.resolve() != directory.resolve()
            or metadata.stat().st_size > 8 * 1024 * 1024
            or not 0 < size <= MAX_CONTENT_BYTES):
        return None
    metadata = safe(metadata)
    sys.path.insert(0, str(Path(cfg["thunderRoot"]) / "dependencies"))
    try:
        import libtorrent as lt
    finally:
        sys.path.pop(0)
    # Bound the seed read independently of a previous stat; a replacement must
    # still have the exact v1 InfoHash from the confirmed native task.
    with metadata.open("rb") as stream:
        seed_bytes = stream.read(8 * 1024 * 1024 + 1)
    if len(seed_bytes) > 8 * 1024 * 1024:
        return None
    metadata_tree = lt.bdecode(seed_bytes)
    if lt.bencode(metadata_tree) != seed_bytes:
        return None
    info = metadata_tree[b"info"]
    if (b"length" in info) == (b"files" in info):
        return None
    if hashlib.sha1(lt.bencode(info)).hexdigest() != digest:
        return None
    lengths = [row[b"length"] for row in info[b"files"]] if b"files" in info else [info[b"length"]]
    if (not 0 <= index < len(lengths) or lengths[index] != size
            or any(type(length) is not int or length < 0 for length in lengths)):
        return None
    piece, hashes = info[b"piece length"], info[b"pieces"]
    if type(piece) is not int or piece <= 0 or not isinstance(hashes, bytes):
        return None
    total = sum(lengths)
    start = sum(lengths[:index])
    end = start + size
    if len(hashes) != 20 * ((total + piece - 1) // piece):
        return None
    # Read only pieces wholly covered by this file. A short final torrent
    # piece is verifiable if this file reaches the end of the torrent.
    if start % piece or (end % piece and end != total):
        return None
    limit = min(deadline, monotonic() + CONTENT_SECONDS) if deadline else monotonic() + CONTENT_SECONDS
    path = safe(source)
    with fixed_parents(path), opened(path, content=True) as (handle, identity):
        if identity["size"] != size:
            return None
        version = hashlib.sha256()
        buffer = ctypes.create_string_buffer(min(CONTENT_CHUNK, size))
        count = w.DWORD()
        remaining = size
        for number in range(start // piece, (end - 1) // piece + 1):
            page = hashlib.sha1()
            piece_remaining = min(piece, remaining)
            while piece_remaining:
                if monotonic() >= limit:
                    raise ValueError("IDENTITY_UNPROVEN：原生 BT 分片校验超过读取时限")
                if not read_file(handle, buffer, min(piece_remaining, len(buffer)), ctypes.byref(count), None):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not count.value:
                    return None
                data = memoryview(buffer)[:count.value]
                page.update(data)
                version.update(data)
                piece_remaining -= count.value
                remaining -= count.value
            if page.digest() != hashes[20 * number:20 * (number + 1)]:
                return None
        if remaining or monotonic() >= limit:
            return None
        require_final_path(handle, path)
        return {**identity, "digest": version.hexdigest(),
                "seedSha256": hashlib.sha256(seed_bytes).hexdigest()}


def store_native_proof(path, record):
    # No replacement of a previous authority. Windows rename either publishes
    # this complete file or signals a conflicting concurrent publication.
    from tempfile import NamedTemporaryFile

    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as stream:
        temporary = Path(stream.name)
        json.dump(record, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temporary.rename(path)
    except FileExistsError:
        saved = read_native_proof(path, record["asset"])
        if any(saved.get(field) != record[field] for field in
               ("operation", "source", "fileId", "size", "created", "digest")):
            raise ValueError("IDENTITY_UNPROVEN：存在不同的原生来源凭证")
    finally:
        temporary.unlink(missing_ok=True)


class NativePieceProofs:
    """Checked completion metadata can request a proof, never stand in for one."""

    def __init__(self, state, cfg, native, deadline):
        self.state = state
        self.cfg = cfg
        self.directory = native.parent / "Torrents"
        self.deadline = deadline
        self.provisional = {}

    def attest(self, source, task, digest, index, size, seed, *, publish=True):
        from deletion_ntfs import inspect
        from time import monotonic

        asset = f"{digest}-{index}"
        try:
            path = native_proof_path(self.state, asset)
            original = read_native_proof(path, asset)
            identity = inspect(source)
            if original is not None:
                if (original["task"] != str(task)
                        or any(original[field] != identity[field] for field in ("fileId", "size", "created"))):
                    return False
                if Path(original["source"]) == source:
                    return True
                path = native_proof_path(self.state, asset, source)
                if path.is_file():
                    native_authorization(self.state, asset, source, identity)
                    return True
                if os.path.lexists(original["source"]):
                    return False
            candidate = (str(task), asset, source)
            observed = self.provisional.pop(candidate, None)
            if observed is None:
                if monotonic() >= self.deadline:
                    return False
                observed = torrent_identity(source, seed, digest, index, size, self.cfg,
                                            self.directory, deadline=self.deadline)
            if (observed is None
                    or any(observed[field] != identity[field] for field in ("fileId", "size", "created"))
                    or (original is not None and observed["digest"] != original["digest"])):
                return False
            record = dict(version=NATIVE_PROOF_VERSION, asset=asset, infoHash=digest, index=index, task=str(task),
                          operation=f"native-thunder:{task}:{index}", provider="native-thunder",
                          algorithm="sha256", proofSource=PIECE_ALGORITHM,
                          timestamp=datetime.now(timezone.utc).isoformat(),
                          source=observed["path"], fileId=observed["fileId"], size=observed["size"],
                          created=observed["created"], digest=observed["digest"], seedSha256=observed["seedSha256"])
            if publish:
                store_native_proof(path, record)
            else:
                # native_tasks can probe multiple possible moved files. Only
                # its uniquely selected row can be admitted/persisted.
                self.provisional[candidate] = observed
            return True
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError, AttributeError, sqlite3.Error):
            return False

    def attest_task(self, db, source, task, digest, index, size, *, publish=True):
        if not re.fullmatch(r"[a-f0-9]{40}", digest):
            return False
        row = db.execute("SELECT InfoId,SeedFile FROM BtTask WHERE TaskId=?", (task,)).fetchone()
        if not row or row[0] != bytes.fromhex(digest) or not row[1]:
            return False
        return self.attest(source, task, digest, index, size, row[1], publish=publish)

    def admit(self, db, row):
        asset, task, source = row["key"], row["hostJob"], Path(row["source"])
        digest, index = asset.rsplit("-", 1)
        return self.attest_task(db, source, task, digest, int(index), row["size"])


def plan(cfg,native=None, use_amane=True):
    # Leave time for other reconciliation work and the existing 35 s CLI cap.
    proof_deadline = monotonic() + 27
    state=Path(cfg["state"])
    config=read(state/"download-intake-config.json",{})
    stage=Path(config["stageRoot"]); library=Path(config["publishRoot"])
    roots=[stage,Path(cfg["completedRoot"]),Path(cfg["thunderRoot"])/"Completed"]
    journal=read(state/"download-intake.json",{})
    history=read(state/"task-history.json",{})
    removals=[r for path in state.glob("confirmed-library-removal-*.json") for r in read(path,[])]
    denied={r["key"] for r in removals} | set(read(state/"film-removals.json",{}))
    def identity(path):
        st=path.stat()
        return st.st_dev,st.st_ino
    handled={identity(Path(r["source"])) for r in [*journal.values(),*removals]
             if r.get("source") and Path(r["source"]).is_file()}
    active_files={identity(Path(r["source"])) for r in [*journal.values(),*removals]
                  if r.get("stage") not in ("review","excluded") and r.get("source") and Path(r["source"]).is_file()}
    old={r["hash"]:r for r in read(state/"verified-historical-films.json",[])}
    refresh=set();retry=[];candidates=[];pending=[];manual_issues=[]
    receipts = read(state/"native-completion.json", {})
    with database(Path(cfg["embyData"])/"data/library.db") as db:
        indexed={Path(p) for p, in db.execute("select Path from MediaItems where Type=5 and Path is not null")}
    linked={identity(p):p for p in library.rglob("*") if p.suffix.lower() in VIDEO and below(library,p) and p.is_file()}
    for key,row in journal.items():
        if key in denied or row.get("stage")!="done" or not row.get("target"):continue
        target=Path(row["target"]);source=Path(row["source"])
        if not target.is_relative_to(library) or not source.is_file():continue
        if target.exists():
            if target not in indexed and os.path.samefile(source,target):refresh.add(str(target))
        elif row.get("selection",{}).get("decision")=="main" or row.get("userDecision")=="main":
            retry.append(key)
    with database(Path(cfg["avdbDatabase"])) as db:
        submissions={key[7:]:num for key,num in db.execute("select resource_key,number from download_log where status='submitted' and resource_key like 'magnet:%'")}
    staged={}
    if use_amane:
        with database(Path(cfg["amaneData"])/"amane.db") as db:
            for path,size,number in db.execute("select f.path,f.size,m.number from media_files f join metadata m on f.metadata_id=m.id"):
                p=Path(path)
                if p.is_relative_to(stage):staged.setdefault((number,size),[]).append(p)
    native=native or native_database()
    piece_proofs=NativePieceProofs(state,cfg,native,proof_deadline)
    def admit_manual(row):
        key=row["key"]
        from task_history import provider
        if provider(row)+":"+row["hash"] in history:return
        if key in denied:return
        if key in journal:
            prior = journal[key]
            from download_instance import bind,allowed
            bind(cfg,row)
            if (prior.get('stage')!='done' and prior.get('downloadInstanceKey') and row.get('downloadInstanceKey') and
                (row['downloadInstanceKey']!=prior['downloadInstanceKey'] or row.get('downloadInstanceGeneration')!=prior.get('downloadInstanceGeneration')) and
                not allowed(cfg,dict(key=prior['downloadInstanceKey'],taskGeneration=prior['downloadInstanceGeneration']))):
                candidates.append(row)
                return
            if (row.get("manual") and row["provider"] == "native-thunder" and
                prior.get("fileId") == row["fileId"] and prior.get("mtime") == row["mtime"] and
                (prior.get("source") != row["source"] or
                 (prior.get("stage") == "review" and not prior.get("taskName") and not prior.get("userDecision")))):
                candidates.append(row)
            return
        inode=identity(Path(row["source"]))
        if inode in handled and (row["provider"]!="local-file" or inode in active_files):return
        if inode in linked:
            # A newly discovered alias does not provide publication authority.
            return
        handled.add(inode)
        candidates.append(row)
    manual_root=Path(cfg["completedRoot"])/"Manual"/"Thunder"
    for record in local_receipts(state,Path(cfg["completedRoot"])):admit_manual(record)
    if native.exists():
        with database(native) as db:
            if manual_root.is_dir():
                def verify_moved(source, task, digest, index, size):
                    return piece_proofs.attest_task(db,source,task,digest,index,size,publish=False)
                for record in native_tasks(db,manual_root,manual_issues,receipts,verify_moved):
                    if record["key"] in denied:
                        continue
                    if piece_proofs.admit(db,record):
                        admit_manual(record)
                    else:
                        manual_issues.append(dict(name=record["taskName"], task=record["hostJob"],
                            reason="IDENTITY_UNPROVEN：缺少原生下载单文件内容凭证",
                            done=record["hostDoneUtc"]))
            for h,number in submissions.items():
                if "th:"+h in history:continue
                if not re.fullmatch(r"[a-fA-F0-9]{40}",h):continue
                from download_instance import find,allowed
                try:
                    if not allowed(cfg,find(cfg,digest=h)):continue
                except ValueError:pass
                tasks=db.execute("""select t.TaskId,t.SavePath,t.Name,t.CompletionTime,b.SeedFile from BtTask b join TaskBase t on t.TaskId=b.TaskId
                    where b.InfoId=? and t.Status=8 and t.CompletionTime>0""",(bytes.fromhex(h),)).fetchall()
                if len(tasks)!=1:continue
                task,save,name,completed,seed=tasks[0]
                files=list(db.execute("select FileIndex,FilePath,FileName,FileSize,ReceivedSize,Download,Status from BtFile where BtTaskId=? order by FileIndex",(task,)))
                videos=[f for f in files if Path(clean(f[2])).suffix.lower() in VIDEO]
                for pos,(idx,folder,filename,size,received,selected,status) in enumerate(videos):
                    key=f"{h}-{idx}"
                    recorded=journal.get(key)
                    if recorded and recorded.get('downloadInstanceKey'):
                        from download_instance import find,allowed
                        current=find(cfg,digest=h,host=str(task))
                        if (current['key']!=recorded['downloadInstanceKey'] or current['taskGeneration']!=recorded.get('downloadInstanceGeneration')) and not allowed(cfg,dict(key=recorded['downloadInstanceKey'],taskGeneration=recorded['downloadInstanceGeneration'])):
                            recorded=None
                    if key in denied or not(selected and status==3 and size==received and size>0):continue
                    if recorded and (recorded.get("provider")!="native-thunder"
                            or recorded.get("stage") in ("done","excluded","archived-user")
                            or not recorded.get("source")):continue
                    original=Path(clean(save))/clean(name)/clean(folder)/clean(filename)
                    paths=[original,*staged.get((number,size),[])]
                    receipt=old.get(h,{})
                    if receipt.get("source"):paths.append(Path(receipt["source"]))
                    if recorded:
                        paths=[Path(recorded["source"])]
                    for source in dict.fromkeys(paths):
                        if ".." in source.parts or not source.is_file() or not any(below(root,source) for root in roots):continue
                        st=source.stat()
                        if identity(source) in handled and not recorded:break
                        if st.st_size!=size:continue
                        # Direct matches and previously moved paths both need
                        # proof. Neither a timestamp nor an old bool can grant it.
                        if not piece_proofs.attest(source,task,h,idx,size,seed):
                            pending.append(key)
                            continue
                        if recorded:
                            break
                        target=library/source.relative_to(stage) if source.is_relative_to(stage) else library/key/source.name
                        if identity(source) in linked:target=linked[identity(source)]
                        if target.is_file() and os.path.samefile(target,source):
                            # First publication requires an authorised receipt.
                            # Previously published items are handled by the journal loop.
                            pending.append(key)
                            break
                        if target.exists():
                            pending.append(key);break
                        siblings=[clean(f[2]) for f in videos];siblings[pos]=source.name
                        candidates.append(dict(key=key,hash=h,source=str(source),size=size,provider="native-thunder",
                            fileId=str(st.st_ino),mtime=st.st_mtime_ns,hostJob=str(task),position=pos,siblings=siblings,
                            sizes=[f[3] for f in videos],hostDoneUtc=completed,verifiedUtc=datetime.now(timezone.utc).isoformat()))
                        break
    from task_history import cancellations
    cancelled=cancellations(cfg,history)
    for item in cancelled:item["name"]=submissions.get(item["hash"]) or item["hash"]
    from download_instance import candidate
    candidates=[accepted for r in candidates if (accepted:=candidate(cfg,r))]
    return dict(candidates=candidates,retry=retry,refresh=sorted(refresh),unconfirmed=sorted(set(pending)),manualIssues=manual_issues,cancelled=cancelled)


if __name__=="__main__":
    cfg=read(Path(__file__).with_name("settings.json"),{})
    if sys.argv[1:2] == ["--manual-ready"]:
        print(json.dumps(manual_ready(cfg, native_database())))
    elif sys.argv[1:2] == ["--scan-receipt"]:
        print(json.dumps(scan_receipt(cfg,*sys.argv[2:])))
    elif sys.argv[1:2] == ["--events"]:
        print(json.dumps(event_plan(cfg)))
    else:
        print(json.dumps(plan(cfg, use_amane="--without-amane" not in sys.argv[1:])))
