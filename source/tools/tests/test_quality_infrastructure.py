"""Infrastructure verification: temporary text/JSON only, no AVBD business tests."""
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import quality_gate as gate
import release_trace as trace

class QualityInfrastructure(unittest.TestCase):
    def test_policy_denies_unsafe_unreviewed_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'case.py';p.write_text('pass',encoding='utf8')
            entry=dict(path='case.py',category='SAFE_UNIT',enabled=True,runner='unittest',effects={k:False for k in gate.EFFECTS},reviewedHashes={'case.py':gate.digest(p)})
            self.assertIsNone(gate.policy(entry,root))
            p.write_text('changed',encoding='utf8');self.assertIn('漂移',gate.policy(entry,root))
            for category in gate.CATEGORIES[2:]:
                entry['category']=category;self.assertIsNotNone(gate.policy(entry,root))
            entry['category']='SAFE_UNIT';entry['effects']['productionServices']=None
            self.assertIsNotNone(gate.policy(entry,root))
            with self.assertRaises(ValueError):gate.below(root,'../escape.py')
    def test_actual_pass_fail_skip_and_nonexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'tools').mkdir()
            shutil.copy(Path(gate.__file__).with_name('unittest_adapter.py'),root/'tools/unittest_adapter.py')
            entry=dict(path='case.py',category='SAFE_UNIT',enabled=True,runner='unittest',effects={k:False for k in gate.EFFECTS})
            for body,expected in [('self.assertTrue(True)','PASS'),('self.fail("expected fixture failure")','FAIL'),('self.skipTest("fixture skip")','SKIP')]:
                p=root/'case.py';p.write_text('import unittest\nclass Fixture(unittest.TestCase):\n def test_case(self): '+body+'\n',encoding='utf8')
                entry['reviewedHashes']={'case.py':gate.digest(p)}
                result=gate.execute(entry,root);self.assertEqual(result['result'],expected,result)
            marker=root/'never-created.txt';p.write_text('raise Exception("must not execute")',encoding='utf8')
            entry.update(category='FORMAL_ENVIRONMENT');self.assertEqual(gate.execute(entry,root)['result'],'BLOCKED');self.assertFalse(marker.exists())
    def test_discovery_is_registration_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'tools/test_unknown.py';p.parent.mkdir();p.write_text('raise Exception("must not run")')
            found=gate.inventory(root,{'tests':[]})
            row=next(x for x in found if x['path']=='tools/test_unknown.py')
            self.assertFalse(row['enabled']);self.assertEqual(row['category'],'DESTRUCTIVE_OR_LEGACY')
    def test_amane_fixture_registration_has_a_matching_owner_pin(self):
        catalog=json.loads((gate.ROOT/'tools/quality-tests.json').read_text(encoding='utf-8'))
        entries={entry['path']:entry for entry in catalog['tests']}
        path='ControlCenter/tests/AmaneRevisionSocketFixture.ps1'
        owner=entries['ControlCenter/tests/test_amane_revision_live.py']
        fixture=entries.get(path)
        self.assertIsNotNone(fixture,'reviewedHashes does not register a discovered file')
        self.assertIs(fixture['enabled'],False)
        self.assertNotIn('runner',fixture)
        self.assertEqual(fixture['fixtureFor'],owner['id'])
        self.assertIs(owner['enabled'],True)
        self.assertEqual(fixture['reviewedHashes'][path],owner['reviewedHashes'][path])
        self.assertEqual(owner['reviewedHashes'][path],gate.digest(gate.ROOT/path))

    def fixture_catalog(self,root):
        tools=root/'tools'
        tests=root/'ControlCenter/tests'
        reports=tools/'quality-reports'
        tests.mkdir(parents=True)
        reports.mkdir(parents=True)
        (root/'ControlCenter/AVBD.ControlCenter.csproj').write_text('<Project><Version>0.0.0</Version></Project>')
        (root/'ControlCenter/GuiSmoke.cs').write_text('// disabled inventory entry')
        shutil.copy(Path(gate.__file__).with_name('unittest_adapter.py'),tools/'unittest_adapter.py')
        owner=tests/'test_owner.py'
        owner.write_text('import unittest\nclass Fixture(unittest.TestCase):\n def test_case(self): self.assertTrue(True)\n')
        fixture=tests/'SocketFixture.ps1'
        fixture.write_text('throw "a helper must never be dispatched as a test"')
        path=fixture.relative_to(root).as_posix()
        owner_path=owner.relative_to(root).as_posix()
        common=dict(module='ControlCenter',category='SAFE_INTEGRATION',effects={k:False for k in gate.EFFECTS})
        entries=[
            dict(common,id='test-owner',name=owner.name,path=owner_path,enabled=True,runner='unittest',
                 reviewedHashes={owner_path:gate.digest(owner),path:gate.digest(fixture)}),
            dict(common,id='socket-fixture',name=fixture.name,path=path,enabled=False,fixtureFor='test-owner',
                 reason='owner-only test helper',reviewedHashes={path:gate.digest(fixture)}),
            dict(id='gui-smoke',name='GuiSmoke.cs',module='ControlCenter',path='ControlCenter/GuiSmoke.cs',
                 category='GUI_INTERACTION',enabled=False,reason='not a safe test'),
        ]
        (tools/'quality-tests.json').write_text(json.dumps({'tests':entries}))
        return fixture

    def run_fixture_gate(self,root,name,*arguments):
        report=root/'tools/quality-reports'/f'{name}.json'
        argv=['quality_gate.py','--report',str(report),*arguments]
        with patch.object(gate,'ROOT',root),patch.object(sys,'argv',argv),redirect_stdout(io.StringIO()):
            status=gate.main()
        result=json.loads(report.read_text(encoding='utf-8'))
        self.assertEqual(result['exitCode'],status)
        return result,{row['id']:row for row in result['tests']}

    def test_registered_fixture_is_counted_in_inventory_and_never_dispatched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            self.fixture_catalog(root)
            with patch.object(gate,'run_job',wraps=gate.run_job) as run:
                report,rows=self.run_fixture_gate(root,'matching-hash')
                self.assertEqual(report['exitCode'],0)
                self.assertEqual(report['unreviewed'],[])
                self.assertEqual(report['selected'],1)
                self.assertEqual(rows['test-owner']['details']['testsRun'],1)
                self.assertEqual(rows['socket-fixture']['result'],'NOT_TESTED')
                self.assertFalse(rows['socket-fixture']['selected'])
                run.assert_called_once()
            with patch.object(gate,'run_job') as run:
                report,rows=self.run_fixture_gate(root,'direct-fixture','--id','socket-fixture')
                self.assertEqual(report['exitCode'],1)
                self.assertEqual(rows['socket-fixture']['result'],'BLOCKED')
                run.assert_not_called()

    def test_fixture_hash_drift_blocks_its_owner_and_fails_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            fixture=self.fixture_catalog(root)
            fixture.write_text('throw "tampered helper"')
            with patch.object(gate,'run_job') as run:
                report,rows=self.run_fixture_gate(root,'drift','--id','test-owner')
            self.assertEqual(report['exitCode'],1)
            self.assertEqual(report['unreviewed'],[])
            self.assertEqual(rows['test-owner']['result'],'BLOCKED')
            self.assertIn(fixture.relative_to(root).as_posix(),rows['test-owner']['reason'])
            run.assert_not_called()

    def test_new_unreviewed_file_fails_gate_even_when_selected_owner_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            self.fixture_catalog(root)
            path='ControlCenter/tests/NewFixture.ps1'
            (root/path).write_text('throw "unreviewed helper"')
            report,rows=self.run_fixture_gate(root,'unreviewed','--id','test-owner')
            self.assertEqual(report['exitCode'],1)
            self.assertEqual(report['unreviewed'],[path])
            self.assertEqual(rows['test-owner']['result'],'PASS')
            unknown=next(row for row in rows.values() if row['path']==path)
            self.assertFalse(unknown['selected'])
            self.assertEqual(unknown['result'],'NOT_TESTED')

    def test_trace_independent_version_and_manifest_checks(self):
        with self.assertRaisesRegex(ValueError,'1.0.16.*1.0.15'):
            trace.check_versions('1.0.16','1.0.15',[dict(name='fixture',version='1.0.16')])
        with self.assertRaises(ValueError):trace.check_versions('1.0.16','1.0.16',[dict(name='fixture',version='1.0.15')])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'file.txt';p.write_text('original')
            actual=trace.files(root)
            (root/'release-manifest.json').write_text(json.dumps({'files':[dict(path='file.txt',sha256=trace.sha(p))]}))
            trace.verify_manifest(root,actual)
            p.write_text('tampered')
            with self.assertRaises(ValueError):trace.verify_manifest(root,trace.files(root))
            with self.assertRaises(ValueError):trace.rollback(None)
    def test_trace_seal_verify_and_source_drift(self):
        # Text-only stand-ins; binary metadata is mocked, never executed or published.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source';release=root/'release';source.mkdir();release.mkdir()
            current=gate.version(gate.ROOT)
            (source/'AVBD.ControlCenter.csproj').write_text('<Project><PropertyGroup><Version>'+current+'</Version></PropertyGroup></Project>')
            (source/'code.cs').write_text('// fixture')
            (release/'runtime').mkdir();(release/'runtime/settings.json').write_text('{}')
            for name in ('AVBD.ControlCenter.exe','AVBD.ControlCenter.dll'):(release/name).write_text('text stand-in')
            manifest={'files':[dict(path=k,sha256=v) for k,v in trace.files(release).items()]}
            (release/'release-manifest.json').write_text(json.dumps(manifest))
            archive=root/'rollback.zip'
            with zipfile.ZipFile(archive,'w') as z:
                for p in release.rglob('*'):
                    if p.is_file():z.write(p,p.relative_to(release).as_posix())
            args=SimpleNamespace(mode='CaptureSource',source_root=str(source),source_record=str(root/'source.json'))
            trace.main(args)
            log=root/'build.log';log.write_text('isolated build evidence fixture')
            args=SimpleNamespace(**{**vars(args),'mode':'SealBuild','release_root':str(release),'receipt':str(root/'receipt.json'),
                'build_log':str(log),'build_exit_code':0,'build_started_at':trace.now(),'build_finished_at':trace.now(),'rollback_package':str(archive)})
            versions=[dict(name=n,version=current,fileVersion=current+'.0') for n in ('AVBD.ControlCenter.exe','AVBD.ControlCenter.dll')]
            with patch.object(trace,'binary_versions',return_value=versions),patch.object(trace.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='fixture-tool',stderr='')):
                self.assertEqual(trace.main(args)['result'],'PASS')
                args.mode='Verify';self.assertEqual(trace.main(args)['result'],'PASS')
                (source/'code.cs').write_text('// changed')
                with self.assertRaisesRegex(ValueError,'实际源码'):trace.main(args)

if __name__=='__main__':unittest.main()
