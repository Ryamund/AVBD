"""Verify an approved AVBD release profile and run only registered isolated tests."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import uuid

import runtime_evidence as evidence
from runtime_evidence import check_archived

HERE=Path(__file__).resolve().parent
WORKSPACE=HERE.parent
DELIVERIES=WORKSPACE.parents[1]/'deliveries'
RUNTIME=WORKSPACE/'payload-input/runtime'

def require(ok, why):
    if not ok:
        raise ValueError(why)

def now():
    return datetime.now(timezone.utc).isoformat()

def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def save(path,value):
    evidence.save(path,value)

def file_sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()

def map_digest(files):
    data=json.dumps(files,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(data).hexdigest()

def resolve_file(root,name):
    relative=PurePosixPath(name)
    require(relative.parts and relative.as_posix()==name and not relative.is_absolute()
            and not {'..','.'}.intersection(relative.parts) and ':' not in name and '\\' not in name,
            'invalid registered path: '+name)
    path=root
    for part in relative.parts:
        path/=part
        is_link=path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400
        require(not is_link,'reparse point: '+str(path))
    return path

def scan_runtime(runtime):
    require(runtime.is_dir() and runtime.resolve()==runtime and
            not getattr(runtime.lstat(),'st_file_attributes',0)&0x400,'invalid copied Runtime root')
    actual={}
    for path in runtime.rglob('*'):
        relative='runtime/'+path.relative_to(runtime).as_posix()
        require(not path.is_symlink() and not getattr(path.lstat(),'st_file_attributes',0)&0x400,
                'reparse point: '+relative)
        if path.is_file():
            actual[relative]=file_sha(path)
    return actual


def verify_copy(runtime,files):
    actual=scan_runtime(runtime)
    changes=sorted(n for n in files.keys()|actual.keys() if actual.get(n)!=files.get(n))
    require(not changes,'Runtime Profile hash, added or missing file: '+', '.join(changes))

def verify_target(runtime,files,target,read_bytes=True):
    name=target.get('profilePath')
    require(name in files,'unregistered observed Runtime target: '+str(name))
    path=target.get('path')
    expected=runtime/PurePosixPath(name.removeprefix('runtime/'))
    require(path and Path(path).is_absolute() and Path(path)==expected and
            (not read_bytes or Path(path).resolve()==expected),'unknown or wrong Runtime origin for '+name)
    received=target.get('sha256')
    require(isinstance(received,str) and received.lower()==files[name] and
            (not read_bytes or file_sha(expected)==files[name]),
            'observed Runtime hash differs for '+name)

def verify_registration(root,registered,observed):
    require(set(registered)==set(observed),'unregistered or missing test entry')
    for name,h in registered.items():
        require(file_sha(resolve_file(root,name))==h,'registered test hash differs: '+name)

def verify_mapping(rows,files):
    declared={r['ReleasePath']:r['ReleaseSHA256'] for r in rows}
    require(len(declared)==len(rows) and declared==files,'Runtime testing matrix paths or hashes differ')
    active={'DIRECT_RELEASE_TESTED','INDIRECT_TESTED'}
    statuses=active|{'STATIC_CHECK_ONLY','NOT_TESTED','NOT_APPLICABLE'}
    for row in rows:
        name=row['ReleasePath']
        kind=row.get('EvidenceType')
        require(kind in statuses,'unrecognized evidence class for '+name)
        targets=[Path(p) for p in row.get('ActualTestTarget','').split(';') if p]
        if kind in active:
            require(row.get('TestResult')=='PASS' and targets,'missing test evidence for '+name)
            tail=PurePosixPath(name).parts
            for path in targets:
                require(path.is_absolute() and tuple(path.parts[-len(tail):])==tail and
                        len(path.parts)>len(tail) and path.parts[-len(tail)-1].startswith('avbd-release-test-') and
                        path.is_relative_to(DELIVERIES),'mapping does not identify a Profile copy for '+name)
        else:
            require(row.get('TestResult')=='NOT_TESTED','static or absent evidence cannot pass a Runtime behavior')

def verify_report_identity(expected,observed):
    for name,value in expected.items():
        require(observed.get(name)==value,'report identity differs at '+name)

def inspect_release(manifest_path,registry):
    manifest=load(manifest_path)
    manifest_sha=file_sha(manifest_path)
    scope_path=WORKSPACE/'D1-Release-Scope.json'
    scope_sha=file_sha(scope_path)
    verify_report_identity(registry['pinnedInputs'],{'manifestSha256':manifest_sha,'scopeSha256':scope_sha})
    rows=manifest['files']
    release={r['path']:r['sha256'] for r in rows}
    require(len(release)==len(rows)==53 and map_digest(release)==manifest['payloadDigest'],
            'official Manifest payload digest differs')
    scoped=[r for r in load(scope_path) if r['inRelease'] and r['module']=='Runtime']
    profile={r['path']:r['sha256'] for r in scoped}
    require(len(profile)==len(scoped)==48 and profile=={n:h for n,h in release.items() if n.startswith('runtime/')},
            'formal manifest and Runtime Profile differ')
    identity={name:manifest[name] for name in ('version','buildId','sourceDigest','payloadDigest')}
    identity.update(manifestSha256=manifest_sha,scopeSha256=scope_sha,profileDigest=map_digest(profile))
    return identity,profile

def check_catalog(registry):
    paths={p.relative_to(HERE).as_posix() for p in HERE.rglob('*')
           if p.is_file() and p.suffix.lower() in ('.py','.ps1')}
    verify_registration(HERE,registry['harnessFiles'],paths)
    legacy=registry['legacyFiles']
    engineering=WORKSPACE/'source'
    catalog=load(engineering/'tools/quality-tests.json')
    require(file_sha(engineering/'tools/quality-tests.json')==registry['historicalRegistrySha256'],
            'historical QualityGate registry drift')
    by_path={r['path']:r for r in catalog['tests']}
    for name,h in legacy.items():
        row=by_path.get(name)
        require(row and row['enabled'] and row['category'] in ('SAFE_UNIT','SAFE_INTEGRATION') and
                row.get('runner')=='unittest' and row['reviewedHashes'][name]==h,
                'legacy test was not approved: '+name)
        for dep,pin in row['reviewedHashes'].items():
            require(file_sha(resolve_file(engineering,dep))==pin,'historical reviewed dependency hash differs: '+dep)
    suite_sources=set(registry['pythonSuites'])
    require(suite_sources<=legacy.keys(),'unregistered Python suite')
    require({registry[name] for name in ('pythonProbe', 'pythonRunner', 'powershellDriver')} <= registry['harnessFiles'].keys(),
            'unregistered test driver')

def env_for(root,executables):
    keep=('SystemRoot','WINDIR','SystemDrive','ComSpec','PATHEXT','OS','PROCESSOR_ARCHITECTURE',
          'ProgramFiles','ProgramFiles(x86)','ProgramW6432','NUMBER_OF_PROCESSORS')
    env={k:os.environ[k] for k in keep if k in os.environ}
    env['PATH']=os.pathsep.join(str(p) for p in [Path(env['SystemRoot'])/'System32',*(x.parent for x in executables)])
    for key in ('TEMP','TMP','TMPDIR','USERPROFILE','APPDATA','LOCALAPPDATA'):
        env[key]=str(root)
    env['PYTHONUTF8']='1'
    return env

def run_child(output,label,argv,cwd,env,timeout):
    started=now()
    try:
        result=subprocess.run(argv,cwd=cwd,env=env,capture_output=True,timeout=timeout,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        code,stdout,stderr=result.returncode,result.stdout,result.stderr
    except subprocess.TimeoutExpired as exc:
        code,stdout,stderr=124,exc.stdout or b'',exc.stderr or b''
    (output/(label+'.stdout')).write_bytes(stdout)
    (output/(label+'.stderr')).write_bytes(stderr)
    row={'name':label,'argv':argv,'cwd':str(cwd),'started':started,'finished':now(),
         'timeoutSeconds':timeout,'exitCode':code,'stdout':label+'.stdout','stderr':label+'.stderr'}
    save(output/(label+'-invocation.json'),row)
    return row

def write_null_runner(output, label):
    for suffix in evidence.RAW_SUFFIXES:
        path = output / (label + suffix)
        if not path.exists():
            path.write_bytes(b'null\n' if suffix.endswith('.json') else b'')


def scan_for_run(path, checks, label):
    try:
        checks[label] = scan_runtime(path)
    except (OSError, ValueError) as exc:
        checks[label] = None
        checks['infrastructure'].append({'status': 'FAIL', 'reason': f'{label}: {exc}'})


def stage_tests(stage, registry, files):
    runtime = stage / 'runtime'
    tests = stage / 'tests'
    tests.mkdir()
    for name in sorted(files):
        rel = name.removeprefix('runtime/')
        dest = runtime / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(resolve_file(RUNTIME, rel), dest)
    for path, digest in registry['legacyFiles'].items():
        dest = tests / PurePosixPath(path).name
        shutil.copyfile(resolve_file(WORKSPACE / 'source', path), dest)
        require(file_sha(dest) == digest, 'legacy test scratch copy drift')
    probe = registry['pythonProbe']
    shutil.copyfile(resolve_file(HERE, probe), tests / probe)
    require(file_sha(tests / probe) == registry['harnessFiles'][probe], 'new test scratch copy drift')
    return [PurePosixPath(name).stem for name in registry['pythonSuites']] + [Path(probe).stem]


def execute(output, run_id, registry, files):
    python = Path(sys.executable).resolve()
    shell = shutil.which('pwsh')
    stage = output / evidence.stage_name(run_id)
    runtime = stage / 'runtime'
    checks = {'runId': run_id, 'stagePath': str(stage), 'infrastructure': []}
    owned = False
    scan_for_run(RUNTIME, checks, 'formalBefore')
    try:
        require(checks['formalBefore'] == files, 'formal Runtime differs before testing')
        if not shell:
            checks['infrastructure'].append({'status': 'BLOCKED', 'reason': 'PowerShell 7 missing'})
            return
        pwsh = Path(shell).resolve()
        stage.mkdir()
        owned = True
        names = stage_tests(stage, registry, files)
        scan_for_run(runtime, checks, 'copyBefore')
        require(checks['copyBefore'] == files, 'scratch Runtime differs before testing')
        env = env_for(stage, [python, pwsh])
        verification = stage / 'targets.json'
        save(verification, {'runtimeRoot': str(runtime), 'files': files, 'tests': names,
                            'windowsHardlinkCases': registry['windowsHardlinkCases']})
        commands = {
            'python': [str(python), '-I', '-S', '-B', '-X', 'utf8', str(HERE / registry['pythonRunner']),
                       str(verification), str(output / 'python-identity.json')],
            'powershell': [str(pwsh), '-NoLogo', '-NoProfile', '-NonInteractive', '-File',
                           str(HERE / registry['powershellDriver']), '-RuntimeRoot', str(runtime),
                           '-IdentityLog', str(output / 'powershell-identity.json')],
        }
        for label, argv in commands.items():
            try:
                run_child(output, label, argv, stage, env, 90)
                raw = output / (label + '-identity.json')
                if raw.exists():
                    for target in load(raw)['targets']:
                        verify_target(runtime, files, target)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                checks['infrastructure'].append({'status': 'FAIL', 'reason': f'{label}: {exc}'})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        checks['infrastructure'].append({'status': 'FAIL', 'reason': str(exc)})
    finally:
        if owned:
            scan_for_run(runtime, checks, 'copyAfter')
            checks['scratchPresentBeforeCleanup'] = stage.exists()
            try:
                require(evidence.no_reparse(stage), 'owned scratch replaced by a reparse point')
                shutil.rmtree(stage)
            except (OSError, ValueError) as exc:
                checks['infrastructure'].append({'status': 'FAIL', 'reason': f'scratch cleanup: {exc}'})
            checks['scratchPresentAfterCleanup'] = os.path.lexists(stage)
        scan_for_run(RUNTIME, checks, 'formalAfter')
        for label in evidence.RUNNERS:
            write_null_runner(output, label)
        save(output / evidence.CHECKS, checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release-manifest', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--report-dir', type=Path, help='new run evidence directory inside deliveries')
    mode.add_argument('--check-report', type=Path, help='archived evidence directory')
    parser.add_argument('--evidence-sha256', help='independently retained manifest SHA-256 for archive verification')
    args = parser.parse_args()
    if bool(args.check_report) != bool(args.evidence_sha256):
        parser.error('--check-report and --evidence-sha256 must be supplied together')

    output = None
    started = now()
    run_id = uuid.uuid4().hex if args.report_dir else None
    try:
        if args.report_dir:
            candidate = args.report_dir.resolve()
            require(candidate.is_relative_to(DELIVERIES) and candidate != DELIVERIES and candidate.parent.is_dir(),
                    'choose a new report directory inside the AVBD deliveries tree')
            candidate.mkdir(exist_ok=False)
            output = candidate
            (output / evidence.MAPPING).write_bytes((HERE / 'Runtime-Test-Mapping.csv').read_bytes())
        registry_path = HERE / 'registry.json'
        registry_sha = file_sha(registry_path)
        registry = load(registry_path)
        require(registry['schemaVersion'] == evidence.FORMAT, 'unsupported Runtime test registry schema')
        require((HERE / 'registry.sha256').read_text(encoding='ascii').split()[0] == registry_sha,
                'independent Runtime test registry hash differs')
        identity, files = inspect_release(args.release_manifest.resolve(), registry)
        check_catalog(registry)
        if output is None:
            report = check_archived(args.check_report, identity, files, registry_sha, registry, args.evidence_sha256)
        else:
            evidence.mapping_rows(output / evidence.MAPPING, files, registry)
            execute(output, run_id, registry, files)
            require(file_sha(registry_path) == registry_sha, 'Runtime test registry changed during execution')
            check_catalog(registry)
            anchor = evidence.seal(output, run_id, identity, files, registry, registry_sha, started, now())
            report = check_archived(output, identity, files, registry_sha, registry, anchor)
            print(f'Run ID {run_id}\nIndependent evidence manifest SHA-256 {anchor}')
        print(f"Release Runtime gate: {report['status']} (exit {report['exitCode']})")
        return report['exitCode']
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, csv.Error,
            subprocess.SubprocessError) as exc:
        if output is not None:
            save(output / 'gate-rejection.json', {'runId': run_id, 'started': started, 'finished': now(),
                                                 'status': 'FAIL', 'exitCode': 1, 'reason': str(exc)})
        print('Release Runtime gate: FAIL: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
