"""Isolated gate rejection checks."""
import sys
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from release_runtime_gate import file_sha, verify_copy, verify_target, verify_registration, verify_mapping, verify_report_identity

class GateContract(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()/'runtime'
        self.root.mkdir()
        self.one=self.root/'one.py'
        self.one.write_bytes(b'# text fixture')
        self.hash=file_sha(self.one)
        self.entries={'runtime/one.py':self.hash}

    def test_copy_blocks_mutations_and_extra_files(self):
        verify_copy(self.root,self.entries)
        extra=self.root/'extra.py'
        extra.touch()
        with self.assertRaisesRegex(ValueError,'extra.py'):
            verify_copy(self.root,self.entries)
        extra.unlink()
        self.one.write_bytes(b'drift')
        with self.assertRaisesRegex(ValueError,'one.py'):
            verify_copy(self.root,self.entries)

    def test_exact_bytes_do_not_make_the_wrong_origin_acceptable(self):
        target={'profilePath':'runtime/one.py','path':str(self.one),'sha256':self.hash}
        verify_target(self.root,self.entries,target)
        foreign=self.root.parent/'one.py'
        foreign.write_bytes(self.one.read_bytes())
        for path in ('',str(foreign)):
            with self.subTest(path=path),self.assertRaisesRegex(ValueError,'origin'):
                verify_target(self.root,self.entries,{**target,'path':path})
        with self.assertRaisesRegex(ValueError,'unregistered'):
            verify_target(self.root,self.entries,{**target,'profilePath':'runtime/wrong.py'})

    def test_registry_pins_names_and_bytes(self):
        verify_registration(self.root,{'one.py':self.hash},{'one.py'})
        for requested in ({'missing.py'},set()):
            with self.assertRaisesRegex(ValueError,'unregistered'):
                verify_registration(self.root,{'one.py':self.hash},requested)
        self.one.write_bytes(b'drift')
        with self.assertRaisesRegex(ValueError,'hash'):
            verify_registration(self.root,{'one.py':self.hash},{'one.py'})

    def test_mapping_requires_every_path_and_digest(self):
        row={'ReleasePath':'runtime/one.py','ReleaseSHA256':self.hash,'EvidenceType':'STATIC_CHECK_ONLY',
             'TestResult':'NOT_TESTED','ActualTestTarget':''}
        verify_mapping([row],self.entries)
        for rows in ([],[row,row],[{**row,'ReleaseSHA256':'invalid'}]):
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                verify_mapping(rows,self.entries)

    def test_mapping_cannot_claim_direct_for_an_engineering_path(self):
        row={'ReleasePath':'runtime/one.py','ReleaseSHA256':self.hash,'EvidenceType':'DIRECT_RELEASE_TESTED',
             'TestResult':'PASS','ActualTestTarget':str(self.root.parent/'source/runtime/one.py')}
        with self.assertRaisesRegex(ValueError,'mapping does not identify a Profile copy'):
            verify_mapping([row],self.entries)

    def test_report_bound_to_all_release_identity_fields(self):
        identity={k:'fixture' for k in ('buildId','sourceDigest','payloadDigest','scopeSha256','manifestSha256')}
        verify_report_identity(identity,dict(identity))
        for key in identity:
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,key):
                verify_report_identity(identity,{**identity,key:'other'})

if __name__=='__main__':
    unittest.main(verbosity=2)
