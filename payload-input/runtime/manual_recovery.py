"""On-demand recovery for one selected downloader task. No download creation calls."""
import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import nullcontext
from pathlib import Path

from manual_intake import local_receipts, native_tasks, register_local
from reconcile_intake import clean, database, native_database, read
from thunder_proofs import VIDEO, below, videos


class MissingAdjacentFile(ValueError):
    pass


def same(a, b):
    try:
        return os.path.samefile(a, b)
    except (OSError, TypeError):
        return False


def new_members(cfg, rows):
    state=Path(cfg["state"])
    journal=read(state/"download-intake.json",{})
    known=[Path(r["source"]) for r in journal.values() if r.get("source")]
    known.extend(p for p in Path(cfg["libraryRoot"]).rglob("*") if p.suffix.lower() in VIDEO)
    identities=set()
    for p in known:
        try:st=p.stat()
        except FileNotFoundError:continue
        identities.add((st.st_dev,st.st_ino))
    result=[]
    for r in rows:
        st=Path(r["source"]).stat()
        identity=(st.st_dev,st.st_ino)
        if r["key"] not in journal and identity not in identities:
            result.append(r["key"])
            identities.add(identity)
    return result


def context(cfg, provider, digest, key, item):
    state = Path(cfg["state"])
    root = Path(cfg["thunderRoot"])
    rows = read(state/"download-intake.json", {})
    records = [r for k, r in rows.items() if k == key or (key == digest and k.rpartition("-")[0] == digest)]
    history = [r for r in read(state/"verified-historical-films.json", []) if r["hash"] == digest]
    sources = [Path(r["source"]) for r in records + history if r.get("source")]
    targets = set()
    library = Path(cfg["libraryRoot"])
    if item:
        with database(Path(cfg["embyData"])/"data/library.db") as db:
            hit = db.execute("select Path from MediaItems where Id=? and Type=5", (item,)).fetchone()
            if hit and hit[0] and Path(hit[0]).is_relative_to(library):
                p = Path(hit[0])
                if any(same(p, s) for s in sources):
                    targets.add(p)
    for r in records + history:
        if r.get("target") and same(r["target"],r["source"]):
            targets.add(Path(r["target"]))
    dirs = [Path(r["originalSource"]).parent for r in records if r.get("originalSource")] + [p.parent for p in sources]
    files = []
    native = None
    job = None
    seed = None
    native_available = native_database().is_file() if provider=="th" else False
    if provider == "th":
        with database(root/"Data/tasks.sqlite") as db:
            job=db.execute("select j.folder,j.worker_id,j.state,r.spec from jobs j left join resolved r on r.hash=j.infohash where j.infohash=?", (digest,)).fetchone()
        if job:
            dirs.insert(0,Path(job[0]))
            files=json.loads(job[3] or "{}").get("files",[])
        seed=root/"Data/metadata"/(digest+".torrent")
        host=job[1] if job else next((r.get("hostJob") for r in records+history if str(r.get("hostJob","")).isdigit()),None)
        with (database(native_database()) if native_available else nullcontext(None)) as db:
            where="b.InfoId=?" if not host else "t.TaskId=?"
            arg=bytes.fromhex(digest) if not host else host
            matches=db.execute(f"""select t.TaskId,t.Status,t.ResourceSize,t.TotalReceiveValidSize,t.SavePath,t.Name,b.InfoId,b.SeedFile
                from TaskBase t left join BtTask b on b.TaskId=t.TaskId where {where}""",(arg,)).fetchall() if db else []
            if len(matches)==1:
                n=matches[0]
                if n[6] and n[6].hex()!=digest or job and Path(clean(n[4]))!=Path(job[0]):
                    raise ValueError("迅雷任务身份或保存目录发生变化，请核对任务")
                native=n
                dirs.insert(0,Path(clean(n[4])))
                if n[7] and Path(clean(n[7])).parent==native_database().parent/"Torrents" and not seed.is_file():
                    seed=Path(clean(n[7]))
                if not files and n[6]:
                    files=[dict(path=str(Path(clean(p))/clean(f)),size=s,index=i) for i,p,f,s in
                           db.execute("select FileIndex,FilePath,FileName,FileSize from BtFile where BtTaskId=? order by FileIndex",(n[0],))]
    trusted=[Path(cfg["completedRoot"]),root/"Incomplete",root/"Completed"]
    if provider=="local":
        trusted.extend(Path(r["originalSource"]).parent for r in records if r.get("originalSource")
                       and same(r["source"],r["originalSource"]))
    if provider=="local":
        trusted.extend(Path(r["originalSource"]).parent for r in records if r.get("originalSource")
                       and same(r["source"],r["originalSource"]))
    folder=next((p for p in dirs if p.is_dir() and any((p==r or p.is_relative_to(r)) and below(Path(p.anchor),p) for r in trusted)),None)
    return dict(records=records,sources=sources,targets=[str(p) for p in targets if p.is_file() and below(library,p)],
                folder=str(folder or ""),files=files,native=native,native_available=native_available,job=job,seed=seed)


