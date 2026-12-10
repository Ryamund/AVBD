"""Bind a frozen release-test mapping, runner records and derived report to one run."""
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re

FORMAT = 2
RUNNERS = ('python', 'powershell')
MAPPING = 'runtime-mapping.snapshot.csv'
PROFILE = 'runtime-profile-manifest.json'
RESULTS = 'test-results.json'
REPORT = 'gate-run-report.json'
CHECKS = 'execution-checks.json'
MANIFEST = 'run-evidence-manifest.json'
SUMS = 'SHA256SUMS.txt'
DIGEST = re.compile(r'[a-f0-9]{64}')
RUN_ID = re.compile(r'[a-f0-9]{32}')
ACTIVE = {'DIRECT_RELEASE_TESTED', 'INDIRECT_TESTED'}
STATUSES = {
    'PASS': 'PassedTests', 'FAIL': 'FailedTests', 'BLOCKED': 'BlockedTests',
    'NOT_TESTED': 'NotTestedTests', 'NOT_APPLICABLE': 'NotApplicableTests',
    'UNKNOWN': 'UnknownTests',
}
COLUMNS = (
    'ReleasePath', 'ReleaseSHA256', 'EngineeringPath', 'EngineeringSHA256', 'IdentityMatch',
    'TestIDs', 'TestSource', 'ActualTestTarget', 'EvidenceType', 'TestResult', 'BlockedTestIDs',
    'RiskLevel', 'Deviation', 'HistoricalCandidateTestIDs', 'HistoricalCandidateTestSource',
    'CriticalBehaviorStatus',
)
RAW_SUFFIXES = ('.stdout', '.stderr', '-identity.json', '-invocation.json')
FILES = frozenset({MAPPING, PROFILE, RESULTS, REPORT, CHECKS, 'stdout.log', 'stderr.log'}
                  | {runner + suffix for runner in RUNNERS for suffix in RAW_SUFFIXES})


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def file_sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            + '\n').encode('utf-8')


def save(path, value):
    path.write_bytes(json_bytes(value))


def read(path, canonical=True):
    data = path.read_bytes()
    value = json.loads(data.decode('utf-8-sig'))
    if canonical:
        require(data == json_bytes(value), f'noncanonical JSON: {path.name}')
    return value


def profile_id(files):
    data = json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def relative(name):
    path = PurePosixPath(name)
    require(path.parts and path.as_posix() == name and not path.is_absolute()
            and '..' not in path.parts and '\\' not in name and ':' not in name,
            f'unsafe evidence path: {name}')
    return path


def no_reparse(path):
    return not path.is_symlink() and not getattr(path.lstat(), 'st_file_attributes', 0) & 0x400


def distinct(values, context):
    require(all(isinstance(value, str) and value and value == value.strip() for value in values)
            and len(values) == len(set(values)), f'invalid or duplicate Test ID: {context}')
    return set(values)


def mapping_rows(path, files, registry):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, strict=True)
        require(tuple(reader.fieldnames or ()) == COLUMNS, 'mapping CSV columns differ')
        rows = list(reader)
    require(all(None not in row and None not in row.values() for row in rows), 'malformed mapping row')
    require(len(rows) == len(files)
            and {row['ReleasePath']: row['ReleaseSHA256'] for row in rows} == files,
            'mapping Runtime Profile paths or hashes differ')
    planned = {test for ids in registry['expectedCases'].values() for test in ids}
    for row in rows:
        name = row['ReleasePath']
        ids = distinct(row['TestIDs'].split(';') if row['TestIDs'] else [], name)
        blocked = distinct(row['BlockedTestIDs'].split(';') if row['BlockedTestIDs'] else [], name)
        kind = row['EvidenceType']
        require(row['RiskLevel'] in {'P0', 'P1', 'P2', 'P3'}, f'invalid risk level: {name}')
        require(kind in ACTIVE | {'STATIC_CHECK_ONLY', 'NOT_TESTED', 'NOT_APPLICABLE'}
                and row['CriticalBehaviorStatus'] in {'PASS', 'PARTIAL', 'BLOCKED', 'NOT_TESTED'},
                f'invalid mapping coverage: {name}')
        require(ids <= planned and blocked <= ids and bool(ids) == (kind in ACTIVE),
                f'mapping Test IDs outside approved coverage: {name}')
        require(row['TestResult'] == ('PASS' if kind in ACTIVE else 'NOT_TESTED'),
                f'invalid historical mapping result: {name}')
    require(file_sha(path) == registry['reviewedMappingSha256'],
            'mapping SHA-256 differs from the reviewed risk and test policy')
    return sorted(rows, key=lambda row: row['ReleasePath'])


