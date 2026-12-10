"""Read-only film identity and deletion manifests built from local AVBD receipts."""
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid

from deletion_ntfs import inspect, safe, names, present, snapshot
from deletion_provenance import grants
from reconcile_intake import read
from select_video import EXTRA
from thunder_proofs import VIDEO

EXCLUDED = re.compile(r"幕后|幕後|花絮|短视频|短視頻|样片|樣片|宣传|宣傳|字幕测试|字幕測試|avbdqa|behind[ ._-]*the[ ._-]*scenes|featurette|subtitle[ ._-]*(test|eval)",re.I)
SIDECAR = re.compile(r"(?:\.[\w-]+)*\.(?:srt|ass|ssa|vtt|sub|idx|nfo)|(?:-\d+-\d+)?\.bif|-(?:poster|fanart|thumb|backdrop)\.(?:jpg|jpeg|png|webp)",re.I)
ART = re.compile(r"(?:poster|fanart|backdrop|thumb|landscape)(?:-?\d+)?\.(?:jpg|jpeg|png|webp)",re.I)

def db(path,write=False):
    con=sqlite3.connect(Path(path).as_uri()+("?mode=rw" if write else "?mode=ro"),uri=True,timeout=3)
    con.row_factory=sqlite3.Row
    con.execute("pragma foreign_keys=on")
    return closing(con)

def sha(path):
    with safe(path).open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def require(condition,message):
    if not condition:raise ValueError(message)

def one(con,sql,args):
    rows=con.execute(sql,args).fetchall()
    require(len(rows)==1,"数据库中的影片关联缺失或不唯一")
    return dict(rows[0])

def cache_assets(a,amane_data,metadata_id,allow_missing=False):
    if not metadata_id:return []
    meta=a.execute("select * from metadata where id=?",(metadata_id,)).fetchone()
    if not meta or a.execute("select count(*) from media_files where metadata_id=?",(metadata_id,)).fetchone()[0]!=1:return []
    urls=set()
    for col in ("poster_urls","thumb_urls","extrafanart_urls"):
        if col in meta.keys():urls.update(u for u in json.loads(meta[col] or "[]") if isinstance(u,str))
    records=[]
    for url in sorted(urls):
        rows=a.execute("select * from resources where url=?",(url,)).fetchall()
        if len(rows)!=1 or "content_hash" not in rows[0].keys():continue
        rec=rows[0];rel=Path(rec["file_path"]);root=amane_data/"resources"
        if rel.is_absolute() or ".." in rel.parts:
            continue
        path=root/rel
        exists=present(path)
        if not exists and not allow_missing:
            continue
        # A cache object may serve artwork of another movie, actor or director.
        shared=False
        for table in ("metadata","actors","directors"):
            fields=[r[1] for r in a.execute("pragma table_info("+table+")") if r[2].upper() not in ("INTEGER","REAL")]
            if not fields:continue
            where=" or ".join(f"instr({col},?)>0" for col in fields)
            args=[url]*len(fields)
            if table=="metadata":where="("+where+") and id!=?";args.append(metadata_id)
            if a.execute("select 1 from "+table+" where "+where+" limit 1",args).fetchone():shared=True;break
        if shared or a.execute("select count(*) from resources where file_path=? collate nocase",(str(rec["file_path"]),)).fetchone()[0]!=1:continue
        if exists and (not path.is_file() or sha(path)!=rec["content_hash"]):continue
        records.append(dict(id=rec["id"],path=str(root/rel),digest=rec["content_hash"]))
    return records

