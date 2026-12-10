"""Single-film deletion transactions. The PowerShell caller owns the AVBD state locks."""
import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

from deletion_catalog import Catalog, db, require, read, cache_assets, sha
from deletion_ntfs import (ContentVersionError, inspect, unlink, names, present, retry_sharing,
                           require_content_grant, safe, verify_content)
from amane_deletion_api import AmaneApi, AmaneCleanup, METADATA_REASONS, task_scope

def store(path,data):
    path.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=path.parent,delete=False) as f:
        json.dump(data,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    try:os.replace(f.name,path)
    finally:Path(f.name).unlink(missing_ok=True)

class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self,*args):raise ValueError("本机服务发生重定向")

class Services:
    def __init__(self,cfg):self.cfg=cfg
    def call(self,route,body=None):
        base=self.cfg['embyUrl']+"/emby"
        require(re.fullmatch(r'http://127\.0\.0\.1:\d+(?:/emby)?',base),"服务地址不是回环接口")
        headers={"X-Emby-Token":os.environ.get('AVBD_REMOVE_EMBY','')}
        headers["Content-Type"]="application/json"
        req=Request(base+route,headers=headers,data=None if body is None else json.dumps(body).encode())
        try:
            with build_opener(ProxyHandler({}),LocalOnly()).open(req,timeout=26) as response:
                raw=response.read()
                return json.loads(raw) if raw else {}
        except (URLError, TimeoutError) as error:
            hint = ''
            if getattr(getattr(error,'reason',None),'winerror',None)==10061:
                hint = '；请启动观影模式 B 中的 Emby'
            raise ValueError(f"Windows → Emby {req.get_method()} {base}{route.split('?')[0]}：{error}{hint}") from error
    def idle(self,p):
        require(self.call('/System/Info/Public')['Id']==self.cfg['embyServerId'],"Emby 实例不匹配")
        if p['item']:
            require(p['item'].isdigit(),"Emby 条目标识无效")
            matches=self.call('/Items?Ids='+p['item']+'&Fields=Path').get('Items',[])
            require(all(str(x['Id'])==p['item'] and Path(x['Path'])==Path(p['target']) for x in matches),"Emby 在线条目与预览路径不一致")
        paths={str(Path(f['path'])).casefold() for f in p['files']}
        for session in self.call('/Sessions'):
            now=session.get('NowPlayingItem') or {}
            require(not now or (str(now.get('Id'))!=p['item'] and str(now.get('Path','')).casefold() not in paths),"影片正在播放，等待播放会话结束")
    def index_absent(self,p):
        return not p['item'] or not self.call('/Items?Ids='+p['item']+'&Fields=Path').get('Items')
    def forget_item(self,p):
        self.call('/Library/Media/Updated',{"Updates":[{"Path":p['target'],"UpdateType":"Deleted"}]})
        if not p['item'] or self.index_absent(p):
            return
        # Refresh only the verified single-film parent. A filesystem notification
        # alone may be accepted while the server retains its old movie record.
        with db(Path(self.cfg['embyData'])/'data/library.db') as e:
            parent=e.execute("""select folder.Id,folder.Path from MediaItems movie
                join MediaItems folder on folder.Id=movie.ParentId
                where movie.Id=? and movie.Path=? collate nocase and folder.Type=3
                and not exists(select 1 from MediaItems other where other.ParentId=folder.Id and other.Id!=movie.Id)""",
                (p['item'],p['target'])).fetchone()
        if parent and Path(parent['Path'])==Path(p['target']).parent:
            self.call(f"/Items/{int(parent['Id'])}/Refresh?Recursive=true&MetadataRefreshMode=ValidationOnly&ImageRefreshMode=ValidationOnly&ReplaceAllMetadata=false&ReplaceAllImages=false",{})


