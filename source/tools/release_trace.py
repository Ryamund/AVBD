"""Independent file/version checks; never builds, deploys, or starts services."""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

import release_identity as identity
from quality_gate import child_environment, run_job

EXCLUDED={'bin','obj','artifacts','__pycache__','dependencies','.git','quality-reports','node_modules'}
SOURCE_TYPES={'.cs','.csproj','.ps1','.py','.js','.cjs','.json','.html','.md'}
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def now():return datetime.now(timezone.utc).isoformat()
def require(ok,message):
    if not ok:raise ValueError(message)
def save(path,data):
    require(path is not None,'需要输出文件路径')
    with Path(path).open('x',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False,indent=2)
def files(root,source=False):
    return {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*'))
        if p.is_file() and not any(x.lower() in EXCLUDED for x in p.relative_to(root).parts)
        and (p.suffix.lower() in SOURCE_TYPES if source else p.name not in ('release-manifest.json','build-trace.json'))}
def project(root):
    matches=[p for p in (root/'AVBD.ControlCenter.csproj',root/'ControlCenter/AVBD.ControlCenter.csproj') if p.is_file()]
    require(len(matches)==1,'找不到唯一实际工程文件')
    version=ET.parse(matches[0]).findtext('.//Version')
    require(bool(version),'工程缺少 Version')
    return matches[0],version
def binary_versions(release):
    # Static .NET file metadata only. No assembly execution, GUI or network.
    script="$ErrorActionPreference='Stop'; @('AVBD.ControlCenter.exe','AVBD.ControlCenter.dll') | ForEach-Object {$p=Join-Path $env:AVBD_TRACE_RELEASE $_; $v=[Diagnostics.FileVersionInfo]::GetVersionInfo($p); [pscustomobject]@{name=$_;version=$v.ProductVersion;fileVersion=$v.FileVersion}} | ConvertTo-Json -Compress"
    result=subprocess.run(['pwsh','-NoProfile','-NonInteractive','-Command',script],env={**os.environ,'AVBD_TRACE_RELEASE':str(release)},capture_output=True,text=True,encoding='utf-8',timeout=15)
    require(result.returncode==0,'无法独立读取二进制版本：'+result.stderr)
    return json.loads(result.stdout)
def check_versions(engineering,snapshot,binaries):
    require(engineering==snapshot,f'工程版本 {engineering} 与源码快照 {snapshot} 不一致')
    for binary in binaries:
        actual=(binary.get('version') or '').split('+')[0]
        require(actual==snapshot,f"二进制 {binary['name']} 版本 {actual} 与实际源码快照 {snapshot} 不一致")
def rollback(path):
    require(path and Path(path).is_file(),'缺少实际回滚 ZIP 包')
    with zipfile.ZipFile(path) as archive:
        require(archive.testzip() is None,'回滚包损坏')
        names={Path(x).name for x in archive.namelist()}
        require({'AVBD.ControlCenter.exe','AVBD.ControlCenter.dll','release-manifest.json'}<=names,'回滚包缺少程序或清单')
        entries=[x for x in archive.namelist() if not x.endswith('/')]
        require(len(entries)==len(set(entries)),'回滚包含重复文件')
        manifests=[x for x in entries if Path(x).name=='release-manifest.json']
        require(len(manifests)==1,'回滚包清单不唯一')
        prefix=manifests[0][:-len('release-manifest.json')]
        manifest=json.loads(archive.read(manifests[0]).decode('utf-8-sig'))
        declared={f['path'].replace('\\','/'):f['sha256'].lower() for f in manifest['files']}
        require(len(declared)==len(manifest['files']),'回滚包清单重复')
        actual={name[len(prefix):]:hashlib.sha256(archive.read(name)).hexdigest() for name in entries
                if name.startswith(prefix) and Path(name).name not in ('release-manifest.json','build-trace.json')}
        require(all(name.startswith(prefix) and '..' not in Path(name).parts for name in entries),'回滚包含越界路径')
        require(actual==declared,'回滚包内部文件集合或摘要与清单不一致')
    return dict(path=str(Path(path).resolve()),sha256=sha(Path(path)))