def torrent_files(seed, digest, cfg):
    sys.path.insert(0,str(Path(cfg["thunderRoot"])/"dependencies"))
    import libtorrent as lt
    if seed.stat().st_size > 8*1024*1024:
        raise ValueError("种子过大，无法验证")
    info=lt.bdecode(seed.read_bytes())[b"info"]
    if hashlib.sha1(lt.bencode(info)).hexdigest()!=digest:
        raise ValueError("种子与下载任务哈希不符")
    files=[]
    for entry in info.get(b"files",[{b"path":[info[b"name"]],b"length":info.get(b"length") }]):
        parts=[p.decode("utf8") for p in entry.get(b"path.utf-8",entry[b"path"])]
        if any(not p or Path(p).name!=p or p in (".","..") or ":" in p for p in parts):
            raise ValueError("种子文件路径无效")
        files.append(dict(path=str(Path(*parts)),size=entry[b"length"]))
    return files,info


def verify_pieces(path,index,files,info):
    # Boundary pieces may include bytes from adjacent members of a multi-file torrent.
    length=info[b"piece length"]
    if not 0<length<=64*1024*1024: raise ValueError("种子分片大小无效")
    offsets=[0]
    for f in files:offsets.append(offsets[-1]+f["size"])
    start,end=offsets[index:index+2]
    parent=path.parent
    for part in Path(files[index]["path"]).parts[:-1]:parent=parent.parent
    checksum=hashlib.sha256()
    member=index
    first,last=start//length,(end-1)//length
    while member and offsets[member]>first*length: member-=1
    streams={}
    try:
        for piece in range(first,last+1):
            lo,hi=piece*length,min((piece+1)*length,offsets[-1])
            actual=hashlib.sha1()
            while lo<hi:
                while offsets[member+1]<=lo: member+=1
                source=path if member==index else parent/files[member]["path"]
                if member not in streams:
                    if not source.is_file() or not below(Path(path.anchor),source) or source.stat().st_size!=files[member]["size"]:
                        raise MissingAdjacentFile("缺少跨文件分片所需的相邻原件，可提供该完整成员的独立 SHA-256")
                    streams[member]=source.open("rb")
                    streams[member].seek(lo-offsets[member])
                n=min(hi,offsets[member+1])-lo
                buf=streams[member].read(n)
                if len(buf)!=n: raise ValueError("文件在核验期间发生变化")
                actual.update(buf)
                if member==index:checksum.update(buf)
                lo+=n
            if actual.digest()!=info[b"pieces"][piece*20:(piece+1)*20]:
                raise ValueError("视频与该任务的种子分片校验不符")
    finally:
        for s in streams.values():s.close()
    return checksum.hexdigest()


