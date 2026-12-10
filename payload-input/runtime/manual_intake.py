"""Read native Thunder completion rows for the explicitly selected inbox only."""
import hashlib
import json
import os
import argparse
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from thunder_proofs import VIDEO, below


def identity_index(root):
    index = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        parent = Path(folder)
        dirs[:] = [name for name in dirs if below(root, parent / name)]
        for name in files:
            path = parent / name
            if path.suffix.lower() not in VIDEO or not below(root, path):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            index.setdefault((st.st_dev, str(st.st_ino), st.st_size, st.st_mtime_ns), []).append(path)
    return index


def native_tasks(db, root, issues=None, receipts=None, verify_moved=None):
    identities = None
    prefix = str(root).rstrip("\\").casefold()
    # Thunder stores some strings with trailing NULs. Match a whole directory component.
    base = "lower(rtrim(replace(substr(t.SavePath,1,length(t.SavePath)),'/','\\'),'\\'))"
    query = f"""SELECT t.TaskId,t.Name,t.SavePath,t.ResourceSize,t.CompletionTime,b.InfoId,
                (t.Url LIKE 'http://%' OR t.Url LIKE 'https://%'), t.TotalReceiveValidSize,
                CASE WHEN t.Url LIKE 'ed2k://|file|%' THEN t.Url ELSE '' END
                FROM TaskBase t LEFT JOIN BtTask b ON b.TaskId=t.TaskId
                WHERE ({base}=? OR instr({base},?||'\\')=1)
                  AND t.Status=8 AND t.CompletionTime>0"""
    for task, name, saved, size, done, info, http, received, ed2k in db.execute(query,(prefix,prefix)):
        saved=Path(saved.rstrip("\0")); name=name.rstrip("\0")
        def note(reason):
            if issues is not None:
                issues.append(dict(name=name,task=str(task),reason=reason,done=done/1000 if done>10**11 else done))
        if not saved.is_relative_to(root) or Path(name).name!=name or name in (".",".."):continue
        if size<=0 or size!=received:
            note("迅雷显示完成，但有效接收大小与任务大小不符")
            continue
        if info and len(info)==20:
            digest=info.hex()
            files=list(db.execute("""SELECT FileIndex,FilePath,FileName,FileSize,ReceivedSize,Status FROM BtFile
                                     WHERE BtTaskId=? AND Download=1 ORDER BY FileIndex""",(task,)))
            if not files or any(s!=received or status!=3 for _,_,_,s,received,status in files):
                note("迅雷已结束任务，但所选文件尚无完整接收证明")
                continue
        elif not info and (http or re.fullmatch(r"ed2k://\|file\|[^|]+\|" + str(size) + r"\|[a-f0-9]{32}\|/", ed2k.rstrip("\0"), re.I)):
            protocol = "http" if http else "ed2k"
            digest=hashlib.sha256(f"thunder-{protocol}/{task}/{done}".encode()).hexdigest()
            files=[(0,"",name,size,size,3)]
        else:
            note("当前来源缺少支持的任务完成证明")
            continue
        videos=[f for f in files if Path(f[2].rstrip("\0")).suffix.lower() in VIDEO]
        names=[str(Path(f[1].rstrip("\0"))/f[2].rstrip("\0")) for f in videos]
        for pos,(idx,_,_,length,_,_) in enumerate(videos):
            rel=Path(names[pos])
            if rel.is_absolute() or rel.drive or ".." in rel.parts or ":" in str(rel):continue
            paths=[saved/name/rel] if info else [saved/rel]
            if info:paths.append(saved/rel)
            matches=[p for p in dict.fromkeys(paths) if p.is_relative_to(root) and p.is_file() and below(root,p)]
            key = f"{digest}-{idx}"
            prior = (receipts or {}).get(key)
            if prior and prior.get("hostJob") == str(task) and prior.get("fileId"):
                signature = (root.stat().st_dev, prior["fileId"], length, prior["mtime"])
                def matches_prior(p):
                    st = p.stat()
                    return (st.st_dev, str(st.st_ino), st.st_size, st.st_mtime_ns) == signature
                matches = [p for p in matches if matches_prior(p)]
                if not matches:
                    if identities is None:
                        identities = identity_index(root)
                    matches = identities.get(signature, [])
            piece_stamp = None
            if not matches and not prior and info and verify_moved:
                if identities is None:
                    identities = identity_index(root)
                plausible = [p for sig, paths_for_id in identities.items() if sig[2] == length
                             for p in paths_for_id]
                for p in plausible:
                    st = p.stat()
                    if verify_moved(p, task, digest, idx, length):
                        matches.append(p)
                        piece_stamp = (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
            if len(matches)!=1:
                note("下载原件缺失或存在多个候选路径："+str(rel))
                continue
            source=matches[0]; st=source.stat()
            finished=done/1000 if done>10**11 else done
            if (st.st_size!=length or length<=0 or
                (piece_stamp != (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns) if piece_stamp else st.st_mtime>finished+2)):
                note("原件大小或最后写入时间与迅雷完成记录不一致："+str(rel))
                continue
            yield dict(key=key,hash=digest,source=str(source),size=length,provider="native-thunder",taskName=name,
                       fileId=str(st.st_ino),mtime=st.st_mtime_ns,hostJob=str(task),position=pos,siblings=names,
                       sizes=[f[3] for f in videos],hostDoneUtc=finished,manual=True,
                       verifiedUtc=datetime.now(timezone.utc).isoformat())


def local_receipts(state, completed):
    root=completed/"Manual"/"Local"
    for proof in (state/"local-imports").glob("*.json"):
        try:
            data=json.loads(proof.read_text(encoding="utf-8-sig"))
        except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("source"), str) or not data["source"]:
            continue
        source=Path(data["source"])
        if proof.stem!=data.get("hash") or source.parent!=root/proof.stem or not source.is_file() or not below(root,source):continue
        st=source.stat()
        if str(st.st_ino)!=data.get("fileId") or st.st_mtime_ns!=data.get("mtime") or st.st_size!=data.get("size"):continue
        if data.get("torrentHash"):
            data=dict(data,hash=data["torrentHash"])
        yield data