def associated_tasks(con,p):
    # The task list API does not search exact payload media IDs or paths.
    tasks=[]
    for row in con.execute("select id,type,status,payload from tasks"):
        data=json.loads(row['payload'] or '{}')
        if not isinstance(data,dict):continue
        related, owned=task_scope(data,p)
        if related:
            require(str(row['status']).lower() not in ('running','queued','pending'),"Amane 正在处理该影片")
            if owned and str(row['status']).lower() in ('done','failed'):
                tasks.append(row['id'])
    return sorted(tasks)

def file_step(plan,asset):
    path=asset['path']
    if path==plan['target']:
        same=any(f['path']==plan['source'] and f['fileId']==asset['fileId'] for f in plan['files'])
        title='删除片库硬链接' if same else '删除片库文件'
    elif path==plan['source']:
        title='删除原始文件'
    elif path==plan['staged']:
        title='删除 Amane 整理文件'
    else:
        title='删除'+asset['role']
    return title+'　'+path

def auxiliary_asset(plan, asset):
    protected = {Path(plan[key]) for key in ('source', 'target', 'staged')}
    roles = {'影片附属文件', '影片图片', 'Emby 已关联外挂字幕', 'Emby 专属缓存'}
    suffixes = {'.nfo', '.srt', '.ass', '.ssa', '.vtt', '.sub', '.idx',
                '.jpg', '.jpeg', '.png', '.webp', '.bif'}
    return (asset.get('role') in roles and Path(asset['path']) not in protected
            and Path(asset['path']).suffix.lower() in suffixes)


def auxiliary_change_reason(entry):
    labels = {'fileId': 'NTFS File ID 变化', 'written': '最后写入时间变化',
              'created': '创建时间变化', 'size': '文件大小变化', 'links': '硬链接数量变化',
              'contentSha256': '内容版本变化'}
    expected, observed = entry.get('expected'), entry.get('observed')
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return '辅助文件变化原因未核实，已保留'
    changes = [label for key, label in labels.items()
               if key in expected and key in observed and expected[key] != observed[key]]
    if not changes:
        return '辅助文件变化原因未核实，已保留'
    prefix = '辅助文件 ' if changes[0].startswith('NTFS ') else '辅助文件'
    return prefix+'、'.join(changes)+'，已保留'


def skipped_details(snapshot):
    return [auxiliary_change_reason(entry)+'　'+entry.get('path', '路径未记录')
            for entry in snapshot.get('skippedFiles', {}).values()]


def progress(t):
    p=t['plan']
    stages=[]
    if t['mode']=='delete':
        stages.extend((f['path'],file_step(p,f)) for f in p['files'] if f['role']!='Amane 专属图片缓存')
        stages.extend([('Amane','清理 Amane 任务及媒体记录，核验其他关联'),('磁盘核验','核验影片目标及已保留辅助文件'),('Emby','清理 Emby 条目并核验索引')])
    stages.append(('控制中心','清理控制中心记录'))
    result=[]
    for key,title in stages:
        if key in t.get('skippedFiles', {}):
            state=auxiliary_change_reason(t['skippedFiles'][key])
        elif key in t['done'] or (key=='磁盘核验' and t.get('diskVerified')):
            state='已完成'
        elif key==t.get('current'):
            state='失败' if t['phase']=='PARTIAL_FAILURE' else '进行中'
        else:
            state='待执行'
        result.append(state+'　'+title)
    return result


