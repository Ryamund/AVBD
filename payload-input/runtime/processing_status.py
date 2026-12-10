"""Film-level read model. Only confirmed files can be assigned an Emby item."""
import json
import os
import re
import sqlite3
import sys
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from select_video import EXTRA, PART
from scrape_diagnostics import latest_tasks, describe as describe_scrape
from task_history import provider as provider_key, observed_thunder, thunder_state

def read(path, default):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else default

def connect(path):
    return sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)

def when(v):
    if not v: return 0
    if isinstance(v,(int,float)): return v
    dt=datetime.fromisoformat(v)
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()

def same(a,b):
    try: return os.path.samefile(a,b)
    except OSError: return False

def identity(name,number):
    stem=Path(name).stem
    codes=re.findall(r"(?<![a-z0-9])([a-z]{2,10}[-_]\d{2,7})(?![a-z0-9])",stem,re.I)
    if len(set(codes))==1: return codes[0].replace("_","-").upper()
    if PART.search(stem):return PART.sub("",stem).strip(" ._-").casefold()
    return stem.casefold() or number

def generation_identity(record):
    value=record.get('taskGeneration')
    if isinstance(value,str) and re.fullmatch(r'[a-zA-Z0-9-]{1,64}',value):
        return dict(taskGeneration=value,generationOrigin='explicit')
    if ('taskGeneration' not in record and not record.get('generationRequired')
            and record.get('taskSchemaVersion',1)==1):
        return dict(taskGeneration='legacy-1',generationOrigin='legacy-schema-v1')
    return dict(taskGeneration='',generationOrigin='invalid',generationError='任务缺少有效代次，不能取消')

def aggregate(rows):
    groups={}
    for r in rows:
        code=r["filmKey"]
        verified_code=bool(re.fullmatch(r"[A-Z]{2,10}-\d{2,7}",code))
        key=("number" if verified_code else r["hash"],code)
        groups.setdefault(key,[]).append(r)
    films=[]
    for members in groups.values():
        members.sort(key=lambda m:(not bool(m["item"]),m["name"]))
        row=dict(members[0]);row["key"]=row["hash"]+"/"+row["filmKey"]
        row["members"]=[dict({k:m.get(k,"") for k in ("key","hash","provider","name","task","source","item")},
                             **generation_identity(m)) for m in members]
        row["provider"]=" / ".join(dict.fromkeys(m["provider"] for m in members))
        row["task"]=" / ".join(dict.fromkeys(m["task"] for m in members))
        row["time"]=max(m["time"] for m in members)
        row["retryKey"]=next((m["key"] for m in members if m.get("retry")), "")
        row["failed"]=any(m.get("failed") for m in members)
        row["waiting"]=any(m.get("waiting") for m in members)
        count=sum(bool(m["item"]) for m in members)
        row["indexed"]=count==len(members)
        row["processing"]=any(m.get("active",not bool(m["item"])) for m in members) and not row["failed"] and not row["indexed"]
        row["emby"]=("已入库" if row["indexed"] else f"已入库 {count}/{len(members)} 段" if count else "待入库")
        if len(members)>1:
            split=all(PART.search(m.get("source") or m["name"]) for m in members)
            row["name"]=row["filmKey"]+(f"（{len(members)} 段）" if split else f"（{len(members)} 个来源文件）")
            for field in ("stage","integrity","meta","subtitle","reason","detail"):
                row[field]=("\n\n" if field=="detail" else " / ").join(dict.fromkeys(m[field] for m in members if m.get(field)))
        films.append(row)
    return sorted(films,key=lambda r:r["time"],reverse=True)

def fill_durations(rows,cfg,state):
    cache_file=state/"task-view-durations.json"
    cache=read(cache_file,{})
    changed=False
    probes=0
    roots=[Path(cfg["completedRoot"]),Path(cfg["thunderRoot"])/"Completed"]
    for row in rows:
        if row.get("duration")!="未记录" or not row.get("source"):continue
        p=Path(row["source"])
        try:
            if not any(p.resolve().is_relative_to(root.resolve()) for root in roots):continue
            st=p.stat();key=f"{st.st_dev}/{st.st_ino}/{st.st_size}/{st.st_mtime_ns}"
            if key not in cache and probes<4:
                probes+=1
                result=subprocess.run([str(Path(cfg["embyExe"]).with_name("ffprobe.exe")),"-v","error",
                     "-protocol_whitelist","file,pipe","-show_entries","format=duration","-of","csv=p=0",str(p)],
                     capture_output=True,timeout=2,check=True)
                cache[key]=round(float(result.stdout.strip()),2);changed=True
            if key in cache:row["duration"]=str(cache[key])
        except (OSError,ValueError,subprocess.SubprocessError):pass
    if changed:
        with tempfile.NamedTemporaryFile("w",encoding="utf8",dir=state,delete=False) as out:
            json.dump(cache,out);name=out.name
        os.replace(name,cache_file)