def local_authorization(state, asset, source, identity):
    """Retrieve the immutable content version captured when the import was registered."""
    digest = source.parent.name
    if (not re.fullmatch(r"[a-f0-9]{64}", digest)
            or source.parent.parent.name.casefold() != "local"
            or source.parent.parent.parent.name.casefold() != "manual"):
        raise ValueError("IDENTITY_UNPROVEN：本地来源不是已登记的导入路径")
    receipt_path = state/"local-imports"/(digest+".json")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise ValueError("IDENTITY_UNPROVEN：缺少原始本地导入凭证") from error
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("IDENTITY_UNPROVEN：原始本地导入凭证已损坏") from error
    if not isinstance(receipt, dict):
        raise ValueError("IDENTITY_UNPROVEN：原始本地导入凭证格式无效")
    original = receipt.get("originalIdentity")
    if (not isinstance(original, dict) or receipt.get("key") != asset
            or Path(receipt.get("source") or "") != source or receipt.get("hash") != digest
            or not receipt.get("originalSource") or original.get("asset") != asset
            or Path(original.get("path") or "") != Path(receipt["originalSource"])
            or not Path(receipt["originalSource"]).is_absolute()
            or not re.fullmatch(r"[a-f0-9]{32}", original.get("operation") or "")
            or original.get("contentSha256") != digest
            or any(original.get(key) != identity[key] for key in ("fileId", "size", "created"))
            or receipt.get("size") != identity["size"]):
        raise ValueError("IDENTITY_UNPROVEN：原始本地凭证、资产或文件对象不匹配")
    captured = original.get("capturedAt")
    try:
        if not isinstance(captured, str) or datetime.fromisoformat(captured).utcoffset() is None:
            raise ValueError()
    except ValueError as error:
        raise ValueError("IDENTITY_UNPROVEN：缺少原始本地凭证的可信时间") from error
    return {"provider":"local-file","algorithm":"sha256","digest":digest,
            "operation":original["operation"],"timestamp":captured,"source":str(source)}