def amane_result(snapshot):
    state = snapshot.get('amaneSteps', {})
    default = 'NOT_APPLICABLE' if snapshot.get('mode') == 'records' else 'NOT_VERIFIED'
    tasks = []
    for key, status in state.get('tasks', {}).items():
        item = dict(id=key,status=status)
        if status == 'RETAINED_EXTERNAL_SUCCESSOR':
            item.update(reason='部分 Amane 任务因存在外部后继而保留',
                        successorIds=state.get('externalSuccessors', {}).get(key, []))
        tasks.append(item)
    media = state.get('media', default)
    media_reason = {'ABSENT':'Amane 已确认目标媒体记录不存在',
                    'UNCONFIRMED':'Amane 目标媒体身份或删除结果未确认'}.get(media,'')
    metadata = state.get('metadata', default)
    resource = state.get('resources', {})
    # Revision-1 wrote a retention marker at precheck without observing a cache.
    resource_status = resource.get('status', default) if resource.get('checked') else default
    records, files = (resource.get('recordCount'), resource.get('fileCount')) if resource.get('checked') else (None,None)
    resource_reason = ''
    if resource_status == 'RETAINED_NO_PER_RESOURCE_API':
        noun = '图片缓存' if files else '图片缓存记录'
        resource_reason = f'Amane {noun}因缺少单资源删除接口而保留'
    elif resource_status == 'NO_KNOWN_CACHE':
        resource_reason = '在可核实的图片关联中未发现 Amane 缓存记录'
    elif resource_status == 'NOT_VERIFIED':
        resource_reason = 'Amane 图片缓存状态未核实，无法确认是否存在残留'
    return dict(tasks=tasks, media=dict(status=media,reason=media_reason),
                metadata=dict(status=metadata,reason=state.get('metadataReason',METADATA_REASONS.get(metadata,''))),
                resources=dict(status=resource_status,reason=resource_reason,recordCount=records,fileCount=files))


def retention_details(outcome):
    reasons = [outcome[k]['reason'] for k in ('metadata','resources')
               if outcome[k]['status'].startswith('RETAINED_')]
    if outcome['resources']['status'] == 'NOT_VERIFIED':
        reasons.append(outcome['resources']['reason'])
    if retained := next((t for t in outcome['tasks'] if t['status']=='RETAINED_EXTERNAL_SUCCESSOR'),None):
        reasons.append(retained['reason'])
    return reasons


def completed_description(snapshot, outcome):
    if snapshot.get('mode') != 'delete':
        return '记录移除完成。'
    return '；'.join(['影片删除完成',*retention_details(outcome),*skipped_details(snapshot)])+'。'


def status_snapshot(snapshot):
    result = {k:snapshot.get(k) for k in ('id','phase','description','done','error','fileBlock')}
    outcome = result['amaneResult'] = amane_result(snapshot)
    resource = outcome['resources']
    records, files = resource['recordCount'], resource['fileCount']
    result.update(resource_records_count=records,resource_files_count=files,
                  resource_status=resource['status'],resource_reason=resource['reason'])
    if snapshot['phase'] == 'COMPLETED':
        result['description'] = completed_description(snapshot,outcome)
    details = []
    if snapshot.get('mode')=='delete' and (snapshot['phase']=='COMPLETED' or 'Amane' in snapshot.get('done',[])):
        entries = '未核实' if records is None else f'{records} 条'
        disk = '未核实' if files is None else f'{files} 个'
        details.append(f"Amane Resource 数据库记录 {entries}，磁盘文件 {disk}（{resource['reason']}）")
    for task in outcome['tasks']:
        if task['status']=='RETAINED_EXTERNAL_SUCCESSOR' and task['successorIds']:
            successors = '、'.join(map(str,task['successorIds']))
            details.append(f"Amane 任务 {task['id']} 已保留，外部后继任务 {successors}")
    result['amaneDetails'] = details
    warnings = retention_details(outcome) if snapshot['phase']=='COMPLETED' or details else []
    skipped = skipped_details(snapshot)
    if skipped and snapshot['phase'] == 'PARTIAL_FAILURE':
        result['error'] = '；'.join([result.get('error') or '删除尚未完成', *skipped])
    result['skippedFiles'] = [dict(entry, reason=auxiliary_change_reason(entry))
                              for entry in snapshot.get('skippedFiles', {}).values()]
    result['steps'] = progress(snapshot)+warnings+details+skipped_details(snapshot)
    return result