def runtime_snapshot(run_id, identity, files):
    require(identity['profileDigest'] == profile_id(files), 'formal Runtime Profile digest differs')
    for name, digest in files.items():
        require(relative(name).parts[0] == 'runtime' and len(relative(name).parts) > 1
                and DIGEST.fullmatch(digest), f'invalid formal Runtime Profile entry: {name}')
    return {
        'schemaVersion': FORMAT, 'runId': run_id, 'identity': identity, 'files': files,
        'runtimeProfileId': 'sha256:' + identity['profileDigest'],
        'copyRuntimeRoot': stage_name(run_id) + '/runtime',
    }


def stage_name(run_id):
    return 'avbd-release-test-' + run_id


def native_path(value):
    require(isinstance(value, str) and value, 'missing native execution path')
    path = PureWindowsPath(value) if '\\' in value or re.match(r'^[A-Za-z]:', value) else PurePosixPath(value)
    require(path.is_absolute() and '..' not in path.parts, 'invalid native execution path')
    return path


def inspect_checks(checks, run_id, files):
    require(checks['runId'] == run_id, 'execution checks Run ID differs')
    stage = native_path(checks['stagePath'])
    require(stage.name == stage_name(run_id), 'owned scratch path differs')
    snapshots = [checks.get(key) for key in ('copyBefore', 'copyAfter', 'formalBefore', 'formalAfter')]
    for snapshot in snapshots:
        if snapshot is not None:
            require(isinstance(snapshot, dict), 'invalid Runtime filesystem observation')
            for name, digest in snapshot.items():
                require(relative(name).parts[0] == 'runtime' and DIGEST.fullmatch(digest),
                        'invalid observed Runtime hash')
    unchanged = False if any(v is not None and v != files for v in snapshots) else (
        None if any(v is None for v in snapshots) else True)
    created = checks.get('scratchPresentBeforeCleanup')
    remaining = checks.get('scratchPresentAfterCleanup')
    require(all(flag is None or type(flag) is bool for flag in (created, remaining)),
            'invalid scratch filesystem observation')
    cleaned = False if remaining is True else True if created is True and remaining is False else None
    return stage, unchanged, cleaned


def check_times(start, finish):
    first, last = (datetime.fromisoformat(value) for value in (start, finish))
    require(first.utcoffset() is not None and last.utcoffset() is not None and first <= last,
            'invalid execution time interval')
    return first, last


def normalize_case(case, allowed_blockers, allowed_na):
    status = case.get('result', 'PASS' if case.get('passed') is True else 'FAIL')
    require(status in STATUSES and type(case.get('passed')) is bool
            and case['passed'] == (status == 'PASS'), 'inconsistent individual test status')
    if status == 'BLOCKED':
        require(case['id'] in allowed_blockers, 'unclassified blocked case')
    if status == 'NOT_APPLICABLE':
        require(case['id'] in allowed_na and bool(case.get('reason')), 'unapproved NOT_APPLICABLE')
    return {'id': case['id'], 'status': status}