def register_local(source, expected, cfg, *, member=None, display_number=""):
    completed=Path(cfg["completedRoot"])
    if not re.fullmatch(r"[a-fA-F0-9]{64}",expected):
        raise ValueError("Expected the known SHA-256 of the complete file")
    digest=expected.lower()
    if (not source.is_absolute() or source.drive.casefold()!=completed.drive.casefold() or
        not source.is_file() or not below(Path(source.anchor),source) or
        source.suffix.lower() not in VIDEO or ".." in source.parts or ":" in str(source)[2:]):
        raise ValueError("Select one regular video on the local media volume")
    root=completed/"Manual"/"Local"
    folder=root/digest
    # Check existing ancestors before creating anything underneath them.
    for p in (completed,completed/"Manual",root,folder):
        if p.exists() and not below(Path(source.anchor),p):raise ValueError("Unexpected link in import directory")
    from deletion_ntfs import content_sha, inspect, opened
    import uuid

    with opened(source, content=True) as (handle, identity):
        if content_sha(handle, identity["size"]) != digest:
            raise ValueError("SHA-256 mismatch")
        st = source.stat()
        name=source.name
        if display_number and display_number.casefold() not in name.casefold():
            if not re.fullmatch(r"[\w][\w. -]{0,74}",display_number):raise ValueError("Invalid film number")
            label=display_number+" - "+source.stem
            while len((label+source.suffix).encode("utf-16-le"))>510:label=label[:-1]
            name=label+source.suffix
        link=folder/name
        state=Path(cfg["state"])/"local-imports"
        state.mkdir(exist_ok=True)
        proof=state/(digest+".json")
        row=dict(key=digest+"-0",hash=digest,source=str(link),provider="local-file",size=st.st_size,
                 fileId=str(st.st_ino),mtime=st.st_mtime_ns,hostJob="",position=0,siblings=[name],sizes=[st.st_size],
                 manual=True,verifiedUtc=datetime.now(timezone.utc).isoformat())
        if member:
            row.update(member)
        if row.get("originalSource") and Path(row["originalSource"]) != source:
            raise ValueError("Selected source differs from the recorded original path")
        row["originalSource"] = str(source)
        row["originalIdentity"] = {**identity, "contentSha256": digest, "asset": row["key"],
                                   "operation": uuid.uuid4().hex, "capturedAt": row["verifiedUtc"]}
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf8",dir=state,delete=False) as f:
            json.dump(row,f);f.flush();os.fsync(f.fileno())
        try:
            try:os.link(f.name,proof)
            except FileExistsError:
                old=json.loads(proof.read_text("utf8"))
                link=Path(old["source"])
                if link.parent!=folder:raise ValueError("Existing receipt outside the approved directory")
                if link.is_file() and below(root,link):
                    live=link.stat()
                    if str(live.st_ino)==old["fileId"] and live.st_size==old["size"] and live.st_mtime_ns==old["mtime"]:
                        return link
                if old["fileId"]!=row["fileId"] or old["mtime"]!=row["mtime"]:
                    raise ValueError("Existing receipt changed; review before reimporting")
        finally:Path(f.name).unlink()
        folder.mkdir(parents=True,exist_ok=True)
        try:os.link(source,link)
        except FileExistsError:
            if not os.path.samefile(source,link):raise ValueError("Existing target belongs to another file")
        linked = inspect(link)
        if linked["fileId"] != identity["fileId"]:
            raise ValueError("Source object changed before linking")
        live=link.stat()
        if (live.st_ino,live.st_mtime_ns,live.st_size)!=(st.st_ino,st.st_mtime_ns,st.st_size):
            raise ValueError("Source changed before linking")
        return link


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="Import one explicitly selected complete local video using its known SHA-256")
    parser.add_argument("video",type=Path);parser.add_argument("sha256")
    args=parser.parse_args()
    print(register_local(args.video,args.sha256,json.loads(Path(__file__).with_name("settings.json").read_text("utf-8-sig"))))