def expose_transaction(snapshot):
    return {**{k:v for k,v in snapshot.items() if k!='amaneSteps'}, **status_snapshot(snapshot)}


def image_urls(value):
    if isinstance(value,str):
        yield value
    elif isinstance(value,(list,dict)):
        for item in value.values() if isinstance(value,dict) else value:
            yield from image_urls(item)


class Manager:
    def __init__(self,cfg,services=None):
        self.c=Catalog(cfg);self.s=services or Services(cfg)
        self.amane_api=AmaneApi(cfg)
        self.state=self.c.state;self.tx=self.state/'film-deletions'
    def listing(self):
        films=[];issues=[];pending=[]
        for key in self.c.rows:
            if key in self.c.tombstones:continue
            try:
                p=self.c.manifest(key,False)
                issues.extend(dict(key=key,name=Path(s).name,reason="文件归属待核验："+s) for s in p['issues'])
                films.append({k:v for k,v in p.items() if k not in ('files','hosts')})
            except (ValueError,OSError,KeyError,IndexError) as e:
                issues.append(dict(key=key,name=Path(self.c.rows[key].get('source','')).name,reason=str(e)))
        for path in self.tx.glob('*.json'):
            t=read(path,{})
            if 'children' not in t and t.get('confirmed') and t['phase']!='COMPLETED':
                pending.append(dict(id=t['id'],name=t['plan']['name'],poster=t['plan']['poster'],phase=t.get('description',t['phase']),reason=t.get('error','')))
        batches=[dict(id=b['id'],phase=b['phase']) for f in self.tx.glob('batch-*.json')
                 if (b:=read(f,{})).get('confirmed') and b['phase']!='COMPLETED']
        return dict(films=films,issues=issues,pending=pending,batches=batches)
    def plan(self,key,owner=None):
        require(key not in self.c.tombstones or (owner and self.c.tombstones[key].get("txn")==owner),"影片任务已移除")
        p=self.c.manifest(key)
        paths={Path(f['path']) for f in p['files']}
        for other,r in self.c.rows.items():
            if other==key:continue
            if any(r.get(n) and Path(r[n]) in paths for n in ('source','target','originalSource')):
                p['issues'].append("另一项任务也引用此路径："+other)
        with db(self.c.amane) as a:p['taskIds']=associated_tasks(a,p)
        row=self.c.rows[key]
        # Records-only retention semantics use AVBD's own saved provenance.
        ids={str(row.get(field) or '') for field in ('thunderTaskId','hostJob')}
        p['recordIssueTaskIds']=sorted(x for x in ids if x.isdecimal())
        return p
    def preview(self,key,mode):
        require(mode in ('delete','records'),"操作无效")
        p=self.plan(key);uid=uuid.uuid4().hex
        t=dict(id=uid,plan=p,mode=mode,phase='WAITING_CONFIRMATION',confirmed=False,done=[],log=[],released=0)
        store(self.tx/(uid+'.json'),t);return t
    def amane_precheck(self,p,cleanup):
        cleanup.verify_media()
        with db(self.c.amane) as a:
            require(set(associated_tasks(a,p))<=set(p['taskIds']),"Amane 关联任务已变化")
            if cleanup.state.get('media') != 'ABSENT':
                missing=[r for r in p['resources'] if not present(r['path'])]
                if missing:
                    # Detect a previously checked, now missing cache that became shared.
                    candidates=cache_assets(a,Path(self.c.cfg['amaneData']),p['meta'],allow_missing=True)
                    for r in missing:
                        still_registered=a.execute("select 1 from resources where id=?",(r['id'],)).fetchone()
                        require(not still_registered or r in candidates,"Amane 图片已被共享或身份发生变化")
        cleanup.pending_tasks()
    def amane_resources(self,p):
        """Read evidence for the target's current and previewed image cache entries."""
        result = dict(checked=True,status='NOT_VERIFIED',recordCount=None,fileCount=None)
        try:
            with db(self.c.amane) as a:
                metadata = a.execute("select * from metadata where id=?",(p['meta'],)).fetchone()
                urls = {url for field in ('poster_urls','thumb_urls','extrafanart_urls')
                        if metadata and field in metadata.keys()
                        for url in image_urls(json.loads(metadata[field] or 'null'))}
                known = {r['id'] for r in p['resources']}
                records = {tuple(row) for url in urls for row in
                           a.execute("select rowid,file_path from resources where url=?",(url,))}
                if known:
                    records.update(tuple(row) for rid in known for row in
                                   a.execute("select rowid,file_path from resources where id=?",(rid,)))
            result['recordCount'] = len(records)
            root = Path(self.c.cfg['amaneData'])/'resources'
            def existing_cache(rel):
                require(not rel.anchor and '..' not in rel.parts and ':' not in str(rel),
                        'Amane 图片缓存路径超出资源目录')
                path = root/rel
                return present(path) and safe(path).is_file()
            files = set()
            for _,path in records:
                require(isinstance(path,str) and bool(path),'Amane 图片缓存路径无法核实')
                rel = Path(path)
                if existing_cache(rel):
                    files.add(root/rel)
            # A previously verified file may still exist after someone removes
            # its Resource row. Use the saved digest before counting that file.
            for entry in p['resources']:
                path = Path(entry['path'])
                if path not in files and existing_cache(path.relative_to(root)):
                    require(sha(path)==entry['digest'],'预览时确认的 Amane 缓存文件身份已变化')
                    files.add(path)
            result.update(status='RETAINED_NO_PER_RESOURCE_API' if records or files else 'NO_KNOWN_CACHE',
                          fileCount=len(files))
        except (OSError,ValueError,sqlite3.Error):
            # Cache visibility cannot block the independent film deletion.
            pass
        return result
    def emby(self,p):
        require(not present(p['target']),"片库路径仍存在")
        with db(self.c.emby) as e:
            existing=e.execute('select id,path from MediaItems where Type=5 and (id=? or path=? collate nocase)',(p['item'],p['target'])).fetchall()
        require(all(str(row['id'])==str(p['item']) and Path(row['path'])==Path(p['target']) for row in existing),'Emby 条目身份发生变化')
        if not existing and self.s.index_absent(p):
            return
        self.s.forget_item(p)
        for _ in range(60):
            with db(self.c.emby) as e:
                rows=e.execute('select id,path from MediaItems where Type=5 and (id=? or path=? collate nocase)',(p['item'],p['target'])).fetchall()
            if not rows and self.s.index_absent(p):return
            require(all(Path(x['path'])==Path(p['target']) for x in rows),"Emby ID 已属于其他路径")
            time.sleep(0.4)
        raise ValueError("等待 Emby 确认移除确切路径")
    def clean(self,p,mode):
        key=p['key'];digest=p['hash']
        hidden=read(self.state/'film-removals.json',{})
        from local_media import stamp
        stamps={f['path']:stamp(Path(f['path'])) for f in p['files'] if mode=='records' and Path(f['path']).is_file()}
        hidden[key]=dict(hash=digest,shared=p['shared'],source=p['source'],mode=mode,stamps=stamps)
        store(self.state/'film-removals.json',hidden)
        # Physical deletion finalizes only film-local projections and state.
        tables=('verified-publications','library-refresh','verified-historical-films')
        if mode=='records':
            tables+=('download-intake','native-completion','manual-recovery-checks','task-history',
                     'task-view-thunder','native-piece-cache','task-view-durations','reconciliation-status')
        for name in tables:
            path=self.state/(name+'.json')
            if not path.exists():continue
            data=read(path,{})
            if name=='library-refresh':
                data['entries']=[r for r in data.get('entries',[]) if Path(r['path'])!=Path(p['target'])]
                data['library_refresh_pending']=bool(data['entries'])
            elif name=='verified-publications':data.pop(p['target'],None)
            elif name=='verified-historical-films':data=[r for r in data if r.get('target')!=p['target']]
            elif name=='task-view-thunder':
                if not p['shared']:data=[r for r in data if r.get('hash')!=digest]
            elif name=='native-piece-cache':
                data={k:v for k,v in data.items() if not k.startswith(key+':')}
            elif name=='task-view-durations':
                for f in p['files']:data.pop(f['path'],None)
            elif name=='reconciliation-status':
                retired=(set(p.get('recordIssueTaskIds',[])) if not p['shared'] else set())
                retired.update(h['id'] for h in p.get('hosts',[]) if not h['shared'])
                data['manualIssues']=[r for r in data.get('manualIssues',[]) if str(r.get('task')) not in retired]
            elif name in ('task-history','manual-recovery-checks'):
                if not p['shared']:data.pop('th:'+digest,None);data.pop('local:'+digest,None)
            else:data.pop(key,None)
            store(path,data)
        for name in {digest,Path(p['source']).parent.name}:
            if not re.fullmatch('[a-f0-9]{40,64}',name):continue
            proof=self.state/'local-imports'/(name+'.json')
            if proof.exists() and read(proof,{}).get('key')==key:proof.unlink()
        if (self.state/'local-media.sqlite').exists():
            with db(self.state/'local-media.sqlite',True) as l,l:
                for f in p['files']:l.execute("delete from imports where path=? collate nocase and digest in (?,?)",(f['path'],digest,Path(p['source']).parent.name))
    def run(self,uid,confirm=False):
        require(re.fullmatch('[a-f0-9]{32}',uid),"删除事务编号无效")
        path=self.tx/(uid+'.json');t=read(path,{})
        require(t.get('id')==uid,"删除事务不存在")
        if t['phase']=='COMPLETED':return t
        p=t['plan']
        require(t['confirmed'] or confirm,"需要最终确认")
        if not t['confirmed']:
            require(self.plan(p['key'])==p,"预览已经变化，请重新打开")
            require(t['mode']=='records' or not p['issues'],"存在归属不明的资产，请先复核")
            t['confirmed']=True;store(path,t)
        def mark(label,phase,description):
            t.update(current=label,phase=phase,description=description,error='')
            t.pop('fileBlock',None)
            store(path,t)
        def file_wait(details):
            t['fileBlock']=details
            t.setdefault('fileWaits',[]).append(details)
            t['phase']='WAITING_FILE_RELEASE'
            t['description']=f"等待文件释放（Win32 {details['winerror']}）"
            store(path,t)
        def step(label,phase,action,description=None):
            if label in t['done']:return
            mark(label,phase,description or label)
            action()
            if label in t.get('skippedFiles', {}):
                return
            t['done'].append(label);t['log'].append([time.time(),label,'完成']);store(path,t)
        try:
            guard=read(self.state/'film-removals.json',{})
            require(guard.get(p['key'],{}).get('txn',uid)==uid,"此影片已有另一笔确认事务")
            if p['key'] not in guard:
                guard[p['key']]=dict(txn=uid,mode='pending',hash=p['hash'],shared=p['shared'],source=p['source'])
                store(self.state/'film-removals.json',guard)
            if t['mode']=='delete':
                mark('文件身份','PRECHECK','核验原事务中的目标路径及 NTFS File ID')
                def check_asset(asset, content=False):
                    if not present(asset['path']):
                        return
                    require(asset['path'] not in t['done'],'已删除路径被重新创建：'+asset['path'])
                    if auxiliary_asset(p,asset) and asset['path'] in t.get('skippedFiles',{}):
                        return
                    current=inspect(asset['path'])
                    fields=('fileId','size','written','created')
                    changed=[key for key in fields if current[key]!=asset[key]]
                    if auxiliary_asset(p,asset) and current['links']!=asset.get('links'):
                        changed.append('links')
                    if not changed and content:
                        try:
                            fingerprint = tuple(current[key] for key in fields) + (asset["contentSha256"],)
                            if fingerprint not in version_checked:
                                verify_content(asset)
                                version_checked.add(fingerprint)
                        except ContentVersionError:
                            if not auxiliary_asset(p,asset):
                                raise
                            changed.append('contentSha256')
                    if changed and auxiliary_asset(p,asset):
                        expected={key:asset.get(key) for key in (*fields,'links')}
                        observed={key:current[key] for key in (*fields,'links')}
                        if 'contentSha256' in changed:
                            expected['contentSha256']=asset['contentSha256']
                            observed['contentSha256']=None
                        reason='原授权辅助文件的属性或身份已变化：'+', '.join(changed)
                        entry=dict(path=asset['path'],role=asset['role'],
                                   status='SKIPPED_IDENTITY_CHANGED',reason=reason,
                                   expected=expected,observed=observed,observedAt=time.time())
                        try:
                            entry['observedLinkPaths']=names(asset['path'])
                        except OSError as error:
                            entry['linkInspectionError']=dict(winerror=getattr(error,'winerror',None),reason=str(error))
                        t.setdefault('skippedFiles',{})[asset['path']]=entry
                        t['log'].append([time.time(),asset['path'],reason+'；保留当前文件'])
                        store(path,t)
                        return
                    require(not changed,'主视频或未确认角色文件身份已变化，需重新核验并确认：'+asset['path'])
                physical=[f for f in p['files'] if f['role']!='Amane 专属图片缓存']
                require(not p.get('issues'),"IDENTITY_UNPROVEN：原事务存在未授权的文件路径")
                require(physical,"IDENTITY_UNPROVEN：原事务没有已授权的物理文件")
                version_checked = set()
                for asset in physical:
                    require_content_grant(asset)
                    retry_sharing(asset['path'],lambda:check_asset(asset,True),file_wait)
                if 'Amane' not in t['done']:
                    mark('Amane 核验','PRECHECK','核验 Amane 媒体与任务')
                    amane_state=t.setdefault('amaneSteps',{})
                    cleanup=AmaneCleanup(self.amane_api,p,amane_state,lambda:store(path,t))
                    self.amane_precheck(p,cleanup)
                if 'Emby' not in t['done']:
                    mark('Emby 播放会话','PRECHECK','连接 Emby 并核验影片身份与播放会话')
                    self.s.idle(p)
                def skipped(asset):
                    return auxiliary_asset(p,asset) and asset['path'] in t.get('skippedFiles',{})
                planned_paths={Path(f['path']) for f in physical if not skipped(f)}
                for f in physical:
                    def erase():
                        if skipped(f):
                            return
                        if present(f['path']):
                            check_asset(f)
                            if skipped(f):
                                return
                            if 'Emby' not in t['done']:
                                self.s.idle(p)
                            live=names(f['path'])
                            keep={n for n in live if Path(n) not in planned_paths}
                            t['observedLinks']=sorted(set(t.get('observedLinks',[])) | keep)
                            try:
                                t['released']+=unlink(f)
                            except ValueError as error:
                                # Reinspect an eligible auxiliary if the last handle
                                # refused it after preflight.
                                if isinstance(error,ContentVersionError):
                                    version_checked.clear()
                                check_asset(f,isinstance(error,ContentVersionError))
                                if not skipped(f):
                                    raise
                    step(f['path'],'REMOVING_FILES',lambda:retry_sharing(f['path'],erase,file_wait),file_step(p,f))
                require(not any(present(f['path']) for f in physical if not skipped(f)),"已有目标路径被重新创建，请核查")
                if 'Amane' not in t['done']:
                    def clean_amane():
                        self.amane_precheck(p,cleanup)
                        cleanup.cleanup()
                        if not amane_state.get('resources',{}).get('checked'):
                            amane_state['resources']=self.amane_resources(p)
                            store(path,t)
                    step('Amane','REMOVING_AMANE',clean_amane,'清理 Amane 任务和媒体记录')
                mark('磁盘核验','VERIFYING_FILES','核验影片目标与已保留辅助文件')
                require(not any(present(f['path']) for f in physical if not skipped(f)),"仍有目标文件尚未移除")
                t['diskVerified']=True
                retained_auxiliary=[f['path'] for f in physical if skipped(f)]
                retained_auxiliary_links=[name for entry in t.get('skippedFiles',{}).values()
                                          for name in entry.get('observedLinkPaths',[])]
                t['diskFullyRemoved']=not any(present(name) for name in retained_auxiliary)
                t['remainingLinks']=[n for n in sorted(set(p['retained']+t.get('observedLinks',[])+retained_auxiliary+retained_auxiliary_links)) if os.path.lexists(n)]
                step('Emby','REMOVING_EMBY',lambda:self.emby(p),'清理 Emby 条目并验证索引')
            step('控制中心','CLEANING_RECORDS',lambda:self.clean(p,t['mode']))
            description=completed_description(t,amane_result(t))
            t.update(phase='COMPLETED',description=description,error='')
        except Exception as ex:
            t.update(phase='PARTIAL_FAILURE',error=t.get('description','事务核验')+'：'+str(ex))
        if t['phase']=='PARTIAL_FAILURE':t['log'].append([time.time(),t.get('current','核验'),t['error']])
        store(path,t);return t