def runner_results(root, runner, stage, files, registry, start, finish):
    expected = distinct(registry['expectedCases'][runner], runner)
    invocation = read(root / (runner + '-invocation.json'))
    raw = read(root / (runner + '-identity.json'), canonical=False)
    raw_stdout = (root / (runner + '.stdout')).read_bytes()
    raw_stderr = (root / (runner + '.stderr')).read_bytes()
    allowed = set(registry['windowsHardlinkCases']) if runner == 'python' else set()
    if invocation is None:
        require(raw is None and not raw_stdout and not raw_stderr, 'evidence for an uninvoked runner')
        return {'name': runner, 'exitCode': None, 'cases': [
            {'id': test, 'status': 'NOT_TESTED'} for test in sorted(expected)], 'targets': []}

    require(invocation['name'] == runner and native_path(invocation['cwd']) == stage
            and invocation['stdout'] == runner + '.stdout' and invocation['stderr'] == runner + '.stderr',
            'runner invocation path or name differs')
    first, last = check_times(invocation['started'], invocation['finished'])
    require(start <= first <= last <= finish, 'runner invocation outside run interval')
    argv = invocation['argv']
    require(isinstance(argv, list) and len(argv) >= 3 and all(isinstance(arg, str) for arg in argv)
            and native_path(argv[-1]).parent == stage.parent
            and native_path(argv[-1]).name == runner + '-identity.json', 'runner output argv differs')
    expected_driver = registry['pythonRunner'] if runner == 'python' else registry['powershellDriver']
    require(sum(path_leaf(arg) == expected_driver for arg in argv) == 1, 'unregistered runner argv')
    if runner == 'python':
        require(native_path(argv[-2]) == stage / 'targets.json', 'Python Runtime reference differs')
    else:
        require(native_path(argv[-3]) == stage / 'runtime', 'PowerShell Runtime reference differs')
    code = invocation['exitCode']
    require(type(code) is int, 'invalid runner exit code')
    if raw is None:
        require(code not in (0, 2), 'missing successful runner identity')
        return {'name': runner, 'exitCode': code, 'cases': [
            {'id': test, 'status': 'NOT_TESTED'} for test in sorted(expected)], 'targets': []}

    ids = distinct([case['id'] for case in raw['cases']], runner)
    require(ids <= expected and type(raw['caseCount']) is int and raw['caseCount'] == len(ids),
            'runner case count or registered IDs differ')
    cases = [normalize_case(case, allowed, set(registry['notApplicableCases'])) for case in raw['cases']]
    cases.extend({'id': test, 'status': 'NOT_TESTED'} for test in expected - ids)
    statuses = {case['status'] for case in cases}
    blocked = {case['id'] for case in cases if case['status'] == 'BLOCKED'}
    if runner == 'python':
        require(blocked == set(raw.get('allowedEnvironmentBlockers', {}))
                and (not blocked or raw.get('hardlinkCapability', {}).get('winerror') == 5),
                'unclassified Python blocker evidence')
        if code in (0, 2):
            require(raw.get('plannedCount') == len(expected)
                    and not raw.get('errors') and not raw.get('failures')
                    and raw.get('skipped') == len(blocked), 'Python runner summary differs')
    gaps = statuses & {'BLOCKED', 'NOT_TESTED', 'UNKNOWN'}
    require((code not in (0, 2)) or ('FAIL' not in statuses and code == (2 if gaps else 0)),
            'runner result and exit code disagree')
    targets = []
    seen = set()
    for record in raw['targets']:
        name = record['profilePath']
        mode = record['mode']
        related = distinct(record['cases'], name)
        digest = record['sha256']
        require(name in files and isinstance(digest, str) and digest.lower() == files[name],
                f'observed Runtime hash differs: {name}')
        expected_path = stage.joinpath(*relative(name).parts)
        require(native_path(record['path']) == expected_path, f'wrong Runtime origin: {name}')
        require(mode in {'DIRECT', 'EXTRACT'} and related and related <= ids and (name, mode) not in seen,
                f'unbound or duplicate execution record: {name}')
        seen.add((name, mode))
        targets.append({'profilePath': name, 'sha256': files[name], 'mode': mode, 'cases': sorted(related)})
    return {'name': runner, 'exitCode': code, 'cases': sorted(cases, key=lambda case: case['id']),
            'targets': sorted(targets, key=lambda target: (target['profilePath'], target['mode']))}


def path_leaf(value):
    return PureWindowsPath(value).name if '\\' in value else PurePosixPath(value).name


