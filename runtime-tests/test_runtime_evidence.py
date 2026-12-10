"""Archive integrity regressions using temporary, synthetic runners and Runtime files."""
import contextlib
import csv
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import uuid

import release_runtime_gate as gate
import runtime_evidence as evidence

P0 = 'runtime/p0.py'
P1 = 'runtime/p1.ps1'
BLOCKERS = ['link-a', 'link-b', 'link-c']
START = '2026-12-08T00:00:00+00:00'
FINISH = '2026-12-08T00:01:00+00:00'


class BundleContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='avbd-c03-fixture-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.formal = self.base / 'runtime'
        self.formal.mkdir()
        (self.formal / 'p0.py').write_bytes(b'# synthetic Python Runtime\n')
        (self.formal / 'p1.ps1').write_bytes(b'# synthetic PowerShell Runtime\n')
        self.root = self.base / 'fixture-evidence'
        self.root.mkdir()
        self.context = self.base / 'fixture-registry'
        self.context.mkdir()
        self.files = gate.scan_runtime(self.formal)
        self.identity = {'version': 'SYNTHETIC', 'buildId': 'VALIDATOR_FIXTURE',
                         'profileDigest': evidence.profile_id(self.files)}
        self.run_id = uuid.uuid4().hex
        self.stage = self.root / evidence.stage_name(self.run_id)
        self.registry = {
            'schemaVersion': evidence.FORMAT,
            'expectedCases': {'python': ['core', 'optional', *BLOCKERS], 'powershell': ['shell']},
            'notApplicableCases': ['optional'], 'windowsHardlinkCases': BLOCKERS,
            'pythonRunner': 'python-fixture.py', 'powershellDriver': 'powershell-fixture.ps1',
            'harnessFiles': {'release_runtime_gate.py': evidence.file_sha(Path(gate.__file__))},
        }
        self.make_mapping()
        self.registry['reviewedMappingSha256'] = evidence.file_sha(self.root / evidence.MAPPING)
        registry_path = self.context / 'registry.json'
        evidence.save(registry_path, self.registry)
        self.registry_sha = evidence.file_sha(registry_path)
        (self.context / 'registry.sha256').write_text(self.registry_sha, encoding='ascii')

    def make_mapping(self):
        with (self.root / evidence.MAPPING).open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, evidence.COLUMNS, lineterminator='\n')
            writer.writeheader()
            for name, risk, ids in ((P0, 'P0', ['core', *BLOCKERS]), (P1, 'P1', ['shell'])):
                writer.writerow({'ReleasePath': name, 'ReleaseSHA256': self.files[name], 'RiskLevel': risk,
                                 'TestIDs': ';'.join(ids), 'EvidenceType': 'DIRECT_RELEASE_TESTED',
                                 'TestResult': 'PASS', 'CriticalBehaviorStatus': 'PASS'})

    def make_bundle(self, blocker=False, skip=False, failed=False, not_applicable=False):
        checks = {'runId': self.run_id, 'stagePath': str(self.stage), 'infrastructure': [],
                  'scratchPresentBeforeCleanup': True, 'scratchPresentAfterCleanup': False}
        checks.update({name: self.files for name in ('copyBefore', 'copyAfter', 'formalBefore', 'formalAfter')})
        evidence.save(self.root / evidence.CHECKS, checks)
        self.write_runner('python', blocker, skip, failed, not_applicable)
        self.write_runner('powershell')
        return self.seal()

    def write_runner(self, runner, blocker=False, skip=False, failed=False, not_applicable=False):
        name = P0 if runner == 'python' else P1
        cases = []
        for test in self.registry['expectedCases'][runner]:
            if skip and test == 'optional':
                continue
            state = ('BLOCKED' if blocker and test in BLOCKERS else 'FAIL' if failed and test == 'core'
                     else 'NOT_APPLICABLE' if not_applicable and test == 'optional' else 'PASS')
            cases.append({'id': test, 'passed': state == 'PASS', 'result': state, 'reason': 'fixture'})
        raw = {'caseCount': len(cases), 'cases': cases, 'targets': [{
            'profilePath': name, 'path': str(self.stage / name),
            'sha256': self.files[name].upper() if runner == 'powershell' else self.files[name],
            'mode': 'DIRECT', 'cases': [case['id'] for case in cases if case['id'] != 'optional'],
        }]}
        code = 1 if failed else 2 if blocker or skip else 0
        if runner == 'python':
            raw.update(plannedCount=len(self.registry['expectedCases'][runner]), errors=0,
                       failures=int(failed), skipped=len(BLOCKERS) if blocker else 0,
                       allowedEnvironmentBlockers={test: 'fixture' for test in BLOCKERS} if blocker else {},
                       hardlinkCapability={'winerror': 5} if blocker else {})
        identity = self.root / (runner + '-identity.json')
        evidence.save(identity, raw)
        driver = self.registry['pythonRunner' if runner == 'python' else 'powershellDriver']
        args = ([str(self.stage / 'targets.json')] if runner == 'python'
                else [str(self.stage / 'runtime'), '-IdentityLog'])
        invocation = {'name': runner, 'argv': ['synthetic', str(self.base / driver), *args, str(identity)],
                      'cwd': str(self.stage), 'started': START, 'finished': FINISH, 'exitCode': code,
                      'stdout': runner + '.stdout', 'stderr': runner + '.stderr'}
        evidence.save(self.root / (runner + '-invocation.json'), invocation)
        for stream in ('stdout', 'stderr'):
            (self.root / f'{runner}.{stream}').write_bytes(f'fixture {runner} {stream}\n'.encode())

    def seal(self):
        return evidence.seal(self.root, self.run_id, self.identity, self.files, self.registry,
                             self.registry_sha, START, FINISH)

    def read(self, name):
        return evidence.read(self.root / name)

    def mutate_json(self, name, **mutations):
        evidence.save(self.root / name, {**self.read(name), **mutations})

    def anchor_after_tamper(self, *names):
        manifest = self.read(evidence.MANIFEST)
        for name in names:
            manifest['files'][name] = evidence.file_sha(self.root / name)
        evidence.save(self.root / evidence.MANIFEST, manifest)
        anchor = evidence.file_sha(self.root / evidence.MANIFEST)
        (self.root / evidence.SUMS).write_bytes(f'{anchor}  {evidence.MANIFEST}\n'.encode())
        return anchor

    def verify(self, anchor):
        return gate.check_archived(self.root, self.identity, self.files, self.registry_sha, self.registry, anchor)

    def run_cli(self, anchor):
        args = ['gate', '--release-manifest', str(self.base / 'fixture-manifest.json'),
                '--check-report', str(self.root), '--evidence-sha256', anchor]
        output = io.StringIO()
        with patch.object(sys, 'argv', args), patch.object(gate, 'HERE', self.context), \
                patch.object(gate, 'inspect_release', return_value=(self.identity, self.files)), \
                patch.object(gate, 'check_catalog'), contextlib.redirect_stderr(output):
            code = gate.main()
        return code, output.getvalue()

    def reject(self, anchor, reason):
        with self.assertRaisesRegex(ValueError, reason):
            self.verify(anchor)
        code, stderr = self.run_cli(anchor)
        self.assertEqual(code, 1)
        self.assertRegex(stderr, reason)
        print(f'{self._testMethodName} actual exit={code}: {stderr.strip()}', file=sys.stderr)

    def test_N01_pass_with_exit_2_and_three_blockers(self):
        self.make_bundle(blocker=True)
        self.assertEqual(self.read(evidence.REPORT)['BlockedTests'], 3)
        self.mutate_json(evidence.REPORT, status='PASS')
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'status')

    def test_N02_p0_downgrade(self):
        old_anchor = self.make_bundle()
        path = self.root / evidence.MAPPING
        path.write_bytes(path.read_bytes().replace(b',P0,', b',P3,', 1))
        self.reject(old_anchor, 'SHA-256 differs: runtime-mapping')
        self.reject(self.anchor_after_tamper(evidence.MAPPING), 'reviewed risk')

    def test_N03_single_mapping_byte(self):
        anchor = self.make_bundle()
        path = self.root / evidence.MAPPING
        path.write_bytes(path.read_bytes() + b' ')
        self.reject(anchor, 'SHA-256 differs: runtime-mapping')

    def test_N04_blocked_ids_removed(self):
        self.make_bundle(blocker=True)
        self.mutate_json(evidence.REPORT, BlockedTestIDs=BLOCKERS[1:])
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'BlockedTestIDs')

    def test_N05_fake_passed_count(self):
        self.make_bundle()
        self.mutate_json(evidence.REPORT, PassedTests=100)
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'PassedTests')

    def test_N06_required_copy_fact_missing(self):
        self.make_bundle()
        report = self.read(evidence.REPORT)
        del report['copyAndFormalProfileUnchanged']
        evidence.save(self.root / evidence.REPORT, report)
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'copyAndFormalProfileUnchanged')
        checks = self.read(evidence.CHECKS)
        del checks['copyAfter']
        evidence.save(self.root / evidence.CHECKS, checks)
        report = self.verify(self.seal())
        self.assertIsNone(report['copyAndFormalProfileUnchanged'])
        self.assertEqual((report['status'], report['exitCode']), ('PARTIAL', 2))

    def test_N07_false_scratch_fact(self):
        self.make_bundle()
        self.mutate_json(evidence.REPORT, ownedScratchCleaned=False)
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'ownedScratchCleaned')
        self.mutate_json(evidence.CHECKS, scratchPresentAfterCleanup=True)
        report = self.verify(self.seal())
        self.assertFalse(report['ownedScratchCleaned'])
        self.assertEqual((report['status'], report['exitCode']), ('FAIL', 1))

    def test_N08_partial_to_pass_even_with_exit_rewritten(self):
        self.make_bundle(skip=True)
        self.mutate_json(evidence.REPORT, status='PASS', exitCode=0)
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'status')

    def test_N09_execution_path_points_to_historical_candidate(self):
        self.make_bundle()
        path = 'python-identity.json'
        raw = self.read(path)
        raw['targets'][0]['path'] = str(self.base / '04C-candidate' / P0)
        evidence.save(self.root / path, raw)
        self.reject(self.anchor_after_tamper(path), 'wrong Runtime origin')

    def test_N10_duplicate_test_id_in_mapping(self):
        self.make_bundle()
        path = self.root / evidence.MAPPING
        path.write_bytes(path.read_bytes().replace(b',core;link-a;', b',core;core;link-a;', 1))
        self.reject(self.anchor_after_tamper(evidence.MAPPING), 'duplicate Test ID')

    def test_N11_path_traversal(self):
        self.make_bundle()
        manifest = self.read(evidence.MANIFEST)
        manifest['files']['../outside.json'] = manifest['files'].pop(evidence.CHECKS)
        evidence.save(self.root / evidence.MANIFEST, manifest)
        self.reject(self.anchor_after_tamper(), 'unsafe evidence path')

    def test_N12_raw_stdout_and_stderr_change(self):
        anchor = self.make_bundle()
        for name in ('python.stdout', 'powershell.stderr', 'stdout.log', 'stderr.log'):
            with self.subTest(name=name):
                path = self.root / name
                baseline = path.read_bytes()
                path.write_bytes(baseline + b'tampered')
                self.reject(anchor, f'SHA-256 differs: {name}')
                path.write_bytes(baseline)

    def test_profile_gate_source_results_and_run_id_mismatches(self):
        mutations = {
            evidence.PROFILE: {'identity': {'version': 'unregistered'}},
            evidence.RESULTS: {'runId': '0' * 32},
            evidence.REPORT: {'gateSourceSha256': '0' * 64},
            evidence.CHECKS: {'runId': '0' * 32},
        }
        for name, fields in mutations.items():
            with self.subTest(name=name):
                self.make_bundle()
                self.mutate_json(name, **fields)
                self.reject(self.anchor_after_tamper(name), 'differ')

    def test_independent_anchor_rejects_resealed_bundle(self):
        trusted = self.make_bundle()
        self.mutate_json(evidence.CHECKS, scratchPresentAfterCleanup=True)
        resealed = self.seal()
        self.assertNotEqual(resealed, trusted)
        self.reject(trusted, 'independent SHA-256')

    def test_missing_and_unregistered_files(self):
        anchor = self.make_bundle()
        path = self.root / 'stdout.log'
        data = path.read_bytes()
        path.unlink()
        self.reject(anchor, 'missing or unregistered')
        path.write_bytes(data)
        (self.root / 'extra.txt').touch()
        self.reject(anchor, 'missing or unregistered')

    def test_hard_link_archive_entry(self):
        anchor = self.make_bundle()
        outside = self.base / 'outside.log'
        path = self.root / 'stdout.log'
        outside.write_bytes(path.read_bytes())
        data = path.read_bytes()
        path.unlink()
        try:
            os.link(outside, path)
        except PermissionError:
            path.write_bytes(data)
            real_stat = Path.stat

            def reported_stat(candidate, *args, **kwargs):
                result = real_stat(candidate, *args, **kwargs)
                if candidate == path:
                    return SimpleNamespace(st_nlink=2, st_mode=result.st_mode,
                                           st_file_attributes=getattr(result, "st_file_attributes", 0))
                return result

            print('WinError 5 creating a physical hardlink; testing archive policy with a simulated st_nlink=2.',
                  file=sys.stderr)
            with patch.object(Path, 'stat', reported_stat):
                self.reject(anchor, 'unsafe or unregistered evidence entry')
        else:
            self.reject(anchor, 'unsafe or unregistered evidence entry')

    def test_positive_states_and_consistent_exit_codes(self):
        cases = (
            ({}, ('PASS', 0, 6, 0, 0, 0, 0)),
            ({'not_applicable': True}, ('PASS', 0, 5, 0, 0, 0, 1)),
            ({'blocker': True}, ('PARTIAL', 2, 3, 0, 3, 0, 0)),
            ({'skip': True}, ('PARTIAL', 2, 5, 0, 0, 1, 0)),
            ({'failed': True}, ('FAIL', 1, 5, 1, 0, 0, 0)),
        )
        for config, expected in cases:
            with self.subTest(config=config):
                anchor = self.make_bundle(**config)
                report = self.verify(anchor)
                fields = ('status', 'exitCode', 'PassedTests', 'FailedTests',
                          'BlockedTests', 'NotTestedTests', 'NotApplicableTests')
                self.assertEqual(tuple(report[key] for key in fields), expected)
                self.assertEqual(report['TotalTests'], 6)
                self.assertEqual(self.run_cli(anchor)[0], expected[1])
                print(f'fixture state {config}: {expected}', file=sys.stderr)

    def test_critical_indirect_is_not_direct_or_complete(self):
        self.make_bundle()
        name = 'python-identity.json'
        raw = self.read(name)
        raw['targets'][0]['mode'] = 'EXTRACT'
        evidence.save(self.root / name, raw)
        self.reject(self.anchor_after_tamper(name), 'evidence strength differs')
        self.make_bundle(blocker=True)
        report = self.read(evidence.REPORT)
        rows = report['CriticalBehaviorStatus']
        self.assertEqual(rows[0]['status'], 'BLOCKED')
        rows[0]['status'] = 'PASS'
        evidence.save(self.root / evidence.REPORT, report)
        self.reject(self.anchor_after_tamper(evidence.REPORT), 'CriticalBehaviorStatus')

    def test_missing_shell_is_blocked_with_unknown_scratch(self):
        with patch.object(gate, 'RUNTIME', self.formal), patch.object(gate.shutil, 'which', return_value=None):
            gate.execute(self.root, self.run_id, self.registry, self.files)
        report = self.verify(self.seal())
        self.assertEqual((report['status'], report['exitCode']), ('BLOCKED', 2))
        self.assertIsNone(report['ownedScratchCleaned'])
        self.assertIsNone(report['copyAndFormalProfileUnchanged'])
        self.assertEqual(report['NotTestedTests'], 6)
        self.assertEqual(self.run_cli(evidence.file_sha(self.root / evidence.MANIFEST))[0], 2)
        print('fixture unavailable PowerShell: BLOCKED / 2 with unknown scratch', file=sys.stderr)

    def test_frozen_mapping_prior_to_execution_and_real_cleanup(self):
        live_map = self.context / 'Runtime-Test-Mapping.csv'
        frozen = (self.root / evidence.MAPPING).read_bytes()
        live_map.write_bytes(frozen)
        shutil.rmtree(self.root)
        args = ['gate', '--release-manifest', str(self.base / 'fixture-manifest.json'),
                '--report-dir', str(self.root)]

        def stage_tests(stage, registry, files):
            self.stage = stage
            shutil.copytree(self.formal, stage / 'runtime')
            self.assertEqual((self.root / evidence.MAPPING).read_bytes(), frozen)
            live_map.write_bytes(b'changed after launch')
            return []

        def runner(argv, **kwargs):
            self.assertEqual(kwargs['cwd'], self.stage)
            name = Path(argv[-1]).name.split('-')[0]
            self.write_runner(name)
            self.assertEqual((self.root / evidence.MAPPING).read_bytes(), frozen)
            return subprocess.CompletedProcess(argv, 0, b'controlled fixture\n', b'')

        with patch.object(sys, 'argv', args), patch.object(gate, 'DELIVERIES', self.base), \
                patch.object(gate, 'HERE', self.context), patch.object(gate, 'RUNTIME', self.formal), \
                patch.object(gate, 'inspect_release', return_value=(self.identity, self.files)), \
                patch.object(gate, 'check_catalog'), patch.object(gate, 'stage_tests', side_effect=stage_tests), \
                patch.object(gate.subprocess, 'run', side_effect=runner):
            self.assertEqual(gate.main(), 0)
        self.assertFalse(self.stage.exists())
        anchor = evidence.file_sha(self.root / evidence.MANIFEST)
        report = self.verify(anchor)
        self.assertEqual(report['runId'], self.stage.name.removeprefix('avbd-release-test-'))
        self.assertEqual(report['mappingFileSha256'], hashlib.sha256(frozen).hexdigest())
        self.assertTrue(report['copyAndFormalProfileUnchanged'])
        self.assertTrue(report['ownedScratchCleaned'])
        self.assertEqual(report['status'], 'PASS')


if __name__ == '__main__':
    unittest.main(verbosity=2)