def execute(m,op,uid=None):
    if op.startswith('batch-'):
        from deletion_batch import batch_preview,batch_run
        preview = op in ('batch-delete','batch-records')
        if preview:
            result=batch_preview(m,uid.split(','),op.removeprefix('batch-'))
        else:
            require(re.fullmatch('[a-f0-9]{32}',uid),'无效批次')
            if op=='batch-pause':
                (m.tx/('pause-'+uid)).touch()
                return dict(id=uid,phase='PAUSING')
            if op=='batch-status':
                result=read(m.tx/('batch-'+uid+'.json'),{})
            else:
                (m.tx/('pause-'+uid)).unlink(missing_ok=True)
                result=batch_run(m,uid,op=='batch-confirm')
        children=[read(m.tx/(cid+'.json'),{}) for cid in result['children']]
        result['transactions']=[expose_transaction(t) if t else t for t in children] if not preview else children
    elif op=='status':
        require(re.fullmatch('[a-f0-9]{32}',uid),'无效事务编号')
        snapshot=read(m.tx/(uid+'.json'),{})
        require(snapshot.get('id')==uid,'事务不存在')
        result=status_snapshot(snapshot)
    elif op=='list':result=m.listing()
    elif op in ('records','delete'):result=m.preview(uid,op)
    elif op in ('confirm','resume'):result=expose_transaction(m.run(uid,op=='confirm'))
    else:raise ValueError("操作无效")
    if op in ('list','delete','records'):
        from deletion_identity import identify
        publications=read(m.state/'verified-publications.json',{})
        for film in result['films'] if op=='list' else [result['plan']]:
            film['identity']=identify(m.c,film,publications)
    if op in ('delete','records','batch-delete','batch-records'):
        from deletion_batch import group
        from deletion_identity import identify
        publications=read(m.state/'verified-publications.json',{})
        for transaction in result['transactions'] if op.startswith('batch-') else [result]:
            film=transaction['plan']
            film['identity']=identify(m.c,film,publications)
            film['sharedMembers']=group(m.c,film)
    return result


if __name__=='__main__':
    import sys
    try:
        m=Manager(read(Path(__file__).with_name('settings.json'),{}))
        print(json.dumps(execute(m,*sys.argv[1:3])))
    except Exception as e:print(json.dumps({"error":str(e)}))