def cancellation_intent(record,key,generation):
    if not isinstance(record,dict) or record.get("key")!=key or record.get("generation")!=generation:
        return False
    stamp=record.get("requestedUtc")
    if not isinstance(stamp,str):return False
    match=re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?(?:Z|[+-](?P<oh>[0-9]{2}):(?P<om>[0-9]{2}))",stamp)
    if not match:return False
    if match.group('oh') is not None:
        hours,minutes=int(match.group('oh')),int(match.group('om'))
        if minutes>59 or hours>14 or (hours==14 and minutes!=0):return False
    try:
        # Also reject timestamps whose offset moves UTC beyond DateTimeOffset's year range.
        datetime.fromisoformat(stamp.replace('Z','+00:00')).astimezone(timezone.utc)
        return True
    except (ValueError,OverflowError):return False

def build(cfg, live_thunder=False):
    state=Path(cfg["state"]);library=Path(cfg["libraryRoot"])
    journal=read(state/"download-intake.json",{})
    cancellations=read(state/"task-cancellations.json",{}).get("tasks",{})
    history=read(state/"task-history.json",{})
    from download_instance import instances, describe as describe_download_instance
    downloads={r['hash']:r for r in instances(cfg)}
    cancelled_rows=[]
    native=observed_thunder() if cfg.get("thunderRoot") else None
    with connect(Path(cfg["avdbDatabase"])) as db:
        numbers={}
        for h,n in db.execute("select resource_key,number from download_log where status='submitted' order by id"):
            if h and h.startswith("magnet:") and n:numbers[h[7:]]=n
    with connect(Path(cfg["embyData"])/"data/library.db") as db:
        paths={Path(p):str(i) for p,i in db.execute("select Path,Id from MediaItems where type=5 and Path is not null") if Path(p).is_relative_to(library)}
        chinese={str(i) for i,l in db.execute("select distinct ItemId,Language from MediaStreams2 where StreamType=3 and Language is not null")
                 if re.match(r"^(zh($|[-_])|chi$|zho$|chs$|cht$|cmn$)",l,re.I)}
    with connect(Path(cfg["amaneData"])/"amane.db") as db:
        media={Path(p):(d,m) for p,d,m in db.execute("select path,duration,metadata_id from media_files where path is not null")}
        scrapes=latest_tasks(db)
        metadata={i:(title,json.loads(poster or "[]"),json.loads(thumb or "[]"))
                  for i,title,poster,thumb in db.execute("select id,title,poster_urls,thumb_urls from metadata")}
    hold=read(state/"javdb-hold.json",{})
    bridge=Path(cfg["thunderRoot"])/"Data/tasks.sqlite"
    th={}
    submit_stages={}
    host_states={r["hash"]:r["state"] for r in read(state/"task-view-thunder.json",[]) if r.get("hash")} if live_thunder else {}
    if bridge.exists():
        with connect(bridge) as db:
            for h,host,status,created,updated,b,spec,err in db.execute("select j.infohash,j.worker_id,j.state,j.created,j.observed,j.progress,r.spec,j.diagnostic from jobs j left join resolved r on r.hash=j.infohash"):
                th[h]=(host,status,created,updated,b,json.loads(spec or '{}'),err)
            if db.execute("select 1 from sqlite_master where name='submission_events'").fetchone():
                labels={"queued":"桥接收到请求","explicit_retry":"人工重试","dispatched":"已发给微应用","create_called":"调用迅雷创建接口","create_returned":"迅雷返回候选 ID","create_no_id":"创建接口未返回 ID","create_error":"迅雷创建接口报错","host_confirmed":"原生列表及路径已确认","response_timeout":"同步等待结束","reconcile_requested":"人工请求核对"}
                for h,at,stage,value in db.execute("select j.infohash,e.at,e.stage,e.value from submission_events e join jobs j on j.id=e.job order by e.at"):
                    submit_stages.setdefault(h,[]).append(f"{datetime.fromtimestamp(at):%H:%M:%S}  {labels.get(stage,stage)}  {value or ''}")
    removed=read(state/"film-removals.json",{})
    retired={r["hash"] for r in removed.values() if not r["shared"]}
    movies=[];excluded=[];review=[];seen=set()
    # A verified local import can resolve an older downloader review for the same bytes.
    local_aliases={}
    local_db=state/"local-media.sqlite"
    if local_db.is_file():
        with connect(local_db) as db:
            for path,signature,digest in db.execute("select path,stamp,digest from imports where status='已登记'"):
                registered=journal.get(digest+"-0",{})
                target=Path(registered.get("target") or ".")
                if registered.get("stage")!="done" or target not in paths or not same(registered.get("source",""),target):continue
                try:st=Path(path).stat()
                except OSError:continue
                if signature==f"{st.st_dev}/{st.st_ino}/{st.st_size}/{st.st_mtime_ns}":
                    local_aliases[(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)]=digest
    checks=read(state/"manual-recovery-checks.json",{})
    def base(key,h,name,provider,task,t):
        return dict(key=key,hash=h,name=name,provider=provider,task=str(task or h),time=when(t),
                    item="",stage="",meta="待获取",integrity="等待完成证明",subtitle="等待主片确认",reason="",
                    waiting=False,failed=False,retry=False,filmKey=identity(name,numbers.get(h,"")))
    for k,r in journal.items():
        if k in removed:continue
        generation=generation_identity(r)['taskGeneration']
        intent=cancellations.get(k+'/'+generation)
        parent=cancellations.get(r.get('downloadInstanceKey','')+'/'+r.get('downloadInstanceGeneration',''))
        if r.get('stage')!='done' and (cancellation_intent(intent,k,generation) or
                parent and cancellation_intent(parent,r.get('downloadInstanceKey'),r.get('downloadInstanceGeneration'))):
            status=(intent or parent).get('status','UNKNOWN')
            cancelled_rows.append(dict(key=k,hash=r.get('hash',k.rsplit('-',1)[0]),name=Path(r['source']).name,
                task=r.get('hostJob',''),provider='迅雷' if provider_key(r)=='th' else '本地文件',
                stage={'CANCELLED':'已取消归档','STOPPING':'正在安全停止','UNKNOWN':'取消结果待核实'}.get(status,'取消请求已记录'),
                time=when((intent or parent).get('requestedUtc')),taskGeneration=generation))
            current=downloads.get(k.rsplit('-',1)[0])
            if not current or not r.get('downloadInstanceKey') or (current['key']==r['downloadInstanceKey'] and current['taskGeneration']==r['downloadInstanceGeneration']):seen.add(k.rsplit('-',1)[0])
            continue
        stage=r.get("stage")
        if stage in ("archived-fixture","archived-user"):continue
        h=k.rsplit("-",1)[0];seen.add(h);host=th.get(h);p=Path(r["source"]);target=Path(r["target"]) if r.get("target") else None
        provider={"native-thunder":"迅雷","thunder":"迅雷","local-file":"本地文件"}.get(r.get("provider"),"历史下载")
        provider=r.get("originalProvider") or provider
        row=base(k,h,p.name,provider,host[0] if host else r.get("hostJob",h),
            max(when(r.get(f)) for f in ("completedUtc","lastPolledUtc","discoveredUtc","submittedUtc","decisionUtc")) or (host[3] if host else 0))
        row.update(generation_identity(r))
        selection=r.get("selection") or {}; details=media.get(Path(r.get("folder") or ".")/p.name,(None,None))
        linked=bool(target and same(p,target))
        ident=paths.get(target,"") if linked else ""
        row.update(item=ident,source=str(p),size=str(r.get("size") or ""),duration=str(selection.get("seconds") or details[0] or "未记录"),
                   kept="在原路径" if p.is_file() else "未找到原件",basis=selection.get("reason") or r.get("outcome",""),
                   reason=r.get("outcome",""),integrity="已核实硬链接" if ident else "本地文件已核验" if r.get("provider")=="local-file" else "有下载完成记录")
        if stage=="excluded" or (stage=="done" and not linked and EXTRA.search(p.name) and not r.get("userDecision")):
            if stage!="excluded":row["reason"]="历史附件命中推广标记";row["basis"]="文件名："+p.name
            excluded.append(row);continue
        if stage=="review" or (stage=="done" and not linked):
            if stage=="review" and not r.get("userDecision") and local_aliases and p.is_file():
                st=p.stat()
                if (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns) in local_aliases:continue
            row["reason"]=row["reason"] if stage=="review" else "历史发布路径缺失或文件身份冲突"
            review.append(row);continue
        row["meta"]="已有元数据" if details[1] or r.get("organized") else "未取得元数据" if stage=="done" else "处理中"
        if r.get("mediaId") in scrapes:
            row["meta"],row["detail"]=describe_scrape(scrapes[r["mediaId"]],metadata.get(details[1]),target,Path(cfg["amaneLogs"]),hold)
        row["retry"]=row["failed"]=stage=="error"
        row["stage"]={"done":"可观看","error":"处理失败","refresh":"Amane 扫描","scrape":"刮削中","organize":"整理中","publish":"建立硬链接","reprocess":"等待重新处理"}.get(stage,stage)
        if stage=="done" and linked and not ident:
            row["stage"]="已发布，等待 Emby 确认"
            row["active"]=True
        if stage=="submit-scan":
            row["stage"]="等待 Amane 接收扫描"
        row["waiting"]=bool(ident and ident not in chinese)
        row["subtitle"]="已有中文字幕" if ident in chinese else "等待生成 · 实验未启用" if ident else "待入库后检查"
        if ident and stage!="done":row["stage"]="可观看 · "+row["stage"]
        if row["waiting"] and stage=="done":row["stage"]="可观看，等候字幕"
        if not row["failed"] and stage!="submit-scan":row["reason"]=""
        cancellation=cancellations.get(k+"/"+row['taskGeneration'])
        if cancellation_intent(cancellation,k,row['taskGeneration']):
            row.update(stage={"CANCELLED":"AVBD 已取消","STOPPING":"正在安全停止","UNKNOWN":"取消结果待核实"}.get(
                cancellation.get("status"),"取消请求已记录"),processing=False,active=False,retry=False,failed=False,
                reason="AVBD 后续处理已停止；已提交外部工作可能继续")
        movies.append(row)
    for h,(host,status,created,updated,b,spec,err) in th.items():
        if h in seen or h in retired:continue
        if not host and status=="FAILED" and err in {"no confirmed host task before deadline","bridge restarted before dispatch"}:
            status="NOT_SENT"
        pending_create = status=="UNKNOWN" and not host
        if status in {"DOWNLOADING","PAUSED","ACCEPTED","UNKNOWN"}:status=host_states.get(h,"UNKNOWN")
        if host and status in {"DOWNLOADING","PAUSED","ACCEPTED","UNKNOWN"}:status=thunder_state(native,host,h,status)
        name=numbers.get(h) or spec.get("name") or h
        row=base(h,h,name,"迅雷",host,updated or created)
        instance=downloads.get(h)
        if instance:
            row['key']=instance['key'];row.update(taskGeneration=instance['taskGeneration'],generationOrigin='download-instance-v1')
            stopped=cancellations.get(instance['key']+'/'+instance['taskGeneration'])
            if cancellation_intent(stopped,instance['key'],instance['taskGeneration']):continue
            try:
                detail=describe_download_instance(cfg,instance);row.update(integrity=detail['reason'],reason=detail['reason'],
                    taskRoot=detail['taskRoot'],expectedPath=detail['expectedPath'])
            except (ValueError,OSError,sqlite3.Error):row.update(integrity='主视频状态待核实',reason='主视频状态待核实')
        row["stage"]={"UNKNOWN":"暂时无法确认","MISSING":"迅雷记录不存在","CANCELLED":"迅雷已取消","PAUSED":"已暂停","HOST_DONE":"迅雷已完成，等待文件核验","ACCEPTED":"迅雷已接收","DOWNLOADING":"下载中","FAILED":"下载失败","VERIFYING":"完整性校验中","COMPLETED":"等待主片识别"}.get(status,status)
        row["active"]=status not in {"UNKNOWN","PAUSED","MISSING","CANCELLED","FAILED","NOT_SENT"}
        row["reason"]=row.get('reason') or err or ("未取得近期迅雷完成证明" if status=="UNKNOWN" else "");row["failed"]=status=="FAILED"
        check=checks.get("th:"+h)
        if check and status in ("UNKNOWN","MISSING"):
            row["reason"]=check["message"]
            row["detail"]="上次手动核验 "+check["at"]+"　"+check["message"]
        if status=="NOT_SENT" or pending_create:
            row["key"]="thunder-"+h
            row["retry"]=True
            row["stage"]="尚未派发" if status=="NOT_SENT" else "已派发，等待迅雷确认"
            row["reason"]="可安全重试此笔投递" if status=="NOT_SENT" else "重试只核对原生任务，不重复创建"
            # Separate submissions of alternate magnets remain individually selectable.
            row["filmKey"]=h
        if h in submit_stages:row["detail"]="\n".join(filter(None,[row.get("detail"),*submit_stages[h]]))
        (movies if h in numbers or row["retry"] else review).append(row)
    # Historical downloads can have been organized by Amane outside the bridge journal.
    # Count only attested files still linked to the indexed path in the formal library.
    for receipt in read(state/"verified-historical-films.json",[]):
        source=Path(receipt["source"])
        target=Path(receipt["target"])
        h=receipt["hash"]
        if h in seen or target not in paths or not same(source,target):
            continue
        st=source.stat()
        if str(st.st_ino)!=receipt["fileId"] or st.st_size!=receipt["size"]:
            continue
        i=paths[target]
        row=base(h,h,source.stem,receipt["provider"],receipt["task"],receipt["verifiedUtc"])
        row.update(item=i,source=str(source),meta="已有元数据" if media.get(source,(None,None))[1] else "未取得元数据",
                   integrity="下载器已完成 · 硬链接已核验",stage="可观看" if i in chinese else "可观看，等候字幕",
                   waiting=i not in chinese,subtitle="已有中文字幕" if i in chinese else "等待生成 · 实验未启用")
        movies.append(row)
    for issue in read(state/"reconciliation-status.json",{}).get("manualIssues") or []:
        key="native-check/"+issue["task"]
        row=base(key,key,issue["name"],"迅雷",issue["task"],issue["done"])
        row.update(stage="完成证明待核实",reason=issue["reason"],basis="迅雷正式完成记录与本地原件对账")
        review.append(row)
    legacy=set(read(Path(__file__).with_name("historical-test-hashes.json"),[]))
    tagged = legacy | {r["hash"] for r in movies+excluded+review if re.match(r"^AVBDQA-\d+(?:\b|_)",r["name"],re.I)}
    tests=[]
    def production(rows, group):
        keep=[]
        for row in rows:
            if provider_key(row)+":"+row["hash"] in history:continue
            if row["hash"] in tagged:
                row["testGroup"]=group
                tests.append(row)
            else:
                keep.append(row)
        return keep
    groups={"films":aggregate(production(movies,"影片任务")),"filtered":production(excluded,"已过滤文件"),
            "review":production(review,"待确认与异常文件"),"tests":tests}
    from deletion_catalog import Catalog
    catalog=Catalog(cfg)
    for film in groups["films"]:
        matched=[]
        for member in film["members"]:
            key=member["key"]
            if key not in journal or key in catalog.tombstones:continue
            try:matched.append(catalog.film(key))
            except (ValueError,OSError,KeyError,sqlite3.Error):continue
        if matched:film["deletePoster"]=matched[0]["poster"] if len(matched)==1 else ""
    groups["history"]=[dict(key=k, name=v["name"],task=v["task"],hash=v["hash"],provider=v["provider"],
                            stage=v.get("stage","已取消并归档"),time=when(v["at"])) for k,v in history.items() if v["action"]=="archive"]
    groups['history'].extend(cancelled_rows)
    for record in cancellations.values():
        item=record.get('downloadInstance')
        if item and cancellation_intent(record,record.get('key'),record.get('generation')):
            children=[cancellations.get(m['key']+'/'+m['generation']) for m in record.get('members',[])]
            uncertain=record.get('uncertain') or any(not c or c.get('uncertain') or c.get('status')=='UNKNOWN' for c in children)
            stopping=bool(record.get('active')) or any(c and (c.get('active') or c.get('status')=='STOPPING') for c in children)
            status='UNKNOWN' if uncertain else 'STOPPING' if stopping else 'CANCELLED'
            groups['history'].append(dict(key=record['key'],hash=item['hash'],task=item.get('hostJob',''),
                taskGeneration=record['generation'],provider='迅雷',name=numbers.get(item['hash']) or item['hash'],
                stage={'CANCELLED':'已取消归档','STOPPING':'正在安全停止','UNKNOWN':'取消结果待核实'}[status],
                time=when(record['requestedUtc'])))
    groups["imports"]=[]
    if (state/"local-media.sqlite").is_file():
        with connect(state/"local-media.sqlite") as db:
            for path,status,message,updated,digest in db.execute("select path,status,message,updated,digest from imports order by updated desc"):
                if "local:"+digest in history:continue
                groups["imports"].append(dict(key=path,name=Path(path).name,source=path,stage=status,reason=message,time=updated))
    fill_durations(excluded+review,cfg,state)
    for group in groups.values():
        group.sort(key=lambda r:r["time"],reverse=True)
        for row in group:row["updated"]=datetime.fromtimestamp(row["time"]).strftime("%m-%d %H:%M:%S") if row["time"] else ""
    return groups

if __name__=="__main__":
    print(json.dumps(build(read(Path(__file__).with_name("settings.json"),{}),"--live-thunder" in sys.argv)))