def register(cfg,c,provider,digest,key,path,expected):
    if not path.is_absolute() or path.drive.casefold()!=Path(cfg["completedRoot"]).drive.casefold() or not path.is_file() or not below(Path(path.anchor),path) or path.suffix.lower() not in VIDEO:
        raise ValueError("请选择媒体盘上的完整视频原件")
    seed=c["seed"];info=None;files=c["files"]
    if not expected and provider=='local':
        # Reuse the already attested content version; the chosen bytes are still
        # hashed by register_local and cannot be authorised by a current self-hash.
        receipts=[r for r in local_receipts(Path(cfg['state']),Path(cfg['completedRoot']))
                  if same(path,r.get('originalSource')) or same(path,r.get('source'))]
        if len(receipts)==1:expected=receipts[0].get('originalIdentity',{}).get('contentSha256','')
    if seed and seed.is_file():
        files,info=torrent_files(seed,digest,cfg)
    if not files:
        files=[dict(path=Path(r["source"]).name,size=r["size"],index=int(r["key"].rsplit("-",1)[1])) for r in c["records"]]
    if not files: raise ValueError("缺少此任务的原始文件清单，无法确认所选文件归属")
    st=path.stat()
    matches=[(i,f) for i,f in enumerate(files) if Path(f["path"]).suffix.lower() in VIDEO and f["size"]==st.st_size
             and (key==digest or key==f"{digest}-{f.get('index',i)}")]
    if len(matches)>1:matches=[m for m in matches if Path(m[1]["path"]).name.casefold()==path.name.casefold()]
    if len(matches)!=1:raise ValueError("所选文件与该任务的原始成员大小或编号不符")
    i,f=matches[0];member_key=f"{digest}-{f.get('index',i)}"
    if info is not None:
        try:
            verified=verify_pieces(path,i,files,info)
        except MissingAdjacentFile:
            if not expected:raise
        else:
            if expected and verified!=expected.lower():raise ValueError("独立 SHA-256 与种子校验结果不符")
            expected=verified
    if not expected:raise ValueError("主片已确认，文件来源证明不足：没有可用种子或独立完整内容凭证，无法入库；选择已保留")
    if not re.fullmatch(r"[A-Fa-f0-9]{64}",expected):raise ValueError("完整文件的 SHA-256 应为 64 位十六进制")
    state=Path(cfg["state"])
    removed={r["key"] for p in state.glob("confirmed-library-removal-*.json") for r in read(p,[])}
    if member_key in removed:raise ValueError("此文件已有用户确认的移除记录")
    rows=read(state/"download-intake.json",{})
    previous=rows.get(member_key)
    if previous and previous.get('downloadInstanceKey') and provider=='th':
        from download_instance import find,allowed
        current=find(cfg,digest=digest)
        if (current['key']!=previous['downloadInstanceKey'] or current['taskGeneration']!=previous.get('downloadInstanceGeneration')) and previous.get('stage')!='done' and not allowed(cfg,dict(key=previous['downloadInstanceKey'],taskGeneration=previous['downloadInstanceGeneration'])):
            previous=None
    if previous and previous["stage"]!="error":
        if same(path,previous["source"]):
            return [dict(previous,userDecision='main')],"主片已确认，复用该文件已有登记并重新核实"
        raise ValueError("该成员已有另一项登记，请先核对已有文件身份")
    if previous and Path(previous["source"]).is_file() and not same(path,previous["source"]):
        raise ValueError("该成员仍有不同的登记原件，需先核对文件身份")
    # A second release/hash can refer to an already published or pending copy.
    library=Path(cfg["libraryRoot"])
    for existing in [*(Path(r["source"]) for k,r in rows.items() if k!=member_key and r.get("source")), *library.rglob("*")]:
        if existing.suffix.lower() not in VIDEO or not existing.is_file() or existing.stat().st_size!=st.st_size:continue
        if same(path,existing):return [],"同一视频已登记或已在正式库："+existing.name
        with existing.open("rb") as other:
            if hashlib.file_digest(other,"sha256").hexdigest()==expected.lower():
                with path.open("rb") as chosen:
                    if hashlib.file_digest(chosen,"sha256").hexdigest()!=expected.lower():raise ValueError("完整文件 SHA-256 不符")
                return [],"相同内容已登记或已在正式库："+existing.name
    v=[x for x in files if Path(x["path"]).suffix.lower() in VIDEO]
    names=[x["path"] for x in v]; pos=v.index(f);names[pos]=path.name
    member=dict(key=member_key,torrentHash=digest,originalProvider="迅雷" if provider=="th" else "本地文件",
                siblings=names,sizes=[x["size"] for x in v],position=pos,originalSource=str(path))
    if provider=='th':
        from download_instance import find,preference
        instance=find(cfg,digest=digest)
        if preference(cfg,instance):member.update(userDecision='main',downloadInstanceKey=instance['key'],downloadInstanceGeneration=instance['taskGeneration'])
    try: link=register_local(path,expected,cfg,member=member)
    except ValueError as e:raise ValueError("本地完整文件登记失败："+str(e)) from e
    proof=next((r for r in local_receipts(state,Path(cfg["completedRoot"])) if Path(r["source"])==link),None)
    if not proof:raise ValueError("本地文件登记后身份核验失败")
    return [proof],"已核验完整文件，进入正常主片筛选和入库流程"