def critical_rows(rows, runs):
    statuses = {case['id']: case['status'] for run in runs for case in run['cases']}
    targets = {}
    for run in runs:
        for item in run['targets']:
            targets.setdefault(item['profilePath'], []).append(item)
    result = []
    for row in rows:
        name = row['ReleasePath']
        observed = targets.pop(name, [])
        expected = set(row['TestIDs'].split(';')) if row['TestIDs'] else set()
        witnessed = {test for item in observed for test in item['cases']}
        require(witnessed <= expected, f'live targets contain unregistered case associations: {name}')
        passes = {test for test in expected if statuses[test] == 'PASS'}
        direct = {test for item in observed if item['mode'] == 'DIRECT' for test in item['cases']}
        if passes:
            require(passes <= witnessed, f'passed tests lack Runtime origin: {name}')
            require((row['EvidenceType'] == 'DIRECT_RELEASE_TESTED') == bool(direct & passes),
                    f'live evidence strength differs: {name}')
        if row['RiskLevel'] not in {'P0', 'P1'}:
            continue
        states = {statuses[test] for test in expected}
        coverage = row['CriticalBehaviorStatus']
        if 'FAIL' in states:
            status = 'FAIL'
        elif 'BLOCKED' in states or coverage == 'BLOCKED':
            status = 'BLOCKED'
        elif 'UNKNOWN' in states:
            status = 'UNKNOWN'
        elif not passes or 'NOT_TESTED' in states or coverage == 'NOT_TESTED':
            status = 'NOT_TESTED'
        elif coverage == 'PASS' and passes == expected and direct >= expected:
            status = 'PASS'
        else:
            status = 'PARTIAL'
        result.append({'profilePath': name, 'riskLevel': row['RiskLevel'], 'status': status,
                       'testIDs': sorted(expected), 'directPassedTestIDs': sorted(direct & passes)})
    require(not targets, 'observed target is absent from mapping')
    return result


def aggregate(root, stream):
    return b''.join(f'[{runner}]\n'.encode('ascii') + (root / f'{runner}.{stream}').read_bytes() + b'\n'
                    for runner in RUNNERS)


def derive(root, run_id, identity, files, registry, registry_sha, started, finished):
    start, finish = check_times(started, finished)
    rows = mapping_rows(root / MAPPING, files, registry)
    checks = read(root / CHECKS)
    stage, unchanged, cleaned = inspect_checks(checks, run_id, files)
    runs = [runner_results(root, runner, stage, files, registry, start, finish) for runner in RUNNERS]
    all_cases = [case for runner in runs for case in runner['cases']]
    distinct([case['id'] for case in all_cases], 'all runners')
    counts = {label: sum(case['status'] == state for case in all_cases) for state, label in STATUSES.items()}
    critical = critical_rows(rows, runs)
    infra = checks.get('infrastructure', [])
    require(isinstance(infra, list) and all(item.get('status') in {'BLOCKED', 'FAIL'}
            and isinstance(item.get('reason'), str) and item['reason'] for item in infra),
            'invalid infrastructure findings')
    failed = (counts['FailedTests'] or any(run['exitCode'] not in (None, 0, 2) for run in runs)
              or unchanged is False or cleaned is False or any(item['status'] == 'FAIL' for item in infra))
    blocked = any(item['status'] == 'BLOCKED' for item in infra)
    incomplete = (any(counts[key] for key in ('BlockedTests', 'NotTestedTests', 'UnknownTests'))
                  or any(row['status'] != 'PASS' for row in critical)
                  or unchanged is not True or cleaned is not True
                  or any(run['exitCode'] is None for run in runs))
    status, code = ('FAIL', 1) if failed else ('BLOCKED', 2) if blocked else (
        ('PARTIAL', 2) if incomplete else ('PASS', 0))
    results = {'schemaVersion': FORMAT, 'runId': run_id, 'runners': runs}
    report = {
        'schemaVersion': FORMAT, 'runId': run_id, 'gateVersion': FORMAT,
        'gateSourceSha256': registry['harnessFiles']['release_runtime_gate.py'],
        'registrySha256': registry_sha, 'mappingFileSha256': file_sha(root / MAPPING),
        'runtimeProfileId': 'sha256:' + identity['profileDigest'],
        'runtimeProfileManifestSha256': file_sha(root / PROFILE),
        'testResultSha256': hashlib.sha256(json_bytes(results)).hexdigest(),
        'checksSha256': file_sha(root / CHECKS), 'started': started, 'finished': finished,
        'status': status, 'exitCode': code, 'copyAndFormalProfileUnchanged': unchanged,
        'ownedScratchCleaned': cleaned, 'TotalTests': len(all_cases), **counts,
        'BlockedTestIDs': sorted(case['id'] for case in all_cases if case['status'] == 'BLOCKED'),
        'CriticalBehaviorStatus': critical, 'identity': identity, 'infrastructure': infra,
    }
    return results, report


