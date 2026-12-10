"""Actual release Profile with synthetic SQLite/text only; no services or media."""
import hashlib,json,os,shutil,sqlite3,subprocess,sys,tempfile,unittest
from contextlib import closing
from pathlib import Path

W=Path(__file__).resolve().parents[3]
PROFILE=W/'payload-input/runtime'
PIN=Path(__file__).with_name('ProcessingReleaseProfile.json')
SHELL=shutil.which('pwsh') or str(Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe')

class ProcessingReleaseProfile(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(prefix='avbd-p1-');self.addCleanup(self.tmp.cleanup)
  self.box=Path(self.tmp.name);self.rt=self.box/'runtime'
  if PIN.is_file():
   for name,h in json.loads(PIN.read_text(encoding='utf8')).items():
    self.assertEqual(hashlib.sha256((PROFILE/name).read_bytes()).hexdigest(),h,name)
  shutil.copytree(PROFILE,self.rt,ignore=shutil.ignore_patterns('settings.json','__pycache__'))
  self.cfg={k:str(self.box/k) for k in ['state','libraryRoot','completedRoot','thunderRoot','embyData','amaneData','amaneLogs']}
  for p in self.cfg.values():Path(p).mkdir()
  self.cfg['avdbDatabase']=str(self.box/'avdb.sqlite')
  self.write(self.rt/'settings.json',self.cfg)
  self.env={**os.environ,'ProgramFiles(x86)':str(self.box/'no-native-downloader'),'PYTHONDONTWRITEBYTECODE':'1','PYTHONUTF8':'1'}
 def write(self,p,v):p.write_text(json.dumps(v),encoding='utf8')
 def db(self,p,sql):
  p.parent.mkdir(exist_ok=True,parents=True)
  with closing(sqlite3.connect(p)) as db:db.executescript(sql);db.commit()
 def fixture(self):
  state=Path(self.cfg['state']);lib=Path(self.cfg['libraryRoot'])
  h='a'*40;j='b'*40;job='c'*32
  self.db(Path(self.cfg['avdbDatabase']),f"create table download_log(id,resource_key,number,status); insert into download_log values(1,'magnet:{h}','SRC-100','submitted'); insert into download_log values(2,'magnet:{j}','DL-200','submitted');")
  self.db(Path(self.cfg['embyData'])/'data/library.db','create table MediaItems(Id,Path,Type); create table MediaStreams2(ItemId,Language,StreamType);')
  self.db(Path(self.cfg['amaneData'])/'amane.db',"create table media_files(id,path,duration,metadata_id); create table metadata(id,title,poster_urls,thumb_urls); create table tasks(id,type,status,payload,result,error); insert into tasks values(1,'scrape','FAILED','{\"media_file_id\":7,\"number\":\"SRC-100\"}','{}','');")
  bridge=Path(self.cfg['thunderRoot'])/'Data/tasks.sqlite'
  self.db(bridge,'create table jobs(id,infohash,worker_id,folder,state,created,observed,progress,diagnostic); create table resolved(hash,spec);')
  with closing(sqlite3.connect(bridge)) as db:
   db.execute('insert into jobs values(?,?,?,?,?,?,?,?,?)',(job,j,'42',str(self.box/'missing-download'),'COMPLETED',1,2,0,''))
   db.execute('insert into resolved values(?,?)',(j,json.dumps({'name':'DL-200','files':[{'path':'DL-200.mp4','size':100}]})))
   db.commit()
  base=dict(provider='local-file',submittedUtc='2026-12-09T00:00:00Z',selection={'seconds':1})
  rows={h+'-0':dict(base,hash=h,source=str(lib/'SRC-100.txt'),stage='scrape',mediaId=7),
        'd'*40+'-0':dict(base,hash='d'*40,source=str(lib/'extra.txt'),stage='excluded',outcome='fixture excluded'),
        'e'*40+'-0':dict(base,hash='e'*40,source=str(lib/'review.txt'),stage='review',outcome='fixture review'),
        'f'*40+'-0':dict(base,hash='f'*40,source=str(lib/'AVBDQA-100.txt'),stage='error',outcome='fixture test')}
  self.write(state/'download-intake.json',rows)
  self.write(state/'task-history.json',{'archive-1':dict(action='archive',name='archived',task='h1',hash='1'*40,provider='本地文件',at='2026-12-09T00:00:00Z')})
  self.db(state/'local-media.sqlite',"create table imports(path,status,message,updated,digest,stamp); insert into imports values('fixture-import.txt','待处理','fixture import',1,'fixture-digest','');")
  return h,j,job
 def test_existing_scrape_and_memberless_download_all_six_tabs(self):
  h,j,job=self.fixture()
  for flag in ([],['--live-thunder']):
   p=subprocess.run([sys.executable,'-B',str(self.rt/'processing_status.py'),*flag],env=self.env,capture_output=True,text=True,encoding='utf8',timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
   self.assertEqual(p.returncode,0,p.stderr);v=json.loads(p.stdout)
   self.assertEqual(set(v),{'films','filtered','review','tests','history','imports'})
   for name,rows in v.items():
    self.assertIsInstance(rows,list);self.assertTrue(rows,name)
    for row in rows:
     self.assertIsInstance(row,dict);self.assertIn('key',row);self.assertIn('name',row);self.assertIn('stage',row);self.assertIn('time',row);self.assertIn('updated',row)
   film=next(x for x in v['films'] if x['hash']==h)
   self.assertEqual(film['stage'],'刮削中');self.assertEqual(film['meta'],'未记录逐来源结果');self.assertIn('Amane #1',film['detail'])
   download=next(x for x in v['films'] if x['hash']==j)
   self.assertEqual(download['members'][0]['key'],'download-'+job);self.assertEqual(download['integrity'],'未找到主视频文件')
   self.assertEqual(download['taskRoot'],str(self.box/'missing-download'))
   self.assertFalse(any(k.startswith(j+'-') for k in json.loads((Path(self.cfg['state'])/'download-intake.json').read_text())))
   self.assertEqual(v['filtered'][0]['reason'],'fixture excluded');self.assertEqual(v['review'][0]['reason'],'fixture review')
   self.assertIn('AVBDQA',v['tests'][0]['name']);self.assertEqual(v['history'][0]['name'],'archived');self.assertEqual(v['imports'][0]['reason'],'fixture import')
 def diagnostic(self,processing,code):
  # Load only the real function ASTs. Never execute Control.ps1 entry point.
  helper=self.box/'diagnostic.ps1'
  helper.write_text('''param($Runtime,$State,$Python,$Code,[switch]$Processing)
$ErrorActionPreference='Stop';$stateLog=$State;[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
function Fail([string]$Message){throw [InvalidOperationException]::new($Message)}
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $Runtime 'Control.ps1'),[ref]$null,[ref]$null)
foreach($name in 'Write-ProcessingDiagnostic','Invoke-Native'){
 $node=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true)
 if($node){. ([scriptblock]::Create($node.Extent.Text))}
}
try{$value=Invoke-Native $Python @('-c',$Code) 10 -ProcessingTasks:$Processing;@{success=$true;message=$value}|ConvertTo-Json -Compress}
catch{@{success=$false;message=$_.Exception.Message}|ConvertTo-Json -Compress}
''',encoding='utf8')
  cmd=[SHELL,'-NoProfile','-NonInteractive','-File',str(helper),'-Runtime',str(self.rt),'-State',self.cfg['state'],'-Python',sys.executable,'-Code',code]
  if processing:cmd+=['-Processing']
  p=subprocess.run(cmd,capture_output=True,text=True,encoding='utf8',timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
  self.assertEqual(p.returncode,0,p.stderr);return json.loads(p.stdout)
 def test_processing_failure_retains_full_evidence_but_redacts_ui(self):
  code="import sys;print('fixture stdout');print('fixture-secret-token=private-test-value',file=sys.stderr);sys.exit(7)"
  r=self.diagnostic(True,code);self.assertFalse(r['success']);self.assertIn('[PROCESSING]',r['message']);self.assertIn('7',r['message']);self.assertNotIn('private-test-value',r['message'])
  logs=list(Path(self.cfg['state']).glob('processing-tasks-*.json'));self.assertEqual(len(logs),1)
  v=json.loads(logs[0].read_text(encoding='utf-8-sig'));self.assertEqual(v['exitCode'],7);self.assertIn('fixture stdout',v['stdout']);self.assertIn('private-test-value',v['stderr']);self.assertEqual(v['arguments'],['-c',code]);self.assertEqual(v['executable'],sys.executable)
 def test_processing_success_writes_no_diagnostic(self):
  r=self.diagnostic(True,"print('okay')");self.assertTrue(r['success']);self.assertEqual(r['message'],'okay');self.assertFalse(list(Path(self.cfg['state']).glob('processing-tasks-*.json')))
 def test_other_native_calls_keep_existing_failure_feedback(self):
  r=self.diagnostic(False,"import sys;sys.exit(7)");self.assertFalse(r['success']);self.assertIn('[CLI]',r['message']);self.assertFalse(list(Path(self.cfg['state']).glob('processing-tasks-*.json')))

if __name__=='__main__':unittest.main(verbosity=2)