class Catalog:
    def __init__(self,cfg):
        self.cfg=cfg; self.state=Path(cfg["state"])
        self.rows=read(self.state/"download-intake.json",{})
        self.intake=read(self.state/"download-intake-config.json",{})
        self.amane=Path(cfg["amaneData"])/"amane.db"
        self.emby=Path(cfg["embyData"])/"data/library.db"
        self.tombstones=read(self.state/"film-removals.json",{})
    def film(self,k):
        r=self.rows[k]
        require(r.get("stage")=="done" and r.get("userDecision") not in ("extra","review") and
                r.get("selection",{}).get("decision","main")=="main","尚未确认正片或处理未完成")
        source=Path(r["source"]);target=Path(r["target"])
        require(re.fullmatch(r"[0-9a-f]{40,64}-\d+",k) and k==r['key'] and k.split('-')[0]==r['hash'],"无效成员身份")
        require(target.parent==Path(self.intake["publishRoot"])/k and target.suffix.lower() in VIDEO
                and not EXTRA.search(source.name) and not EXCLUDED.search(str(source)),"测试、附带视频或正式路径未核实")
        staged=Path(r["folder"])/source.name
        require(staged.parent==Path(self.intake["stageRoot"])/k and target.name==source.name,"整理路径不匹配")
        with db(self.amane) as a:
            m=one(a,"select f.id,f.duration,f.metadata_id,m.number,m.title,m.poster_urls from media_files f left join metadata m on m.id=f.metadata_id where f.path=? collate nocase",(str(staged),))
            require(not r.get("mediaId") or m["id"]==r["mediaId"],"Amane ID 已变化")
            require(not EXCLUDED.search(m["title"] or "") and not EXTRA.search(m["title"] or ""),"元数据标记为附带视频或测试素材")
            sel=r.get("selection") or {}
            require((float(m["duration"] or sel.get("seconds") or r.get("decodedSeconds") or 0)>=180) and
                    (m["metadata_id"] or sel.get("decision")=="main" or r.get("userDecision")=="main"),"缺少正片判定或时长不足")
            poster=""
            for url in json.loads(m["poster_urls"] or "[]"):
                if not isinstance(url,str):continue
                art=a.execute("select file_path from resources where url=?",(url,)).fetchall()
                if len(art)!=1:continue
                root=Path(self.cfg["amaneData"])/"resources";f=root/art[0][0]
                if f.is_relative_to(root) and f.is_file() and f.suffix.lower() in {".jpg",".jpeg",".png",".webp"}:
                    try:poster=str(safe(f));break
                    except (ValueError,OSError):pass
            if not poster and m["metadata_id"] and json.loads(m["poster_urls"] or "[]") and r.get("organized"):
                result=a.execute("select payload,result from tasks where id=? and upper(type)='ORGANIZE' and upper(status)='DONE'",(r.get("organizeId"),)).fetchone()
                if result:
                    opts=json.loads(result[0]); published=target.parent/"poster.jpg"
                    if (opts.get("media_file_ids")==[m["id"]] and "poster" in opts.get("copy_resources",[]) and
                        json.loads(result[1]).get("organized")==1 and published.is_file() and
                        [v for v in target.parent.iterdir() if v.suffix.lower() in VIDEO]==[target]):
                        poster=str(safe(published))
        with db(self.emby) as e:
            ids=[str(x[0]) for x in e.execute("select Id from MediaItems where Type=5 and Path=? collate nocase",(str(target),))]
            require(len(ids)<=1,"Emby 路径关联不唯一")
        require(source.is_file() and target.is_file(),"原件或片库文件缺失")
        return dict(key=k,name=m["title"] or target.stem,number=m["number"] or sel.get("number") or r.get("number") or "",
                    poster=poster,provider=r["provider"],originalProvider=r.get('originalProvider',''),source=str(source),target=str(target),staged=str(staged),
                    media=m["id"],meta=m["metadata_id"],item=ids[0] if ids else "",hash=r["hash"])
    def manifest(self,k,deep=True):
        film=self.film(k);r=self.rows[k];src=Path(film['source']);target=Path(film['target'])
        completed=Path(self.cfg['completedRoot'])
        bridge_root=Path(self.cfg['thunderRoot']) if self.cfg.get('thunderRoot') else None
        bridge_completed=bridge_root/'Completed' if bridge_root else None
        require(src.is_relative_to(completed) or (bridge_completed and src.is_relative_to(bridge_completed)),
                "原件超出已配置影片目录")
        issues, unproven = [], []
        primary = {src, target, Path(film['staged'])}
        original_identity = None
        if r['provider']=='local-file':
            proofs = [read(path,{}) for path in (self.state/'local-imports').glob('*.json')
                      if path.stem in (r['hash'], src.parent.name)]
            bound = [proof for proof in proofs if proof.get('key')==k and Path(proof.get('source',''))==src]
            original = bound[0].get('originalSource') if len(bound)==1 else r.get('originalSource')
            if original:
                original = Path(original)
                primary.add(original)
            if len(bound)==1 and original is not None:
                candidate = bound[0].get('originalIdentity')
                if (isinstance(candidate,dict) and candidate.get('asset')==k
                        and Path(candidate.get('path',''))==original
                        and re.fullmatch(r"[a-f0-9]{32}",candidate.get('operation') or '')
                        and candidate.get('capturedAt') and candidate.get('contentSha256')==bound[0].get('hash')):
                    original_identity = candidate
            if original is None or original_identity is None:
                issues.append("IDENTITY_UNPROVEN：缺少本地原件的历史对象凭证")
        if r['provider']=='thunder':
            require(bridge_completed and src.is_relative_to(bridge_completed),"桥接完成文件路径不匹配")

        try:
            approved = grants(self.state,k,src,film['staged'],target,original_identity)
        except ValueError as error:
            approved = {}
            issues.append(str(error))

        assets = {}
        verified = {}
        stable_fields = ("fileId","size","written","created")

        def mark_unproven(path, reason, required):
            unproven.append(dict(path=str(path),reason=reason))
            if required:
                issues.append(f"IDENTITY_UNPROVEN：{path}：{reason}")

        for path in sorted(primary):
            grant = approved.get(path)
            if not grant:
                mark_unproven(path,"缺少已完成的路径与文件对象来源凭证",True)
                continue
            try:
                data = inspect(path)
                require(all(data[key]==grant[key] for key in ('fileId','size')),
                        "当前文件对象与入库凭证不一致")
                if deep:
                    cache_key = tuple(data[key] for key in stable_fields)
                    if cache_key not in verified:
                        observed = snapshot(path)
                        require(all(data[key]==observed[key] for key in stable_fields),
                                "读取内容时文件身份发生变化")
                        verified[cache_key] = observed['contentSha256']
                    require(verified[cache_key]==grant['contentSha256'],"内容版本与入库凭证不一致")
                assets[path] = {**data,"role":"视频","contentSha256":grant['contentSha256']}
            except (ValueError,OSError,KeyError) as error:
                mark_unproven(path,str(error),True)

        # A peer hard link is a separate directory entry. Unrecorded peers
        # remain outside the plan and are listed by the existing link scan.
        videos = set(assets)
        for v in videos:
            # Generic art belongs to a single attested project member directory only.
            owned=v.parent in (target.parent,Path(film['staged']).parent) and v.parent.name==k
            peers=[p for p in v.parent.iterdir() if p.suffix.lower() in VIDEO]
            for p in v.parent.iterdir():
                if p in assets or not p.is_file():continue
                suffix=p.name[len(v.stem):] if p.name.casefold().startswith(v.stem.casefold()) else ''
                if suffix and SIDECAR.fullmatch(suffix) and not any(other!=v and p.name.casefold().startswith(other.stem.casefold()+'.') for other in peers):
                    assets[p]={**inspect(p),"role":"影片附属文件"}
                elif owned and len(peers)==1 and ART.fullmatch(p.name):
                    assets[p]={**inspect(p),"role":"影片图片"}
                elif owned:issues.append(str(p))
        shared_paths=[]
        if film['item']:
            with db(self.emby) as e:
                row=one(e,"select * from MediaItems where Id=? and Path=? collate nocase",(film['item'],film['target']))
                metadata_root=Path(self.cfg['embyData'])/'metadata'
                dedicated=None
                if 'guid' in row and isinstance(row['guid'],bytes) and len(row['guid'])==16:
                    guid=uuid.UUID(bytes_le=row['guid']).hex
                    dedicated=metadata_root/'library'/guid[:2]/guid
                if dedicated and dedicated.exists():safe(dedicated)
                if 'Images' in row:
                    for entry in (row['Images'] or '').split('|'):
                        raw=entry.split('*')[0]
                        if not raw:continue
                        path=Path(raw.replace('%MetadataPath%',str(metadata_root)))
                        if not path.is_absolute() or not path.exists():continue
                        if e.execute("select 1 from MediaItems where Id!=? and instr(lower(Images),lower(?))>0 limit 1",(film['item'],raw+'*')).fetchone():
                            assets.pop(path,None);shared_paths.append(str(path));continue
                        if dedicated and path.is_relative_to(dedicated) and path.suffix.lower() in ('.jpg','.jpeg','.png','.webp','.bif'):
                            assets[path]={**inspect(path),"role":"Emby 专属缓存"}
                        elif path not in assets:issues.append(str(path))
                if dedicated and dedicated.is_dir():
                    for path in dedicated.rglob('*'):
                        if path.is_file() and path not in assets and str(path) not in shared_paths:issues.append(str(path))
                if e.execute("select 1 from sqlite_master where name='MediaStreams2'").fetchone():
                    for (raw,) in e.execute("select Path from MediaStreams2 where ItemId=? and IsExternal=1 and StreamType=3 and Path is not null",(film['item'],)):
                        path=Path(raw)
                        if not path.exists():continue
                        if e.execute("select 1 from MediaStreams2 where ItemId!=? and Path=? collate nocase",(film['item'],raw)).fetchone():
                            assets.pop(path,None);shared_paths.append(str(path));continue
                        if path.suffix.lower() in ('.srt','.ass','.ssa','.vtt','.sub','.idx') and (path.parent in {v.parent for v in videos} or (dedicated and path.is_relative_to(dedicated))):
                            assets[path]={**inspect(path),"role":"Emby 已关联外挂字幕"}
                        else:issues.append(str(path))
        with db(self.amane) as a:resources=cache_assets(a,Path(self.cfg["amaneData"]),film["meta"])
        for rec in resources:
            p=Path(rec["path"]);assets[p]={**inspect(p),"role":"Amane 专属图片缓存"}
        auxiliary_retained = []
        if deep:
            for path, data in list(assets.items()):
                if path in videos or data['role']=="Amane 专属图片缓存":
                    continue
                try:
                    observed = snapshot(path)
                    require(all(data[key]==observed[key] for key in stable_fields),
                            "读取内容时辅助文件身份发生变化")
                    assets[path] = {**data,"contentSha256":observed['contentSha256']}
                except (ValueError,OSError) as error:
                    mark_unproven(path,str(error),False)
                    auxiliary_retained.append(str(path))
                    del assets[path]

        counts=Counter(a['fileId'] for a in assets.values());unique={a['fileId']:a for a in assets.values()}
        estimate=sum(a['allocated'] for i,a in unique.items() if counts[i]==a['links'])
        shared=len(r.get('siblings') or [])>1 or any(key!=k and row.get('hash')==r['hash'] and row.get('stage') not in ('excluded','archived-user') for key,row in self.rows.items())
        retained=list(shared_paths)+auxiliary_retained
        if deep:
            for identity,data in unique.items():
                if data['links']>counts[identity]:
                    existing=names(data['path'])
                    require(len(existing)==data['links'],"硬链接列表发生变化")
                    retained.extend(n for n in existing if Path(n) not in assets)
        film.update(resources=resources,retained=sorted(retained),files=sorted(assets.values(),key=lambda x:x['path']),hosts=[],shared=shared,
                    issues=sorted(set(issues)),identityUnproven=unproven,bytes=estimate,
                    sourceStatus="原件已核实" if src in assets else "原件身份待核实",
                    libraryStatus="片库已核实" if target in assets else "片库身份待核实",
                    embyStatus="已入库 "+film['item'] if film['item'] else "未索引",
                    taskIds=[r.get(f) for f in ('refreshId','scrapeId','organizeId') if r.get(f)])
        return film
