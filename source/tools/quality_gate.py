"""Reviewed allowlist runner. Classification is not an OS security sandbox."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import ctypes
from ctypes import wintypes
import uuid
from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = ('SAFE_UNIT','SAFE_INTEGRATION','FORMAL_ENVIRONMENT','GUI_INTERACTION','DESTRUCTIVE_OR_LEGACY')
SAFE = CATEGORIES[:2]
EFFECTS = ('productionDatabase','productionFiles','productionServices','visibleWindow','gpu','stopExistingTasks','testMedia')

def now(): return datetime.now(timezone.utc).isoformat()
def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def below(root, name):
    path=(root/name).resolve()
    if not path.is_relative_to(root.resolve()): raise ValueError('Path escapes project: '+name)
    return path
def version(root): return ET.parse(root/'ControlCenter/AVBD.ControlCenter.csproj').findtext('.//Version')
def candidates(root):
    result=set()
    for directory in ('ControlCenter/tests','XunleiBridge','tools'):
        for p in (root/directory).rglob('*'):
            rel=p.relative_to(root)
            if any(x.lower() in ('bin','obj','__pycache__','artifacts','dependencies','.git') for x in rel.parts): continue
            if not p.is_file() or p.suffix not in ('.py','.ps1','.cs','.cjs'): continue
            if ('tests' in rel.parts or p.name.lower().startswith(('test','verify','measure','invoke-'))
                    or p.name in ('GuiSmoke.cs','LegacyWindowReplay.cs')): result.add(rel.as_posix())
    result.add('ControlCenter/GuiSmoke.cs')
    return result
def inventory(root, catalog):
    entries=list(catalog['tests']);known={e['path'] for e in entries}
    for path in sorted(candidates(root)-known):
        entries.append(dict(id='UNREVIEWED-'+hashlib.sha256(path.encode()).hexdigest()[:12],name=path,
            path=path,module=path.split('/')[0],category='DESTRUCTIVE_OR_LEGACY',enabled=False,
            reason='新发现或未审查的测试/辅助脚本；副作用未知，禁止执行',effects={k:None for k in EFFECTS}))
    return entries
def policy(entry, root):
    if entry['category'] not in SAFE: return '此类别只能登记；本入口不提供 GUI、正式环境或危险测试执行开关'
    if not entry.get('enabled'): return entry['reason']
    if any(entry.get('effects',{}).get(k) is not False for k in EFFECTS): return '副作用审查未全部明确为 false'
    if entry.get('runner')!='unittest': return '未批准的执行器'
    hashes=entry.get('reviewedHashes',{})
    if entry['path'] not in hashes: return '测试本体缺少审查摘要'
    for name, expected in hashes.items():
        path=below(root,name)
        if not path.is_file() or digest(path)!=expected: return '已审查文件缺失或发生漂移：'+name
    return None
class Job:
    def __init__(self):
        if os.name != 'nt': raise OSError('Windows Job Object required')
        k=ctypes.WinDLL('kernel32',use_last_error=True);self.k=k
        k.CreateJobObjectW.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR];k.CreateJobObjectW.restype=wintypes.HANDLE
        k.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE];k.AssignProcessToJobObject.restype=wintypes.BOOL
        k.TerminateJobObject.argtypes=[wintypes.HANDLE,wintypes.UINT];k.TerminateJobObject.restype=wintypes.BOOL
        k.QueryInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.c_void_p];k.QueryInformationJobObject.restype=wintypes.BOOL
        k.CloseHandle.argtypes=[wintypes.HANDLE]
        self.handle=k.CreateJobObjectW(None,None)
        if not self.handle:raise ctypes.WinError(ctypes.get_last_error())
        class Basic(ctypes.Structure):
            _fields_=[('process_time',ctypes.c_longlong),('job_time',ctypes.c_longlong),('flags',wintypes.DWORD),('min_working',ctypes.c_size_t),('max_working',ctypes.c_size_t),('active_limit',wintypes.DWORD),('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
        class Io(ctypes.Structure):
            _fields_=[(name,ctypes.c_ulonglong) for name in ('read_ops','write_ops','other_ops','read_bytes','write_bytes','other_bytes')]
        class Extended(ctypes.Structure):
            _fields_=[('basic',Basic),('io',Io),('process_memory',ctypes.c_size_t),('job_memory',ctypes.c_size_t),('peak_process',ctypes.c_size_t),('peak_job',ctypes.c_size_t)]
        k.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD];k.SetInformationJobObject.restype=wintypes.BOOL
        info=Extended();info.basic.flags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(self.handle,9,ctypes.byref(info),ctypes.sizeof(info)):
            error=ctypes.get_last_error();k.CloseHandle(self.handle);raise ctypes.WinError(error)
    def assign(self,proc):
        if not self.k.AssignProcessToJobObject(self.handle,int(proc._handle)):raise ctypes.WinError(ctypes.get_last_error())
    def active(self):
        class Info(ctypes.Structure):
            _fields_=[('total_time',ctypes.c_longlong),('total_kernel',ctypes.c_longlong),('period_time',ctypes.c_longlong),('period_kernel',ctypes.c_longlong),('page_faults',wintypes.DWORD),('total',wintypes.DWORD),('active',wintypes.DWORD),('terminated',wintypes.DWORD)]
        info=Info()
        if not self.k.QueryInformationJobObject(self.handle,1,ctypes.byref(info),ctypes.sizeof(info),None):raise ctypes.WinError(ctypes.get_last_error())
        return info.active
    def terminate(self):
        if not self.k.TerminateJobObject(self.handle,1):raise ctypes.WinError(ctypes.get_last_error())
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            if self.active()==0:return True
            time.sleep(.05)
        return False
    def close(self):self.k.CloseHandle(self.handle)

def child_environment(tmp):
    keep=('PATH','SystemRoot','WINDIR')
    env={k:os.environ[k] for k in keep if k in os.environ}
    env.update(TEMP=tmp,TMP=tmp,TMPDIR=tmp,PYTHONDONTWRITEBYTECODE='1',CUDA_VISIBLE_DEVICES='',AVBD_QUALITY_GATE='safe')
    return env

def run_job(command,root,env,timeout,stdout_path,stderr_path):
    job=Job();proc=None;assigned=False
    try:
        with stdout_path.open('wb') as out,stderr_path.open('wb') as err:
            proc=subprocess.Popen(command,cwd=root,env=env,stdout=out,stderr=err,creationflags=0x08000004)
            try:
                job.assign(proc);assigned=True
                ntdll=ctypes.WinDLL('ntdll');ntdll.NtResumeProcess.argtypes=[wintypes.HANDLE];ntdll.NtResumeProcess.restype=ctypes.c_long
                if ntdll.NtResumeProcess(int(proc._handle))!=0:raise OSError('Cannot resume test process')
                try:code=proc.wait(timeout=timeout);timed_out=False
                except subprocess.TimeoutExpired:code=None;timed_out=True
                # Terminate any lingering descendants even after the parent exits.
                clean=job.terminate()
                proc.wait(timeout=10)
                if not clean:return None,'BLOCKED','无法确认测试进程树全部退出'
                if timed_out:return proc.returncode,'FAIL','测试超时；所属进程树已终止并核验'
                return code,None,''
            except Exception:
                if assigned:job.terminate()
                else:proc.kill()
                proc.wait(timeout=10)
                raise
    finally:job.close()

def execute(entry, root, output_dir=None):
    obstacle=policy(entry,root)
    if obstacle:return dict(result='BLOCKED',exitCode=None,reason=obstacle)
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='avbd-quality-json-') as tmp:
        evidence=Path(tmp)/'unittest.json'
        logdir=Path(output_dir) if output_dir else Path(tmp)
        logdir.mkdir(parents=True,exist_ok=True)
        token=hashlib.sha256(entry['id'].encode()).hexdigest()[:16] if entry.get('id') else uuid.uuid4().hex
        out=logdir/(token+'.stdout');err=logdir/(token+'.stderr')
        command=[sys.executable,'-B',str(root/'tools/unittest_adapter.py'),str(below(root,entry['path'])),str(evidence)]
        try:code,state,reason=run_job(command,root,child_environment(tmp),entry.get('timeoutSeconds',30),out,err)
        except (OSError,subprocess.SubprocessError) as error:return dict(result='BLOCKED',exitCode=None,reason=str(error),durationSeconds=round(time.monotonic()-started,3),stdout=str(out),stderr=str(err))
        base=dict(exitCode=code,durationSeconds=round(time.monotonic()-started,3),stdout=str(out),stderr=str(err))
        if state:return dict(result=state,reason=reason,**base)
        detail=json.loads(evidence.read_text('utf-8')) if evidence.exists() else {}
        if detail.get('environmentError'):return dict(result='BLOCKED',reason=detail['environmentError'],details=detail,**base)
        if code:return dict(result='FAIL',reason='测试进程返回非零；详见 stderr/stdout',details=detail,**base)
        if not detail.get('testsRun'):return dict(result='FAIL',reason='执行器未证明实际执行了用例',details=detail,**base)
        if detail.get('skipped'):return dict(result='SKIP',reason='套件包含跳过项，不作为整项通过',details=detail,**base)
        return dict(result='PASS',reason='',details=detail,**base)
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--action',choices=('List','Run'),default='Run')
    parser.add_argument('--category',choices=CATEGORIES,action='append')
    parser.add_argument('--id',action='append');parser.add_argument('--report')
    args=parser.parse_args()
    # Fail before executing tests if the report cannot be created exclusively.
    report=Path(args.report).resolve() if args.report else ROOT/'tools/quality-reports'/('gate-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]+'.json')
    if not report.is_relative_to(ROOT/'tools/quality-reports'):raise ValueError('报告只能写入 tools/quality-reports')
    report.parent.mkdir(parents=True,exist_ok=True)
    catalog=json.loads((ROOT/'tools/quality-tests.json').read_text('utf-8'))
    entries=inventory(ROOT,catalog);ids=set(args.id or [])
    unknown=ids-{e['id'] for e in entries}
    if unknown:raise ValueError('未知测试编号：'+','.join(sorted(unknown)))
    source_version=version(ROOT);rows=[];started=now();selected=0
    with report.open('x',encoding='utf-8') as output:
        for entry in entries:
            chosen=(not ids or entry['id'] in ids) and (not args.category or entry['category'] in args.category)
            if args.action=='Run' and not ids and not args.category:chosen=entry['category'] in SAFE and entry.get('enabled',False)
            row={k:entry.get(k) for k in ('id','name','path','module','category','enabled','effects')}
            row.update(startedAt=None,finishedAt=None,sourceVersion=source_version,sourceHash=digest(below(ROOT,entry['path'])) if below(ROOT,entry['path']).is_file() else None,
                       result='NOT_TESTED',exitCode=None,reason=('未选择执行；'+entry.get('reason','')),externalStateModified='NOT_EXECUTED',isolation=entry.get('isolation','未确认'))
            if chosen:
                selected+=1
                row['reason']=policy(entry,ROOT) or ('仅发现和分类，未执行' if args.action=='List' else '')
                if args.action=='Run':
                    row['startedAt']=now();row.update(execute(entry,ROOT,report.parent/(report.stem+'-output')));row['finishedAt']=now()
                    row['externalStateModified']='NO_BY_REVIEW' if row['result']!='BLOCKED' else 'NOT_EXECUTED'
                row['selected']=True
            else:row['selected']=False
            rows.append(row)
        counts={state:sum(r['result']==state for r in rows) for state in ('PASS','FAIL','SKIP','BLOCKED','NOT_TESTED')}
        unreviewed=[r['path'] for r in rows if r['id'].startswith('UNREVIEWED-')]
        code=0 if args.action=='List' or (selected and not unreviewed and all(r['result']=='PASS' for r in rows if r['selected'])) else 1
        result=dict(schemaVersion=1,action=args.action,startedAt=started,finishedAt=now(),sourceVersion=source_version,
                    unreviewed=unreviewed,catalogHash=digest(ROOT/'tools/quality-tests.json'),selected=selected,summary=counts,exitCode=code,tests=rows)
        json.dump(result,output,ensure_ascii=False,indent=2)
    print(json.dumps(dict(report=str(report),summary=counts,selected=selected,exitCode=code),ensure_ascii=False))
    return code
if __name__=='__main__':
    try:sys.exit(main())
    except Exception as error:print(json.dumps(dict(result='BLOCKED',reason=str(error)),ensure_ascii=False));sys.exit(2)