def verify_manifest(release,actual):
    manifest=json.loads((release/'release-manifest.json').read_text('utf-8-sig'))
    declared={f['path'].replace('\\','/'):f['sha256'].lower() for f in manifest['files']}
    require(len(declared)==len(manifest['files']),'发布清单含重复路径')
    require(declared==actual,'实际发布包文件集合或 SHA-256 与清单不一致')
def legacy_main(args):
    root=Path(args.source_root).resolve();proj,source_version=project(root)
    if args.mode=='CaptureSource':
        record=dict(schemaVersion=1,capturedAt=now(),sourceRoot=str(root),project=proj.relative_to(root).as_posix(),sourceVersion=source_version,files=files(root,True))
        save(args.source_record,record);return dict(result='PASS',operation='CaptureSource',sourceVersion=source_version,sourceFiles=len(record['files']))
    require(args.release_root,'需要 ReleaseRoot')
    release=Path(args.release_root).resolve();binaries=binary_versions(release)
    engineering_root=Path(__file__).resolve().parents[1]
    _,engineering_version=project(engineering_root)
    # Deliberately checked before trusting any receipt or self-declared manifest.
    check_versions(engineering_version,source_version,binaries)
    actual=files(release);verify_manifest(release,actual)
    config=release/'runtime/settings.json';require(config.is_file(),'缺少实际配置')
    require(args.receipt,'需要 Receipt')
    if args.mode=='SealBuild':
        require(args.source_record and args.build_log and args.build_exit_code==0 and args.build_started_at and args.build_finished_at,'需要构建前源码记录、构建起止时间、实际构建日志和成功退出码 0')
        record=json.loads(Path(args.source_record).read_text('utf-8-sig'))
        require(record['sourceVersion']==source_version and record['files']==files(root,True),'构建前后源码摘要不一致')
        require(record['sourceRoot']==str(root),'源码记录不属于此目录')
        log=Path(args.build_log);require(log.is_file() and log.stat().st_size>0,'构建日志缺失或为空')
        tools=subprocess.run(['dotnet','--version'],capture_output=True,text=True,timeout=15)
        require(tools.returncode==0,'无法读取已安装 SDK 版本')
        powershell=subprocess.run(['pwsh','-NoProfile','-NonInteractive','-Command','$PSVersionTable.PSVersion.ToString()'],capture_output=True,text=True,timeout=15)
        require(powershell.returncode==0,'无法读取 PowerShell 版本')
        started=datetime.fromisoformat(args.build_started_at);finished=datetime.fromisoformat(args.build_finished_at)
        require(started.tzinfo and finished.tzinfo,'构建时间必须带时区')
        require(datetime.fromisoformat(record['capturedAt'])<=started<=finished<=datetime.now(timezone.utc),'构建时间顺序无效')
        evidence=dict(schemaVersion=1,sealedAt=now(),sourceRoot=str(root),sourceVersion=source_version,
            sourceRecord=dict(path=str(Path(args.source_record).resolve()),sha256=sha(Path(args.source_record))),sourceFiles=record['files'],
            binaries=binaries,packageFiles=actual,configHash=sha(config),rollback=rollback(args.rollback_package),
            buildLog=dict(path=str(log.resolve()),sha256=sha(log)),buildExitCode=0,sourceCapturedAt=record['capturedAt'],
            buildStartedAt=started.isoformat(),buildFinishedAt=finished.isoformat(),
            tools=dict(dotnet=tools.stdout.strip(),python=sys.version,powershell=powershell.stdout.strip()))
        save(args.receipt,evidence)
    else:
        evidence=json.loads(Path(args.receipt).read_text('utf-8-sig'))
        require(evidence['sourceRoot']==str(root),'凭据源码路径不匹配')
        require(evidence['sourceVersion']==source_version and evidence['sourceFiles']==files(root,True),'实际源码与构建凭据不同')
        require(evidence['packageFiles']==actual and evidence['configHash']==sha(config),'实际产物或配置与构建凭据不同')
        require(evidence['binaries']==binaries,'实际二进制版本元数据发生变化')
        for key in ('sourceRecord','buildLog'):
            require(sha(Path(evidence[key]['path']))==evidence[key]['sha256'],key+' 缺失或摘要不符')
        require(rollback(evidence['rollback']['path'])==evidence['rollback'],'实际回滚包摘要不一致')
        require(evidence['buildExitCode']==0 and all(evidence['tools'].get(k) for k in ('dotnet','python','powershell')),'缺少成功构建和工具凭据')
        require(datetime.fromisoformat(evidence['sourceCapturedAt'])<=datetime.fromisoformat(evidence['buildStartedAt'])<=datetime.fromisoformat(evidence['buildFinishedAt'])<=datetime.fromisoformat(evidence['sealedAt']),'构建时间顺序无效')
    return dict(result='PASS',operation=args.mode,sourceVersion=source_version,binaries=binaries,packageFileCount=len(actual),configHash=sha(config))


