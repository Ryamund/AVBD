import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from manual_recovery import MissingAdjacentFile, verify_pieces, register, new_members
from manual_intake import local_receipts


class ManualRecovery(unittest.TestCase):
    def test_cross_file_corruption_and_missing_neighbor(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            files=[dict(path="a.txt",size=2),dict(path="film.mp4",size=5),dict(path="b.txt",size=2)]
            for f,b in zip(files,(b"12",b"abcde",b"78")):(p/f["path"]).write_bytes(b)
            total=b"12abcde78"
            info={b"piece length":4,b"pieces":b"".join(hashlib.sha1(total[i:i+4]).digest() for i in range(0,len(total),4))}
            self.assertEqual(verify_pieces(p/"film.mp4",1,files,info),hashlib.sha256(b"abcde").hexdigest())
            (p/"film.mp4").write_bytes(b"wrong")
            with self.assertRaises(ValueError):verify_pieces(p/"film.mp4",1,files,info)
            (p/"a.txt").unlink()
            with self.assertRaises(MissingAdjacentFile):verify_pieces(p/"film.mp4",1,files,info)

    def test_bound_receipt_is_idempotent_and_rejects_untrusted_bytes(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); library=root/"Library"; completed=root/"Completed"
            library.mkdir();completed.mkdir();p=root/"film.mp4";p.write_bytes(b"whole")
            cfg=dict(completedRoot=str(completed),state=str(root),libraryRoot=str(library))
            h="1"*40;sha=hashlib.sha256(b"whole").hexdigest()
            ctx=dict(seed=None,files=[dict(path="film.mp4",size=5)],records=[])
            with self.assertRaises(ValueError):register(cfg,ctx,"th",h,h,p,"2"*64)
            first,_=register(cfg,ctx,"th",h,h,p,sha)
            second,_=register(cfg,ctx,"th",h,h,p,sha)
            self.assertEqual(first,second)
            self.assertEqual(first[0]["key"],h+"-0")
            self.assertEqual(first[0]["hash"],h)
            self.assertTrue(p.samefile(first[0]["source"]))
            self.assertEqual(len(list(local_receipts(root,completed))),1)
            os.link(p,library/p.name)
            self.assertEqual(new_members(cfg,first),[])
            self.assertFalse(register(cfg,ctx,"th",h,h,p,sha)[0])
