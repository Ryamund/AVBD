"""Read-only AVBD download-instance identity and original BT member selection.

No downloader API calls. A bridge job UUID is an actual submission instance,
not an intake member. Created time binds its generation across host retries.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

VIDEO={'.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.m2ts','.wmv'}

def read(path,default):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else default

def connect(path):
    return sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)

def identity(job,digest,created,host=None):
    if not re.fullmatch('[a-f0-9]{32}',str(job)) or not re.fullmatch('[a-f0-9]{40}',str(digest)):
        raise ValueError('下载实例身份缺少可追溯的桥接任务 ID')
    if type(created) not in (int,float) or created<=0:raise ValueError('下载实例缺少创建时间')
    generation=hashlib.sha256(f'{job}/{digest}/{float(created):.6f}'.encode()).hexdigest()
    return dict(key='download-'+job,taskGeneration=generation,generationOrigin='download-instance-v1',
                jobId=job,hash=digest,created=created,hostJob=str(host or ''))

def instances(cfg):
    path=Path(cfg['thunderRoot'])/'Data/tasks.sqlite'
    if not path.is_file():return []
    with connect(path) as db:
        rows=db.execute('select j.id,j.infohash,j.created,j.worker_id,j.folder,j.state,r.spec from jobs j left join resolved r on r.hash=j.infohash').fetchall()
    result=[]
    for job,h,created,host,folder,status,spec in rows:
        try:
            item=identity(job,h,created,host)
            item.update(folder=folder,status=status,files=json.loads(spec or '{}').get('files',[]))
        except (ValueError,TypeError,AttributeError):
            # A malformed unrelated projection cannot block independent tasks.
            continue
        result.append(item)
    return result

def find(cfg,key='',digest='',host=''):
    hits=[r for r in instances(cfg) if (not key or r['key']==key) and (not digest or r['hash']==digest)
          and (not host or str(host) in (r['hostJob'],r['jobId']))]
    if len(hits)!=1:raise ValueError('下载实例不存在或归属不唯一，未改变任务')
    return hits[0]

def bind(cfg,record):
    if record.get('downloadInstanceKey') and record.get('downloadInstanceGeneration'):return record
    if record.get('provider') not in ('thunder','native-thunder') and record.get('originalProvider')!='迅雷':return record
    try:item=find(cfg,digest=record['hash'],host=record.get('thunderTaskId') or record.get('hostJob',''))
    except (ValueError,KeyError):return record
    record.update(downloadInstanceKey=item['key'],downloadInstanceGeneration=item['taskGeneration'])
    return record

def largest(files):
    candidates=[(i,f) for i,f in enumerate(files) if Path(f.get('path','')).suffix.lower() in VIDEO
                and type(f.get('size')) is int and f['size']>0]
    return max(candidates,key=lambda pair:(pair[1]['size'],-pair[0]),default=None)

def preference(cfg,item):
    return read(Path(cfg['state'])/'download-selections.json',{}).get(item['key']+'/'+item['taskGeneration'],{})

def selected(cfg,item):
    chosen=preference(cfg,item)
    if chosen:
        return next(((i,f) for i,f in enumerate(item['files']) if f.get('index',i)==chosen.get('index')),None)
    return largest(item['files'])

def native_files(cfg,item):
    path=Path(os.environ.get('ProgramFiles(x86)',r'C:\Program Files (x86)'))/'Thunder Network/Thunder/Profiles/TaskDb.dat'
    if not path.is_file():return None
    with connect(path) as db:
        n=db.execute('select t.TaskId,t.SavePath,t.Name,b.InfoId from TaskBase t join BtTask b on b.TaskId=t.TaskId where t.TaskId=?',(item['hostJob'],)).fetchone()
        if not n:return None
        if not isinstance(n[3],bytes) or n[3].hex()!=item['hash']:raise ValueError('迅雷实例来源身份不一致')
        # Original BT list, including unreceived/unselected members. Never use disk size to choose.
        files=[dict(index=i,path=str(Path(p.rstrip('\0'))/f.rstrip('\0')),size=s,received=got,status=status)
               for i,p,f,s,got,status in db.execute('select FileIndex,FilePath,FileName,FileSize,ReceivedSize,Status from BtFile where BtTaskId=? order by FileIndex',(n[0],))]
    return dict(folder=n[1].rstrip('\0'),name=n[2].rstrip('\0'),files=files)

def describe(cfg,item):
    original=native_files(cfg,item)
    if original:item=dict(item,files=original['files'])
    chosen=selected(cfg,item)
    root=Path(item.get('folder') or (original or {}).get('folder') or '')
    if not root.is_absolute():raise ValueError('任务缺少可信的绝对下载目录')
    # A native path is only accepted for this exact host and InfoHash, within the job root.
    native_root=Path(original['folder']) if original else root
    if native_root!=root and not native_root.is_relative_to(root):raise ValueError('原生任务保存目录与 AVBD 实例不符')
    expected=root;reason='无法识别主片：任务清单中没有视频，请重新确认主视频';member=None
    if chosen:
        pos,member=chosen;rel=Path(member['path'])
        if rel.is_absolute() or rel.drive or '..' in rel.parts or ':' in str(rel):raise ValueError('主视频相对路径无效')
        paths=[native_root/rel]
        if original and Path(original['name']).name==original['name']:paths.insert(0,native_root/original['name']/rel)
        expected=next((p for p in paths if p.is_file()),paths[0])
        remembered=preference(cfg,item).get('path')
        if remembered and Path(remembered).is_absolute():expected=Path(remembered)
        received=member.get('received');size=member.get('size')
        if received==0:reason='主视频未下载'
        elif type(received) is int and type(size) is int and received<size:reason='主视频下载不完整'
        elif not expected.is_file():reason='未找到主视频文件'
        elif type(received) is int and received==size:reason='文件完整性尚未确认'
        else:reason='主视频状态待核实'
    initial=expected.parent if chosen and expected.parent.is_dir() else native_root if native_root.is_dir() else root if root.is_dir() else None
    return dict(item,taskRoot=str(root),expectedPath=str(expected),initialDirectory=str(initial or ''),
                directoryExists=bool(initial),reason=reason,main=member,files=item['files'])

def allowed(cfg,item):
    tasks=read(Path(cfg['state'])/'task-cancellations.json',{}).get('tasks',{})
    return not tasks.get(item['key']+'/'+item['taskGeneration'],{}).get('requestedUtc')

def candidate(cfg,record):
    bind(cfg,record)
    key=record.get('downloadInstanceKey');gen=record.get('downloadInstanceGeneration')
    if not key:return record
    item=find(cfg,key=key)
    if item['taskGeneration']!=gen or not allowed(cfg,item):return None
    original=native_files(cfg,item)
    if original:item=dict(item,files=original['files'])
    choice=selected(cfg,item)
    if not choice or int(record['key'].rsplit('-',1)[1])!=choice[1].get('index',choice[0]):return None
    if preference(cfg,item):record['userDecision']='main'
    return record

if __name__=='__main__':
    try:
        cfg=read(Path(__file__).with_name('settings.json'),{})
        action,key,*args=sys.argv[1:]
        item=find(cfg,key=key) if key.startswith('download-') else find(cfg,digest=key)
        print(json.dumps(describe(cfg,item) if action=='describe' else item))
    except (OSError,ValueError,sqlite3.Error,KeyError) as error:print(json.dumps(dict(error=str(error))))