PROJECT = Path(__file__).resolve().parents[1]
EXE = 'AVBD.ControlCenter.exe'
DLL = 'AVBD.ControlCenter.dll'
CONFIG = 'runtime/settings.json'
SOURCE = '.avbd/source'
EVIDENCE = '.avbd/evidence'
SOURCE_RECORD = EVIDENCE + '/source.json'
BUILD_RECORD = EVIDENCE + '/build.json'
GATE_REPORT = EVIDENCE + '/quality-gate.json'
GATE_CATALOG = EVIDENCE + '/quality-tests.json'
MANIFEST = 'release-manifest.json'
TRACE = 'build-trace.json'
VOLATILE = {'bin', 'obj', 'artifacts', '__pycache__', 'deliveries', '.git', '.vs', 'node_modules'}
SOURCE_EXTENSIONS = {
    '.cs', '.csproj', '.props', '.targets', '.resx', '.resources', '.ico', '.png',
    '.jpg', '.jpeg', '.bmp', '.gif', '.svg', '.manifest', '.config', '.json',
    '.xml', '.html', '.css', '.js', '.txt', '.xaml',
}


def read_json(path):
    return json.loads(path.read_text('utf-8-sig'))


def child_path(root, name):
    return identity.resolve_relative(root, name)


def tree_names(root, excluded=(), root_excluded=()):
    """Walk a real directory without following junctions or links."""
    identity.reject_link(root)
    result = []

    def fail(error):
        raise error

    for directory, dirs, filenames in os.walk(root, onerror=fail):
        current = Path(directory)
        skip = set(excluded) | (set(root_excluded) if current == root else set())
        dirs[:] = sorted(d for d in dirs if d.casefold() not in skip)
        for name in dirs + sorted(filenames):
            identity.reject_link(current / name)
        result.extend((current / name).relative_to(root).as_posix() for name in sorted(filenames))
    return sorted(result)


def payload_files(root, legacy=False):
    ignored = {MANIFEST, TRACE}
    names = [n for n in tree_names(root, {'__pycache__'} if legacy else (), {'.avbd'})
             if n not in ignored and (not legacy or not n.lower().endswith(('.pyc', '.pyo')))]
    require(not any(is_private_input(name) for name in names), 'private or generated file in release payload')
    return identity.manifest(root, names)


def is_private_input(name):
    path = Path(name)
    return (any(part.casefold() in {'secrets', 'credentials', 'logs', 'temp', '.avbd', *VOLATILE} for part in path.parts)
            or bool(re.match(r'(?i)^(?:\.env|secrets?|credentials?|tokens?|cookies?|passwords?|api[-_]?keys?)(?:\.|$)', path.name))
            or path.suffix.casefold() in {'.key', '.pem', '.pfx', '.dpapi', '.sqlite', '.db', '.log', '.tmp', '.pyc', '.pyo'})