def run(cfg,action,provider,h,key,item,path="",expected=""):
    if provider not in ("th","local") or not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}",h):raise ValueError("无效的下载任务")
    from download_instance import find,describe,allowed,preference
    instance=None
    if provider=='th':
        try:instance=find(cfg,digest=h)
        except ValueError:pass
    if action=='picker' and instance:return describe(cfg,instance)
    c=context(cfg,provider,h,key,item)
    if action=='picker':
        expected_path=next((r.get('originalSource') or r.get('source') for r in c['records'] if r.get('originalSource') or r.get('source')),c['folder'])
        return dict(taskRoot=c['folder'],expectedPath=expected_path,initialDirectory=c['folder'],directoryExists=bool(c['folder']))
    if instance and action in ('check','register') and not allowed(cfg,instance):raise ValueError('此下载实例已取消归档，普通重试不会恢复')
    state=Path(cfg["state"]); rows=[]; message=""
    if action in ("archive","remove"):
        if not c["records"] and not c["job"] and not c["sources"]:raise ValueError("任务记录不存在")
        if action=="archive" and c["native"]:
            from task_history import observed_thunder,thunder_state
            if thunder_state(observed_thunder(),c["native"][0],h,"UNKNOWN")!="CANCELLED":
                raise ValueError("迅雷仍有该原生任务，请先在下载器中取消")
        with database(Path(cfg["avdbDatabase"])) as db:
            name=db.execute("select number from download_log where resource_key=? order by id desc limit 1",("magnet:"+h,)).fetchone()
        return dict(name=(name[0] if name and name[0] else c["sources"][0].name if c["sources"] else h),
                    task=str(c["job"][1] if c["job"] and c["job"][1] else h))
    if action=="library":
        dirs={str(Path(t).parent) for t in c["targets"]}
        if len(dirs)!=1:raise ValueError("尚无唯一、可核实的正式片库目录")
        return dict(message=dirs.pop())
    if action=="folder":
        if not c["folder"]:raise ValueError("原始下载目录不存在或已移动")
        return dict(message=c["folder"])
    if action in ("emby","scrape","organize"):
        sources=c["sources"];targets=c["targets"]
        if action=="emby":
            with database(Path(cfg["embyData"])/"data/library.db") as db:
                hits=[str(i) for p in targets for i, in db.execute("select Id from MediaItems where Type=5 and Path=? collate nocase",(p,))]
            return dict(message="已核实 Emby 条目 "+", ".join(hits) if hits else "",targets=targets)
        with database(Path(cfg["amaneData"])/"amane.db") as db:
            ids=[i for i,p in db.execute("select id,path from media_files where path is not null") if any(same(p,s) for s in sources)]
            preferred=[r["mediaId"] for r in c["records"] if r.get("mediaId") in ids]
            ids=list(set(preferred or ids))
            if len(ids)!=1:raise ValueError("尚无唯一对应的 Amane 媒体文件，请先核验下载并完成入库")
            if action=="organize":
                metadata,library=db.execute("select metadata_id,library_id from media_files where id=?",(ids[0],)).fetchone()
                active=db.execute("""select t.id from tasks t,json_each(t.payload,'$.media_file_ids') f
                    where lower(t.type)='organize' and f.value=? and lower(t.status) in ('pending','queued','running') limit 1""",(ids[0],)).fetchone()
                return dict(media=ids[0],metadata=metadata,library=library,active=active[0] if active else None,targets=targets)
            task=db.execute("""select id,status from tasks where type='scrape' collate nocase and json_extract(payload,'$.media_file_id')=? order by id desc limit 1""",(ids[0],)).fetchone()
            return dict(media=ids[0],last=task[0] if task else 0,status=task[1].lower() if task else "",message="")
    n=c["native"]
    if action=='check' and instance and preference(cfg,instance):
        # Normal retry/resume reuses the exact choice, while re-running all proof checks.
        chosen=preference(cfg,instance)
        rows,message=register(cfg,c,provider,h,h,Path(chosen['path']),expected)
        for row in rows:row.update(userDecision='main',downloadInstanceKey=instance['key'],downloadInstanceGeneration=instance['taskGeneration'])
        return dict(message='主片已确认，继续入库；'+message,rows=rows)
    if action=="register":
        if instance:
            # Persist only user choice, never manufacture an intake member or completeness proof.
            import tempfile
            detail=describe(cfg,instance);chosen=Path(path);root=Path(detail['taskRoot'])
            if not chosen.is_file() or (root.is_dir() and not chosen.is_relative_to(root)) or not below(Path(chosen.anchor),chosen):
                raise ValueError('文件不存在、无法读取或不属于当前任务目录')
            hits=[(i,f) for i,f in enumerate(detail['files']) if Path(f['path']).suffix.lower() in VIDEO and Path(f['path']).name.casefold()==chosen.name.casefold()]
            if len(hits)!=1:raise ValueError('所选视频无法唯一关联原始 BT 文件清单')
            i,f=hits[0];selection=dict(index=f.get('index',i),path=str(chosen),expectedSize=f['size'])
            selections=read(state/'download-selections.json',{});selections[instance['key']+'/'+instance['taskGeneration']]=selection
            with tempfile.NamedTemporaryFile('w',encoding='utf8',dir=state,delete=False) as out:
                json.dump(selections,out);temp=out.name
            os.replace(temp,state/'download-selections.json')
            if chosen.stat().st_size!=f['size'] or type(f.get('received')) is int and f['received']<f['size']:
                raise ValueError('主片已确认：文件不完整，无法入库；选择已保留')
            # A correction can point to any member in this task, not the formerly selected index.
            key=h
        rows,message=register(cfg,c,provider,h,key,Path(path),expected)
        if instance:
            for row in rows:row.update(userDecision='main',downloadInstanceKey=instance['key'],downloadInstanceGeneration=instance['taskGeneration'])
        message='主片已确认，继续入库；'+message
    elif provider=="th":
        bridge=videos(Path(cfg["thunderRoot"]),None if key==h else key)
        rows=[r for r in bridge if r["hash"]==h and key in (h,r["key"])]
        if rows:message="已核实迅雷完成证明和下载文件"
        elif not c["native_available"]:message="迅雷原生任务数据库不可用。可选择完整原件重新核验"
        elif not n:message="迅雷原生任务记录缺失。可选择完整原件重新核验"
        elif instance and describe(cfg,instance)['reason'] in ('主视频未下载','主视频下载不完整','未找到主视频文件'):
            message=describe(cfg,instance)['reason']
        elif n[1]!=8 or n[2]!=n[3]:
            message=f"迅雷尚无完整接收证明（状态 {n[1]}，已接收 {n[3]} / {n[2]} 字节）"
        elif c["job"] and c["job"][2]=="VERIFYING":
            message="迅雷已完成，桥接正在校验原件；已保留现有校验任务"
        else:
            root=Path(c["folder"]) if c["folder"] else None
            if root:
                with database(native_database()) as db:
                    candidates=[r for r in native_tasks(db,root,receipts=read(state/"native-completion.json",{})) if r["hostJob"]==str(n[0]) and r["hash"]==h and key in (h,r["key"])]
                for r in candidates:
                    if Path(r["source"]).is_relative_to(Path(cfg["completedRoot"])):rows.append(r)
                    elif not any(x.get("key")==r["key"] for x in c["records"]):
                        admitted,_=register(cfg,c,provider,h,r["key"],Path(r["source"]),"")
                        rows.extend(admitted)
            message="迅雷原生记录已完成；已核验下载文件" if rows or c["targets"] else "迅雷记录已完成，尚缺可核验的本地成员；请选择完整视频"
    else:
        rows=[r for r in local_receipts(state,Path(cfg["completedRoot"])) if r["key"]==key]
        message="已核实本地登记及文件身份" if rows else "没有有效的本地登记"
    return dict(message=message,rows=rows)


if __name__=="__main__":
    try:
        cfg=read(Path(__file__).with_name("settings.json"),{})
        if sys.argv[1]=="--new-members":
            response=dict(keys=new_members(cfg,read(Path(sys.argv[2]),[])))
        else:
            response=run(cfg,*sys.argv[1:])
    except (ValueError,OSError,sqlite3.Error,KeyError,ImportError,RuntimeError) as e:
        response=dict(error=str(e))
    print(json.dumps(response))
