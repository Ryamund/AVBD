"""Origin-checked Python unittest runner for a disposable formal Runtime copy."""
import importlib.machinery
import json
import os
from pathlib import Path, PurePosixPath
import sys
import sysconfig
import unittest
from urllib.parse import urlsplit
from urllib.request import url2pathname

def main():
    config_path, result_path=map(Path,sys.argv[1:])
    cfg=json.loads(config_path.read_text(encoding='utf-8'))
    runtime=Path(cfg['runtimeRoot']).resolve()
    stage=runtime.parent
    tests=stage/'tests'
    require_scratch=(runtime.name=='runtime' and config_path.resolve().parent==stage
                     and stage.name.startswith('avbd-release-test-') and tests.is_dir())
    if not require_scratch:
        raise ValueError('runner requires an explicit disposable Runtime root')
    files={runtime/name.removeprefix('runtime/'):name for name in cfg['files'] if name.endswith('.py')}
    module_names={path.stem:path for path in files if path.parent==runtime}
    trusted=[Path(sysconfig.get_path('stdlib')).resolve()]
    trusted.extend(Path(p).resolve() for p in sys.path if p)
    sys.path[:]=[str(runtime),str(tests),*(str(p) for p in dict.fromkeys(trusted))]
    executing=None
    seen={}
    test_rows=[]
    origins={}
    names_by_filename={str(p):p for p in files}
    blocked={}
    capability={'tested':False}

    class RuntimeImports:
        def find_spec(self,fullname,path=None,target=None):
            if fullname not in module_names:
                return None
            expected=module_names[fullname]
            spec=importlib.machinery.PathFinder.find_spec(fullname,path,target)
            if spec is None or not spec.origin or Path(spec.origin).resolve()!=expected:
                raise ImportError('Runtime origin rejected before import: '+fullname)
            origins[expected]=fullname
            return spec

    class Recorder(unittest.TextTestResult):
        def startTest(self,test):
            nonlocal executing
            super().startTest(test)
            executing=test.id()
        def addSuccess(self,test):
            super().addSuccess(test)
            test_rows.append({'id':test.id(),'passed':True})
        def addError(self,test,err):
            typename,value,_=err
            if (capability.get('winerror')==5 and test.id() in cfg.get('windowsHardlinkCases',[]) and
                issubclass(typename,PermissionError) and getattr(value,'winerror',None)==5
                and value.filename and value.filename2 and
                all(Path(n).resolve().is_relative_to(stage) for n in (value.filename,value.filename2))):
                self.addSkip(test,'BLOCKED: owned scratch NTFS hardlink creation denied (WinError 5)')
                blocked[test.id()]={'winerror':5,'reason':'Native os.link denied in isolated test directory'}
                test_rows.append({'id':test.id(),'passed':False,'result':'BLOCKED'})
            else:
                super().addError(test,err)
        def stopTest(self,test):
            nonlocal executing
            if not test_rows or test_rows[-1]['id']!=test.id():
                test_rows.append({'id':test.id(),'passed':False,'result':'FAIL'})
            executing=None
            super().stopTest(test)

    def guard_path(value, for_write=False):
        if isinstance(value,int) or value is None:
            return
        path=Path(os.fsdecode(value)).resolve()
        if not path.is_relative_to(stage):
            if for_write or not any(path.is_relative_to(root) for root in trusted):
                raise PermissionError('outside isolated test tree: '+str(path))
        if for_write and path.is_relative_to(runtime):
            raise PermissionError('Runtime profile copy is read-only to the Python tests')

    def audit(event,args):
        if event.startswith('socket.') or event in ('subprocess.Popen','os.system','os.startfile','os.kill'):
            raise PermissionError('external services or processes forbidden in Python Runtime tests: '+event)
        if event=='exec':
            filename=args[0].co_filename
            if not filename.startswith('<'):
                guard_path(filename)
                named=Path(filename)
                if named.stem in module_names and named.resolve()!=module_names[named.stem]:
                    raise ImportError('Runtime origin rejected before explicit load: '+str(named))
        if event=='open':
            filename,mode,flags=args
            writing=(flags or 0)&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)
            guard_path(filename,bool(writing))
        if event=='sqlite3.connect':
            name=os.fsdecode(args[0])
            if name!=':memory:':
                path=url2pathname(urlsplit(name).path) if name.startswith('file:') else name
                guard_path(path,True)
        if event in ('os.remove','os.rmdir','os.mkdir','os.utime','os.chmod'):
            guard_path(args[0],True)
        if event in ('os.rename','os.link'):
            guard_path(args[0],True)
            guard_path(args[1],True)

    def track(frame,event,_arg):
        if event!='call' or executing is None or frame.f_code.co_name.startswith('<'):
            return
        candidate=names_by_filename.get(frame.f_code.co_filename)
        if candidate is not None:
            seen.setdefault(candidate,set()).add(executing)

    # Two separate mechanisms. Finder checks the requested module before it executes.
    # The audit hook rejects explicit foreign loads, DB paths, subprocesses and networking.
    sys.meta_path.insert(0,RuntimeImports())
    sys.addaudithook(audit)
    if cfg.get('windowsHardlinkCases'):
        import tempfile
        with tempfile.TemporaryDirectory(dir=stage) as folder:
            source=Path(folder)/'capability.asset'
            source.write_bytes(b'isolated link probe')
            capability['tested']=True
            try:
                os.link(source,Path(folder)/'linked.asset')
                capability['available']=True
            except PermissionError as exc:
                capability.update(available=False,winerror=getattr(exc,'winerror',None))
    suites=unittest.defaultTestLoader.loadTestsFromNames(cfg['tests'])
    planned=suites.countTestCases()
    sys.setprofile(track)
    try:
        outcome=unittest.TextTestRunner(verbosity=2,resultclass=Recorder).run(suites)
    finally:
        sys.setprofile(None)
    targets=[]
    for path,cases in sorted(seen.items()):
        module=origins.get(path)
        if not module or Path(sys.modules[module].__file__).resolve()!=path:
            raise ValueError('uncertain actual __file__ of Runtime code: '+str(path))
        profile=files[path]
        from hashlib import sha256
        observed=sha256(path.read_bytes()).hexdigest()
        if observed!=cfg['files'][profile]:
            raise ValueError('actual Runtime module digest differs: '+profile)
        targets.append({'path':str(path),'profilePath':profile,'sha256':observed,
                        'mode':'DIRECT','module':module,'cases':sorted(cases)})
    details={'caseCount':outcome.testsRun,'plannedCount':planned,'cases':test_rows,'targets':targets,
             'testedModules':{n:str(Path(sys.modules[n].__file__)) for n in cfg['tests'] if n in sys.modules},
             'loadedRuntimeModules':{name:str(sys.modules[name].__file__) for name in origins.values()
                                     if name in sys.modules},
             'errors':len(outcome.errors),'failures':len(outcome.failures),'skipped':len(outcome.skipped),
             'hardlinkCapability':capability,'allowedEnvironmentBlockers':blocked}
    # An explicit allowlist keeps handing evidence to the parent outside the scratch tree.
    if result_path.resolve().parent!=stage.parent or result_path.name!='python-identity.json':
        raise ValueError('invalid evidence destination')
    # Existing descriptor avoids relaxing the protected Runtime or fixture paths.
    evidence_fd=report_descriptor
    with os.fdopen(evidence_fd,'w',encoding='utf-8') as dst:
        json.dump(details,dst,ensure_ascii=False,indent=2)
    if not outcome.wasSuccessful() or planned!=outcome.testsRun or len(outcome.skipped)!=len(blocked):
        return 1
    return 2 if blocked else 0

if __name__=='__main__':
    _config,_out=map(Path,sys.argv[1:])
    if _out.resolve().parent!=_config.resolve().parent.parent or _out.name!='python-identity.json':
        raise SystemExit('invalid evidence destination')
    report_descriptor=os.open(_out,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    sys.exit(main())
