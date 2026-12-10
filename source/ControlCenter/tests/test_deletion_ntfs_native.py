"""NTFS acceptance using only owned .asset text and a headless handle holder."""
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import platform
import queue
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
import deletion_ntfs as ntfs


def temp_parent():
    if os.environ.get('AVBD_QUALITY_GATE') == 'safe':
        parent = ntfs.safe(Path(os.environ['TEMP']))
        expected = parent.name.startswith('avbd-quality-json-') and parent.parent.name.lower() == 'temp'
        expected = expected and str(parent) == os.environ.get('TMP') == os.environ.get('TMPDIR')
    else:
        parent = ntfs.safe(Path(os.environ['LOCALAPPDATA']) / 'Temp')
        expected = parent.name.lower() == 'temp'
    if not expected or not parent.is_dir():
        raise ValueError('A verified local Windows temporary directory is required')
    # Windows may give QualityGate a DOS 8.3 path for its temporary root.
    # Use the long path so the frozen NTFS code can compare it to the handle.
    return ntfs.safe(parent.resolve(strict=True))


def volume(path):
    c, w = ctypes, ntfs.w
    root, fs = c.create_unicode_buffer(32768), c.create_unicode_buffer(256)
    serial = w.DWORD()
    get_root = ntfs.bind('GetVolumePathNameW', w.BOOL, w.LPCWSTR, w.LPWSTR, w.DWORD)
    get_volume = ntfs.bind('GetVolumeInformationW', w.BOOL, w.LPCWSTR, w.LPWSTR, w.DWORD,
                           c.POINTER(w.DWORD), c.POINTER(w.DWORD), c.POINTER(w.DWORD), w.LPWSTR, w.DWORD)
    if not get_root(str(path), root, len(root)) or not get_volume(
            root.value, None, 0, c.byref(serial), None, None, fs, len(fs)):
        raise c.WinError(c.get_last_error())
    if fs.value != 'NTFS':
        raise ValueError('The temporary filesystem is not NTFS')
    return {'root': root.value, 'filesystem': fs.value, 'serial': f'{serial.value:08x}'}


def hold(path):
    path = ntfs.safe(path)
    if path.suffix != '.asset' or path.parent.parent != temp_parent() or not path.parent.name.startswith('avbd-d1-ntfs-'):
        raise ValueError('The holder accepts only this test’s temporary text fixture')
    handle = ntfs.open_file(str(path), 0x80000000, 7, None, 3, 0, None)
    if handle == ntfs.w.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        print(os.getpid(), flush=True)
        sys.stdin.read(1)
    finally:
        ntfs.close(handle)


@contextmanager
def holder(path):
    proc = subprocess.Popen([sys.executable, '-B', __file__, '--hold', str(path)], text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    ready = queue.Queue()
    threading.Thread(target=lambda: ready.put(proc.stdout.readline()), daemon=True).start()
    try:
        if int(ready.get(timeout=10).strip()) != proc.pid:
            raise RuntimeError('Unexpected process held the fixture')
        yield proc
    finally:
        proc.stdin.close()
        result = proc.wait(timeout=10)
        detail = proc.stderr.read()
        proc.stderr.close()
        proc.stdout.close()
        if result != 0:
            raise RuntimeError(f'Holder failed normally with exit code {result}: {detail}')


class NativeNtfs(unittest.TestCase):
    def setUp(self):
        parent = temp_parent()
        self.evidence = dict(test=self._testMethodName, environment=platform.platform(),
                             python=platform.python_version(), volume=volume(parent))
        td = tempfile.TemporaryDirectory(prefix='avbd-d1-ntfs-', dir=parent)
        self.root = ntfs.safe(Path(td.name))
        self.addCleanup(self.finish, td)

    def finish(self, td):
        td.cleanup()
        removed = not self.root.exists()
        self.evidence.update(temporaryPath=str(self.root), temporaryDirectoryRemoved=removed)
        print(json.dumps(self.evidence, ensure_ascii=True), flush=True)
        self.assertTrue(removed)

    def fixture(self):
        path = self.root / 'target.asset'
        path.write_bytes(b'D1 owned NTFS text fixture')
        return path

    def test_A_single_link(self):
        target = self.fixture()
        proof = ntfs.snapshot(target)
        self.assertEqual(proof['links'], 1)
        released = ntfs.unlink(proof)
        self.assertFalse(target.exists())
        self.evidence.update(fileId=proof['fileId'], linksBefore=proof['links'], targetAbsent=True,
                             allocatedBytesReleased=released)

    def verify_links(self, count):
        target = self.fixture()
        survivors = [self.root / f'peer-{i}.asset' for i in range(count - 1)]
        expected = target.read_bytes()
        for p in survivors:
            os.link(target, p)
        proof = ntfs.snapshot(target)
        self.assertEqual(proof['links'], count)
        self.assertEqual(set(ntfs.names(target)), {str(target), *map(str, survivors)})
        for p in survivors:
            self.assertEqual(ntfs.inspect(p)['fileId'], proof['fileId'])
        self.assertEqual(ntfs.unlink(proof), 0)
        self.assertFalse(target.exists())
        post = [ntfs.inspect(p) for p in survivors]
        for p, identity in zip(survivors, post):
            self.assertEqual(p.read_bytes(), expected)
            self.assertEqual(identity['fileId'], proof['fileId'])
            self.assertEqual(identity['links'], count - 1)
        self.assertEqual(set(ntfs.names(survivors[0])), set(map(str, survivors)))
        self.evidence.update(fileId=proof['fileId'], linksBefore=count, targetAbsent=True,
                             survivors=[dict(fileId=i['fileId'], links=i['links']) for i in post])

    def test_B_double_links(self):
        self.verify_links(2)

    def test_C_external_handle_and_recovery(self):
        target = self.fixture()
        proof = ntfs.snapshot(target)
        observed = []
        with holder(target) as process:
            self.assertNotEqual(process.pid, os.getpid())
            with self.assertRaises(OSError) as caught:
                ntfs.unlink(proof)
            self.assertEqual(caught.exception.winerror, 32)
            self.assertEqual(ntfs.inspect(target)['fileId'], proof['fileId'])

            def release(details):
                observed.append(details)
                self.assertEqual(details['winerror'], 32)
                self.assertIn(process.pid, details['pids'])
                process.stdin.write('x')
                process.stdin.flush()
                self.assertEqual(process.wait(timeout=5), 0)

            ntfs.retry_sharing(str(target), lambda: ntfs.unlink(proof), release)
        self.assertFalse(target.exists())
        self.assertTrue(observed)
        self.evidence.update(fileId=proof['fileId'], holderPid=process.pid, holderExit=process.returncode,
                             runnerPid=os.getpid(), errors=observed, targetAbsent=True)

    def test_D_three_links(self):
        self.verify_links(3)

    def test_E_replacement_refused(self):
        target = self.fixture()
        proof = ntfs.snapshot(target)
        original = self.root / 'original.asset'
        target.rename(original)
        replacement = b'isolated replacement with a different identity'
        target.write_bytes(replacement)
        current = ntfs.inspect(target)
        self.assertNotEqual(current['fileId'], proof['fileId'])
        with self.assertRaisesRegex(ValueError, '文件身份已变化'):
            ntfs.unlink(proof)
        self.assertEqual(target.read_bytes(), replacement)
        self.assertEqual(ntfs.inspect(original)['fileId'], proof['fileId'])
        self.evidence.update(originalFileId=proof['fileId'], replacementFileId=current['fileId'],
                             replacementRetained=True)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--hold':
        hold(Path(sys.argv[2]))
    else:
        unittest.main()