def copy_inputs(origin, target, names):
    for name in names:
        destination = child_path(target, name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with child_path(origin, name).open('rb') as source, destination.open('xb') as output:
            shutil.copyfileobj(source, output)


def capture_source(root, record_path, build_id):
    project_file, version = project(root)
    recorded = {
        'schemaVersion': 2, 'buildId': build_id, 'capturedAt': now(),
        'project': project_file.relative_to(root).as_posix(), 'version': version,
        'files': identity.manifest(root, tree_names(root)),
    }
    recorded['sourceDigest'] = identity.manifest_digest(recorded['files'])
    save(record_path, recorded)
    return recorded


def checked_source(root, record):
    project_file, version = project(root)
    source = identity.manifest(root, tree_names(root))
    require(record['schemaVersion'] == 2 and record['project'] == project_file.relative_to(root).as_posix()
            and record['version'] == version and record['files'] == source
            and record['sourceDigest'] == identity.manifest_digest(source), 'source snapshot digest mismatch')
    return version


def dotnet_environment(work):
    env = child_environment(str(work))
    for name in ('programdata', 'profile', 'appdata', 'localappdata', 'packages', 'dotnet-home'):
        (work / name).mkdir()
    env.update(
        ProgramFiles=os.environ.get('ProgramFiles', r'C:\Program Files'),
        PROGRAMDATA=str(work / 'programdata'), ALLUSERSPROFILE=str(work / 'programdata'),
        USERPROFILE=str(work / 'profile'), APPDATA=str(work / 'appdata'), LOCALAPPDATA=str(work / 'localappdata'),
        HOMEDRIVE=work.drive, HOMEPATH=str(work)[len(work.drive):],
        NUGET_PACKAGES=str(work / 'packages'), DOTNET_CLI_HOME=str(work / 'dotnet-home'),
        DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1', DOTNET_NOLOGO='1', DOTNET_CLI_TELEMETRY_OPTOUT='1',
        DOTNET_GENERATE_ASPNET_CERTIFICATE='false', DOTNET_ADD_GLOBAL_TOOLS_TO_PATH='0',
        MSBUILDDISABLENODEREUSE='1',
    )
    return env


METADATA_READER = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;

public static class AvbdMetadataReader
{
    public static Dictionary<string,string> Read(string path)
    {
        using var stream = File.OpenRead(path);
        using var pe = new PEReader(stream);
        var reader = pe.GetMetadataReader();
        var definition = reader.GetAssemblyDefinition();
        var result = new Dictionary<string,string> {
            ["name"] = reader.GetString(definition.Name),
            ["assemblyVersion"] = definition.Version.ToString()
        };
        foreach (var handle in definition.GetCustomAttributes())
        {
            var attribute = reader.GetCustomAttribute(handle);
            if (attribute.Constructor.Kind != HandleKind.MemberReference) continue;
            var constructor = reader.GetMemberReference((MemberReferenceHandle)attribute.Constructor);
            if (constructor.Parent.Kind != HandleKind.TypeReference) continue;
            var type = reader.GetTypeReference((TypeReferenceHandle)constructor.Parent);
            if (reader.GetString(type.Namespace) != "System.Reflection"
                || reader.GetString(type.Name) != "AssemblyMetadataAttribute") continue;
            var blob = reader.GetBlobReader(attribute.Value);
            if (blob.ReadUInt16() != 1) throw new BadImageFormatException("Invalid metadata attribute");
            var key = blob.ReadSerializedString();
            var value = blob.ReadSerializedString();
            if (key == "AVBD.BuildId" || key == "AVBD.SourceDigest")
                result.Add(key, value);
        }
        return result;
    }
}
'''


def read_binaries(root, with_identity=True):
    """Read version resources and CLR metadata without loading or starting AVBD."""
    for name in (EXE, DLL):
        require(child_path(root, name).is_file(), 'missing binary: ' + name)
    script = "$ErrorActionPreference='Stop'\n$root=$env:AVBD_TRACE_RELEASE\n"
    script += '''
    $versions = @('AVBD.ControlCenter.exe','AVBD.ControlCenter.dll') | ForEach-Object {
        $version = [Diagnostics.FileVersionInfo]::GetVersionInfo((Join-Path $root $_))
        [pscustomobject]@{name=$_;version=$version.ProductVersion;fileVersion=$version.FileVersion}
    }
    '''
    if with_identity:
        script += "\nAdd-Type -TypeDefinition @'\n" + METADATA_READER + "\n'@\n"
        script += "$assembly=[AvbdMetadataReader]::Read((Join-Path $root 'AVBD.ControlCenter.dll'))\n"
    script += '[pscustomobject]@{versions=@($versions);assembly=$assembly} | ConvertTo-Json -Depth 5 -Compress'
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    with tempfile.TemporaryDirectory(prefix='avbd-trace-') as temp:
        work = Path(temp)
        env = child_environment(temp)
        env['AVBD_TRACE_RELEASE'] = str(root)
        output, error = work / 'out', work / 'err'
        code, state, reason = run_job(
            ['pwsh', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
            work, env, 30, output, error)
        require(code == 0 and not state, 'binary metadata read failed: ' + (reason or error.read_text('utf-8'))[:2000])
        return read_json(output)


def check_identity(root, record):
    binaries = read_binaries(root)
    version = record['version']
    check_versions(version, version, binaries['versions'])
    assembly = binaries['assembly']
    segments = version.split('-', 1)[0].split('.')
    require(1 <= len(segments) <= 4 and all(s.isdigit() for s in segments), 'invalid project version')
    assembly_version = '.'.join(str(int(s)) for s in segments + ['0'] * (4 - len(segments)))
    require(assembly['name'] == 'AVBD.ControlCenter' and assembly['assemblyVersion'] == assembly_version,
            'assembly version mismatch')
    require(assembly.get('AVBD.BuildId') == record['buildId'], 'assembly Build ID mismatch')
    require(assembly.get('AVBD.SourceDigest') == record['sourceDigest'], 'assembly source digest mismatch')
    return binaries


def declared_files(record):
    rows = record['files']
    declared = {item['path'].replace('\\', '/'): item['sha256'].lower() for item in rows}
    require(len(declared) == len(rows) == len({name.casefold() for name in declared}), 'duplicate manifest path')
    return declared


def identity_summary(record):
    return {key: record[key] for key in ('buildId', 'version', 'sourceDigest', 'payloadDigest', 'configHash')}


def package_manifest(root, source):
    actual = payload_files(root)
    require({EXE, DLL, CONFIG} <= actual.keys(), 'release binary or configuration missing')
    return {
        'schemaVersion': 2, 'buildId': source['buildId'], 'version': source['version'],
        'sourceDigest': source['sourceDigest'], 'payloadDigest': identity.manifest_digest(actual),
        'configHash': actual[CONFIG], 'source': SOURCE, 'program': EXE,
        'files': [{'path': name, 'sha256': digest} for name, digest in actual.items()],
    }


def stable_release(store, release_id):
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}', release_id or ''), 'invalid stable release ID')
    stable = child_path(store, release_id)
    record = read_json(child_path(stable, MANIFEST))
    declared = declared_files(record)
    if record.get('schemaVersion') == 2:
        verified = verify_package(stable)
        require(verified['buildId'] == release_id, 'stable release folder differs from Build ID')
        data = identity_summary(verified)
        actual = declared
        kind = 'verified'
    else:
        # Preserve the old audit failure. This compares legacy payload bytes only.
        actual = payload_files(stable, legacy=True)
        declared = {name: digest for name, digest in declared.items()
                    if '__pycache__' not in Path(name).parts and not name.lower().endswith(('.pyc', '.pyo'))}
        require(actual == declared and {EXE, DLL, CONFIG} <= actual.keys(), 'legacy stable payload mismatch')
        binaries = read_binaries(stable, with_identity=False)['versions']
        version = (binaries[0].get('version') or '').split('+')[0]
        require(bool(version), 'legacy stable version missing')
        check_versions(version, version, binaries)
        data = dict(buildId=None, version=version, sourceDigest=None,
                    payloadDigest=identity.manifest_digest(actual), configHash=actual[CONFIG])
        kind = 'legacy-payload-only'
    summary = dict(data, releaseId=release_id, kind=kind, manifestSha256=identity.sha256(child_path(stable, MANIFEST)))
    return stable, summary, actual


def check_gate(report, catalog, catalog_path, version):
    required = {row['id'] for row in catalog['tests'] if row.get('enabled') and row['category'] in ('SAFE_UNIT', 'SAFE_INTEGRATION')}
    tested = [row for row in report['tests'] if row.get('selected')]
    require(report['action'] == 'Run' and report['exitCode'] == 0 and not report['unreviewed']
            and report['sourceVersion'] == version and report['catalogHash'] == identity.sha256(catalog_path)
            and bool(required) and report['selected'] == len(tested) == len(required)
            and {row['id'] for row in tested} == required
            and all(row['result'] == 'PASS' and row['exitCode'] == 0 and row['details']['testsRun'] > 0 for row in tested),
            'successful full QualityGate report required')
    return tested


def record_gate(package, report_path, report_hash, version):
    require(identity.sha256(report_path) == report_hash.lower(), 'QualityGate report digest mismatch')
    catalog = PROJECT / 'tools/quality-tests.json'
    report, review = read_json(report_path), read_json(catalog)
    tested = check_gate(report, review, catalog, version)
    output_dir = report_path.parent / (report_path.stem + '-output')
    shutil.copyfile(report_path, package / GATE_REPORT)
    shutil.copyfile(catalog, package / GATE_CATALOG)
    require(identity.sha256(package / GATE_REPORT) == report_hash.lower()
            and identity.sha256(package / GATE_CATALOG) == report['catalogHash'], 'gate evidence changed during copy')
    for index, row in enumerate(tested, 1):
        for output in ('stdout', 'stderr'):
            log = Path(row[output])
            require(log.resolve().parent == output_dir.resolve() and log.is_file(), 'missing QualityGate output')
            shutil.copyfile(log, package / EVIDENCE / f'gate-{index}.{output}')


def build_project(package, work, source):
    env = dotnet_environment(work)
    feed = work / 'offline-feed'
    feed.mkdir()
    nuget = work / 'NuGet.Config'
    nuget.write_text('<configuration><packageSources><clear/></packageSources>'
                     '<fallbackPackageFolders><clear/></fallbackPackageFolders></configuration>', encoding='utf-8')
    snap = package / SOURCE
    compilation = work / 'project'
    compilation.mkdir()
    copy_inputs(snap, compilation, source['files'])
    checked_source(compilation, source)
    project_path = child_path(compilation, source['project'])
    attributes = [
        '-p:ImportDirectoryBuildProps=false', '-p:ImportDirectoryBuildTargets=false',
        '-p:ImportDirectoryPackagesProps=false', '-p:UseSharedCompilation=false', '-m:1',
    ]
    commands = [
        ('sdk', ['--version']),
        ('restore', ['restore', str(project_path), '--configfile', str(nuget), '--source', str(feed),
                     '--disable-build-servers', '-p:NuGetAudit=false', *attributes]),
        ('build', ['build', str(project_path), '-c', 'Release', '--no-restore', '--disable-build-servers',
                   '-o', str(package), f"-p:AvbdBuildId={source['buildId']}",
                   f"-p:AvbdSourceDigest={source['sourceDigest']}", *attributes]),
    ]
    record = {'startedAt': now(), 'steps': []}
    record_path = package / BUILD_RECORD
    for name, args in commands:
        output = package / EVIDENCE / (name + '.stdout')
        error = package / EVIDENCE / (name + '.stderr')
        code, state, reason = run_job(['dotnet', *args], compilation, env, 240, output, error)
        record['steps'].append(dict(name=name, exitCode=code, state=state, reason=reason))
        record['finishedAt'] = now()
        record_path.write_text(json.dumps(record, indent=2), encoding='utf-8')
        require(code == 0 and not state, f'.NET {name} failed (exit {code}); see {output.name} and {error.name}')
    record['sdkVersion'] = (package / EVIDENCE / 'sdk.stdout').read_text('utf-8-sig').strip()
    record_path.write_text(json.dumps(record, indent=2), encoding='utf-8')


def check_config(path):
    """Reject credential fields and credential-bearing URLs in packaged templates."""
    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                normalized = re.sub(r'[^a-z0-9]', '', key.lower())
                require(not any(word in normalized for word in ('apikey', 'token', 'password', 'cookie', 'secret', 'credential')),
                        'credential field in release configuration: ' + path.name)
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str) and value.lower().startswith(('http://', 'https://')):
            from urllib.parse import urlsplit
            parts = urlsplit(value)
            require(not (parts.username or parts.password or parts.query or parts.fragment),
                    'credential-bearing URL in release configuration: ' + path.name)
    visit(read_json(path))


def copy_runtime(package, dependencies):
    profile_path = PROJECT.parent / 'D1-Release-Scope.json'
    profile = read_json(profile_path)
    origin = PROJECT.parent / 'payload-input'
    approved = {row['path']: row['sha256'] for row in profile if row['inRelease'] and row['module'] == 'Runtime'}
    require(identity.manifest(origin, tree_names(origin)) == approved, 'D1 runtime profile drift')
    copy_inputs(origin, package, sorted(approved))
    check_config(package / CONFIG)
    save(package / EVIDENCE / 'd1-runtime-profile.json', dict(files=approved, scope=profile, scopeSha256=identity.sha256(profile_path)))

def archive_payload(package, filename, origin, summary, files, description):
    relative = '.avbd/' + filename
    path = child_path(package, relative)
    identity.write_archive(path, origin, dict(summary, files=files), description)
    return {'path': relative, 'sha256': identity.sha256(path)}


def seal_build(package, source, store, stable_id):
    checked_source(package / SOURCE, source)
    binaries = check_identity(package, source)
    record = package_manifest(package, source)
    stable, previous, previous_files = stable_release(store, stable_id)
    save(package / MANIFEST, record)
    archive = archive_payload(package, 'archive.zip', package,
                              dict(identity_summary(record), kind='current-build'),
                              declared_files(record), 'Archive of this build. This is not the previous stable version.\n')
    rollback_artifact = archive_payload(package, 'rollback.zip', stable, previous, previous_files,
                                        'Previous stable payload. Keep the original release directory and its records.\n'
                                        'A legacy payload backup does not replace missing source provenance.\n')
    evidence = identity.manifest(package / EVIDENCE, tree_names(package / EVIDENCE))
    save(package / TRACE, dict(
        identity_summary(record), schemaVersion=2, sealedAt=now(),
        manifestSha256=identity.sha256(package / MANIFEST), binaries=binaries,
        evidenceFiles=evidence, currentArchive=archive, rollback=rollback_artifact, previous=previous,
    ))
    return record


def confirm_archived(package, artifact, name, expected):
    require(artifact['path'] == '.avbd/' + name, 'unexpected archive path')
    record = identity.verify_rollback(
        child_path(package, artifact['path']), expected['buildId'], expected['sourceDigest'],
        expected['payloadDigest'], artifact['sha256'])
    files = record.pop('files')
    require(record == expected and files.get(CONFIG) == expected['configHash'], 'archive identity or configuration mismatch')
    return files


def verify_package(package, store=None, require_published=False):
    identity.reject_link(package)
    record = read_json(child_path(package, MANIFEST))
    trace = read_json(child_path(package, TRACE))
    require(record['schemaVersion'] == 2 and trace['schemaVersion'] == 2
            and record['source'] == SOURCE and record['program'] == EXE
            and re.fullmatch('[a-f0-9]{32}', record['buildId'])
            and identity_summary(record) == identity_summary(trace), 'unsealed or inconsistent release identity')
    if require_published:
        require(store is not None and package == child_path(store, record['buildId']),
                'release has not been published in its Build ID directory')
    require(identity.sha256(package / MANIFEST) == trace['manifestSha256'], 'release manifest digest mismatch')

    evidence = package / EVIDENCE
    require(identity.manifest(evidence, tree_names(evidence)) == trace['evidenceFiles'], 'build evidence digest mismatch')
    source = read_json(child_path(package, SOURCE_RECORD))
    version = checked_source(child_path(package, SOURCE), source)
    require(version == record['version'] and source['buildId'] == record['buildId']
            and source['sourceDigest'] == record['sourceDigest'], 'release source identity mismatch')
    build = read_json(child_path(package, BUILD_RECORD))
    require([step['name'] for step in build['steps']] == ['sdk', 'restore', 'build']
            and all(step['exitCode'] == 0 and step['state'] is None for step in build['steps'])
            and bool(build['sdkVersion']) and source['capturedAt'] <= build['startedAt'] <= build['finishedAt'] <= trace['sealedAt'],
            'successful build record required')
    catalog = child_path(package, GATE_CATALOG)
    tested = check_gate(read_json(child_path(package, GATE_REPORT)), read_json(catalog), catalog, version)
    for index in range(1, len(tested) + 1):
        require(all(f'gate-{index}.{output}' in trace['evidenceFiles'] for output in ('stdout', 'stderr')),
                'incomplete QualityGate output')

    actual = payload_files(package)
    declared = declared_files(record)
    if actual != declared:
        changed = sorted(name for name in actual.keys() | declared.keys() if actual.get(name) != declared.get(name))
        raise ValueError('payload file mismatch: ' + ', '.join(changed[:8]))
    require({EXE, DLL, CONFIG} <= actual.keys() and actual[CONFIG] == record['configHash']
            and identity.manifest_digest(actual) == record['payloadDigest'], 'payload or config digest mismatch')
    require(check_identity(package, record) == trace['binaries'], 'binary version evidence changed')
    current = confirm_archived(package, trace['currentArchive'], 'archive.zip',
                               dict(identity_summary(record), kind='current-build'))
    require(current == actual, 'current archive differs from published payload')
    previous = trace['previous']
    rollback_files = confirm_archived(package, trace['rollback'], 'rollback.zip', previous)
    require({EXE, DLL, CONFIG} <= rollback_files.keys(), 'rollback payload incomplete')
    require(set(tree_names(package / '.avbd', root_excluded={'source', 'evidence'}))
            == {'archive.zip', 'rollback.zip'}, 'unexpected release identity files')
    if store is not None:
        require(previous['releaseId'] != record['buildId'], 'rollback refers to current release')
        _, live_previous, previous_files = stable_release(store, previous['releaseId'])
        require(live_previous == previous and previous_files == rollback_files, 'previous stable release changed or is missing')
    return dict(identity_summary(record), result='PASS', operation='Verify', previousReleaseId=previous['releaseId'],
                previousKind=previous['kind'], files=len(actual))


def stage_build(args):
    require(re.fullmatch('[a-f0-9]{32}', args.build_id or ''), 'invalid Build ID')
    require(args.destination and args.stable_program and args.gate_report and args.gate_hash and args.dependencies,
            'destination, stable program, dependency path and QualityGate evidence are required')
    destination = Path(args.destination).resolve()
    store = child_path(destination, 'releases')
    identity.reject_link(store)
    previous = Path(args.stable_program).absolute()
    require(previous.name == EXE and previous.parent.parent.resolve() == store
            and previous.resolve() == child_path(store, previous.parent.name + '/' + EXE)
            and previous.is_file(), 'stable program must be in the destination release store')
    require(not child_path(store, args.build_id).exists(), 'release Build ID already exists')
    staging = child_path(destination, 'staging/' + args.build_id)
    staging.mkdir(parents=True, exist_ok=False)
    print('staging: ' + str(staging), file=sys.stderr)
    package = staging / 'package'
    source_root = package / SOURCE
    source_root.mkdir(parents=True)
    (package / EVIDENCE).mkdir()

    source_directory = PROJECT / 'ControlCenter'
    names = [name for name in tree_names(source_directory, VOLATILE, {'runtime', 'tests'})
             if Path(name).suffix.lower() in SOURCE_EXTENSIONS and not is_private_input(name)]
    copy_inputs(source_directory, source_root, names)
    source = capture_source(source_root, package / SOURCE_RECORD, args.build_id)
    record_gate(package, Path(args.gate_report), args.gate_hash, source['version'])
    with tempfile.TemporaryDirectory(dir=staging, prefix='sdk-') as work:
        build_project(package, Path(work), source)
    copy_runtime(package, Path(args.dependencies))
    record = seal_build(package, source, store, previous.parent.name)
    return dict(identity_summary(record), result='PASS', operation='StageBuild', staging=str(package))


def main(args):
    if args.mode == 'StageBuild':
        return stage_build(args)
    if args.mode == 'Verify':
        release = Path(args.release_root) if args.release_root else None
        if release and (getattr(args, 'require_published', False) or getattr(args, 'release_store', None)
                        or not args.source_root or (release / '.avbd').is_dir()):
            identity.reject_link(release)
            store_arg = getattr(args, 'release_store', None)
            store = Path(store_arg) if store_arg else None
            if store is not None:
                identity.reject_link(store)
                store = store.resolve()
            return verify_package(release.resolve(), store, getattr(args, 'require_published', False))
    require(args.source_root, 'SourceRoot required for legacy trace')
    return legacy_main(args)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--mode',choices=('CaptureSource','SealBuild','Verify','StageBuild'),required=True)
    for name in ('source-root','release-root','source-record','receipt','rollback-package','build-log',
                 'build-started-at','build-finished-at','report','destination','build-id','stable-program',
                 'gate-report','gate-hash','dependencies','release-store'):
        parser.add_argument('--'+name)
    parser.add_argument('--require-published',action='store_true')
    parser.add_argument('--build-exit-code',type=int)
    args=parser.parse_args()
    try:result=main(args);code=0
    except (ValueError,KeyError,ET.ParseError,zipfile.BadZipFile) as error:result=dict(result='FAIL',reason=str(error));code=1
    except Exception as error:result=dict(result='BLOCKED',reason=str(error));code=2
    result.update(at=now(),exitCode=code)
    if args.report:save(args.report,result)
    print(json.dumps(result,ensure_ascii=False));sys.exit(code)

