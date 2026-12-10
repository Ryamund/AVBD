"""Isolated NTFS and SQLite acceptance tests. Never load production settings."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'runtime'))
from film_deletion import Manager,Services,progress,store,read
from urllib.error import URLError
from deletion_ntfs import inspect

class Host:
    def __init__(self,case):self.case=case;self.ids={'100','101'};self.calls=0;self.live=True;self.playing=False
    def idle(self,p):
        if self.playing:raise ValueError("播放中")
    def remove_host(self,h):
        if not self.live or (h['shared'] and not h.get('preserveOtherFiles') and h['id'] in self.ids):raise ValueError("任务待确认")
        self.ids.discard(h['id']);self.calls+=1
    def verify_absent(self,h):
        if not self.live or h["id"] in self.ids:raise ValueError("等待迅雷确认")
    def index_absent(self,p):return True
    def forget_item(self,p):
        with closing(sqlite3.connect(self.case.emby)) as d,d:d.execute('delete from MediaItems where Id=? and Path=?',(p['item'],p['target']))

class Deletion(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix='avbd-film-removal-');self.addCleanup(tmp.cleanup);self.root=Path(tmp.name).resolve()
        def folder(n):
            f=self.root/n;f.mkdir(parents=True);return f
        self.s=folder('state');self.am=folder('amane');self.em=folder('emby/data');self.xl=folder('thunder/Data')
        self.down=folder('completed');self.lib=folder('library');self.stage=folder('stage')
        self.cfg=dict(state=str(self.s),amaneData=str(self.am),embyData=str(self.em.parent),thunderRoot=str(self.xl.parent),completedRoot=str(self.down),avdbDatabase=str(self.root/'avdb.sqlite'),nativeDatabase=str(self.root/'native.sqlite'))
        self.emby=self.em/'library.db'
        def schema(path,sql):
            with closing(sqlite3.connect(path)) as d,d:d.executescript(sql)
        schema(self.am/'amane.db',"""create table media_files(id integer primary key,path text,duration real,metadata_id integer);
            create table metadata(id integer primary key,number text,title text,poster_urls text);
            create table resources(url text,file_path text);create table tasks(id integer primary key,type text,status text,payload text,result text,root_task_id integer);
            create table task_links(parent_task_id integer,child_task_id integer);""")
        schema(self.emby,'create table MediaItems(Id integer primary key,Type integer,Path text);')
        schema(self.xl/'tasks.sqlite','create table jobs(id text,infohash text,folder text,worker_id text,verified text);')
        schema(self.cfg['avdbDatabase'],'create table download_log(id integer primary key,resource_key text,downloader text);')
        schema(self.cfg['nativeDatabase'],'create table TaskBase(TaskId integer,SavePath text);create table BtTask(TaskId integer,InfoId blob);create table BtFile(BtTaskId integer,FileName text,Download integer default 1);')
        store(self.s/'download-intake-config.json',dict(stageRoot=str(self.stage),publishRoot=str(self.lib)))
        self.host=Host(self);self.j={}
    def add(self,name,idx,provider='local-file',duplicate=False,digest=None):
        raw=self.down/'nested'/'shared'/name;raw.parent.mkdir(parents=True,exist_ok=True)
        raw.write_bytes(bytes([idx])*65536);h=digest or hashlib.sha256(raw.read_bytes()).hexdigest();k=h+'-'+str(idx)
        source=raw
        if provider=='local-file':
            source=self.down/'Manual'/'Local'/h/name;source.parent.mkdir(parents=True);os.link(raw,source)
        target=self.lib/k/name;staged=self.stage/k/name
        for p in (target,staged):
            p.parent.mkdir()
            if p==target and duplicate:shutil.copyfile(source,p)
            else:os.link(source,p)
        row=dict(key=k,hash=h,source=str(source),target=str(target),folder=str(staged.parent),stage='done',size=source.stat().st_size,
                 selection=dict(decision='main',seconds=3600),mediaId=idx,provider=provider,hostJob='100',fileId=str(source.stat().st_ino))
        if provider=='local-file':
            row.update(originalSource=str(raw));store(self.s/'local-imports'/(h+'.json'),row)
        self.j[k]=row;store(self.s/'download-intake.json',self.j)
        with closing(sqlite3.connect(self.am/'amane.db')) as d,d:
            d.execute('insert into media_files values(?,?,?,?)',(idx,str(staged),3600,idx))
            d.execute('insert into metadata values(?,?,?,?)',(idx,str(idx),name,'[]'))
            d.execute("insert into tasks values(?,'SCRAPE','DONE',?,'{}',null)",(idx,json.dumps(dict(media_file_id=idx))))
        with closing(sqlite3.connect(self.emby)) as d,d:d.execute('insert into MediaItems values(?,5,?)',(idx,str(target)))
        return k,raw,target
    def manager(self):return Manager(self.cfg,self.host)
    def test_local_copies_sidecars_and_retained_links(self):
        k,src,t=self.add('film.mp4',1,duplicate=True);_,other,_=self.add('another.mp4',2)
        protected=self.root/'kept.mp4';os.link(src,protected)
        sub=src.with_suffix('.en.srt');sub.write_text('cue');nfo=t.with_suffix('.nfo');nfo.write_text('movie')
        m=self.manager();tx=m.preview(k,'delete');p=tx['plan']
        self.assertIn(str(protected),p['retained']);estimate=p['bytes']
        self.assertEqual(m.run(tx['id'],True)['released'],estimate)
        self.assertTrue(protected.is_file() and other.is_file())
        self.assertFalse(any(p.exists() for p in (src,t,sub,nfo)))
        self.assertEqual(m.run(tx['id'])['phase'],'COMPLETED')
        with closing(sqlite3.connect(self.emby)) as d,d:self.assertEqual(d.execute('select Id from MediaItems').fetchall(),[(2,)])
        with closing(sqlite3.connect(self.am/'amane.db')) as d,d:self.assertEqual(d.execute('select id from metadata').fetchall(),[(2,)])
    def test_offline_playing_retry_replacement(self):
        k,src,t=self.add('movie.mp4',1,'native-thunder');m=self.manager();uid=m.preview(k,'delete')['id']
        self.host.playing=True
        self.assertEqual(m.run(uid,True)['phase'],'PARTIAL_FAILURE')
        self.host.playing=False;self.host.live=False
        self.assertEqual(m.run(uid)['phase'],'PARTIAL_FAILURE');self.assertTrue(src.is_file())
        self.host.live=True
        with patch('film_deletion.unlink',side_effect=PermissionError("occupied")):
            self.assertEqual(m.run(uid)['phase'],'PARTIAL_FAILURE')
        old=t.with_name('old-copy');t.rename(old);t.write_bytes(b'new')
        self.assertEqual(m.run(uid)['phase'],'PARTIAL_FAILURE');self.assertEqual(t.read_bytes(),b'new')
        t.unlink();old.rename(t)
        self.assertEqual(m.run(uid)['phase'],'COMPLETED')
        self.assertEqual(self.host.ids,{'101'});self.assertEqual(self.host.calls,1)
    def test_shared_task_and_record_only(self):
        h='a'*40;k,src,t=self.add('filmA.mp4',1,'native-thunder',digest=h)
        k2,other,t2=self.add('filmB.mp4',2,'native-thunder',digest=h)
        m=self.manager();self.assertEqual(len(m.listing()['films']),2)
        uid=m.preview(k,'delete')['id']
        with patch('deletion_batch.preserved_host',side_effect=lambda c,h:{**h,'preserveOtherFiles':True}):
            self.assertEqual(m.run(uid,True)['phase'],'COMPLETED')
        self.assertTrue(other.exists() and t2.exists())
        m=self.manager();uid=m.preview(k2,'records')['id'];self.assertEqual(m.run(uid,True)['phase'],'COMPLETED')
        self.assertTrue(other.exists() and t2.exists());self.assertEqual(self.manager().listing()['films'],[])

    def test_batch_shared_partial_failure_and_resume(self):
        from deletion_batch import batch_preview,batch_run
        h='a'*40
        k,src,t=self.add('filmA.mp4',1,'native-thunder',digest=h)
        k2,other,t2=self.add('filmB.mp4',2,'native-thunder',digest=h)
        k3,local,t3=self.add('filmC.mp4',3)
        manager=self.manager()
        batch=batch_preview(manager,[k,k2,k3],'delete')
        def member(c,h):return {**h,'preserveOtherFiles':True} if h['id'] in self.host.ids else None
        with patch('deletion_batch.preserved_host',side_effect=member):
            real=__import__('film_deletion').unlink
            def fail(asset):
                if asset['path']==str(src):raise PermissionError('isolated lock')
                return real(asset)
            with patch('film_deletion.unlink',side_effect=fail):
                result=batch_run(manager,batch['id'],True)
            self.assertEqual(result['phase'],'PARTIAL_FAILURE')
            self.assertTrue(src.exists());self.assertFalse(other.exists() or local.exists())
            result=batch_run(manager,batch['id'])
            self.assertEqual(result['phase'],'COMPLETED')
            self.assertEqual(self.host.calls,1)
            before=(manager.tx/('batch-'+batch['id']+'.json')).read_bytes()
            self.assertEqual(batch_run(manager,batch['id'])['phase'],'COMPLETED')
            self.assertEqual(before,(manager.tx/('batch-'+batch['id']+'.json')).read_bytes())

    def test_independent_downloader_batch(self):
        from deletion_batch import batch_preview,batch_run
        k,src,t=self.add('filmA.mp4',1,'native-thunder')
        k2,other,t2=self.add('filmB.mp4',2,'native-thunder')
        self.j[k2]['hostJob']='101';store(self.s/'download-intake.json',self.j)
        manager=self.manager();batch=batch_preview(manager,[k,k2],'delete')
        self.assertEqual(batch_run(manager,batch['id'],True)['phase'],'COMPLETED')
        self.assertEqual(self.host.calls,2)
        self.assertFalse(src.exists() or other.exists())

    def test_batch_pause(self):
        from deletion_batch import batch_preview,batch_run
        k,src,t=self.add('film.mp4',1)
        manager=self.manager();batch=batch_preview(manager,[k],'delete')
        (manager.tx/('pause-'+batch['id'])).touch()
        self.assertEqual(batch_run(manager,batch['id'],True)['phase'],'PAUSED')
        self.assertTrue(src.exists())
        (manager.tx/('pause-'+batch['id'])).unlink()
        self.assertEqual(batch_run(manager,batch['id'])['phase'],'COMPLETED')

    def test_connection_refusal_preserves_stage_and_endpoint(self):
        k,src,target=self.add('film.mp4',1)
        manager=self.manager()
        transaction=manager.preview(k,'delete')
        manager.s=Services({'embyUrl':'http://127.0.0.1:8096','embyServerId':'fixture'})
        with patch('film_deletion.build_opener') as opener:
            opener.return_value.open.side_effect=URLError(ConnectionRefusedError(10061,'connection refused'))
            result=manager.run(transaction['id'],True)
        self.assertEqual(result['current'],'Emby 播放会话')
        self.assertIn('Windows → Emby GET http://127.0.0.1:8096/emby/System/Info/Public',result['error'])
        self.assertEqual(result['done'],[])
        self.assertTrue(src.exists() and target.exists())
        self.assertTrue(all(row.startswith('待执行') for row in progress(result)))
        manager.s=self.host
        result=manager.run(transaction['id'])
        self.assertTrue(all(row.startswith('已完成') for row in progress(result)))

    def test_single_confirmation_wiring(self):
        source=(Path(__file__).resolve().parents[1]/'FilmDeletionWindow.cs').read_text(encoding='utf-8')
        preview=source.split('private async Task Preview(string mode)',1)[1].split('private async Task Execute',1)[0]
        self.assertEqual(preview.count('form.ShowDialog(this)'),1)
        self.assertEqual(preview.count('await Execute("batch-confirm",'),1)
        self.assertNotIn('MessageBox.Show',source)
        source=(Path(__file__).resolve().parents[1]/'FilmConfirmation.cs').read_text(encoding='utf-8')
        self.assertIn('AcceptButton=cancel',source)
        self.assertIn('p.GetProperty("issues").GetArrayLength()==0',source)

    def test_filters_and_unknown(self):
        self.add('movie-trailer.mp4',1);k,_,t=self.add('movie.mp4',2)
        (t.parent/'unattributed.bin').write_bytes(b'?')
        m=self.manager();self.assertEqual(len(m.listing()['films']),1)
        tx=m.preview(k,'delete');self.assertEqual(tx['plan']['poster'],'')
        with self.assertRaises(ValueError):m.run(tx['id'],True)
        self.assertTrue(t.exists())

if __name__=='__main__':unittest.main()