def seal(root, run_id, identity, files, registry, registry_sha, started, finished):
    save(root / PROFILE, runtime_snapshot(run_id, identity, files))
    for stream in ('stdout', 'stderr'):
        (root / (stream + '.log')).write_bytes(aggregate(root, stream))
    results, report = derive(root, run_id, identity, files, registry, registry_sha, started, finished)
    save(root / RESULTS, results)
    save(root / REPORT, report)
    save(root / MANIFEST, {
        'schemaVersion': FORMAT, 'runId': run_id, 'started': started, 'finished': finished,
        'files': {name: file_sha(root / name) for name in sorted(FILES)},
    })
    anchor = file_sha(root / MANIFEST)
    (root / SUMS).write_bytes(f'{anchor}  {MANIFEST}\n'.encode('ascii'))
    return anchor


def check_archived(root, identity, files, registry_sha, registry, expected_anchor):
    """Reject structural or semantic contradictions and return the verified report."""
    require(isinstance(expected_anchor, str) and DIGEST.fullmatch(expected_anchor),
            'independent evidence manifest SHA-256 is required')
    root = root.absolute()
    require(root.is_dir() and root.resolve() == root and no_reparse(root), 'invalid evidence root')
    for path in root.iterdir():
        require(no_reparse(path) and path.is_file() and path.stat().st_nlink == 1,
                f'unsafe or unregistered evidence entry: {path.name}')
    require({path.name for path in root.iterdir()} == FILES | {MANIFEST, SUMS},
            'missing or unregistered evidence file')
    manifest = read(root / MANIFEST)
    require(manifest.get('schemaVersion') == FORMAT and RUN_ID.fullmatch(manifest['runId']),
            'unsupported evidence format or Run ID')
    for name in manifest['files']:
        relative(name)
    require(set(manifest['files']) == FILES, 'missing or unregistered manifest path')
    require(file_sha(root / MANIFEST) == expected_anchor, 'evidence manifest differs from independent SHA-256')
    require((root / SUMS).read_bytes() == f'{expected_anchor}  {MANIFEST}\n'.encode('ascii'),
            'outer evidence checksum differs')
    for name in sorted(FILES):
        require(file_sha(root / name) == manifest['files'][name], f'evidence file SHA-256 differs: {name}')
    run_id = manifest['runId']
    require(json_bytes(read(root / PROFILE)) == json_bytes(runtime_snapshot(run_id, identity, files)),
            'archived Runtime Profile identity, files or Run ID differs')
    for stream in ('stdout', 'stderr'):
        require((root / (stream + '.log')).read_bytes() == aggregate(root, stream),
                f'{stream} aggregate differs from raw runner output')
    results, report = derive(root, run_id, identity, files, registry, registry_sha,
                             manifest['started'], manifest['finished'])
    require(json_bytes(read(root / RESULTS)) == json_bytes(results),
            'archived test results differ from raw execution or Run ID')
    recorded = read(root / REPORT)
    for field in report:
        require(field in recorded and json_bytes(recorded[field]) == json_bytes(report[field]),
                f'report differs from bound evidence: {field}')
    require(set(recorded) == set(report), 'unregistered report field')
    return report
