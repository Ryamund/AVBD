import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from prepare_jcre3_trial import prepare
from subtitle_quality import audit, timeline
from subtitle_translation import messages, translated
from subtitle_trial import encode_srt, read_srt, write_new
from subtitle_window_trial import drain, export


def cue(i,a,b,text):
    return dict(id=i,start=a,end=b,text=text)


class SubtitleRegression(unittest.TestCase):
    def test_long_candidate_not_reused(self):
        refs=[cue(1,0,1,"はい"),cue(2,2,3,"はい")]
        r=audit(refs,[cue(1,0,3,"はい")])
        self.assertEqual(r["strictHits"],0)
        self.assertEqual(sum(len(x["candidates"]) for x in r["lines"]),1)

    def test_perfect_split(self):
        ref=[cue(1,0,2,"本当です")]
        self.assertEqual(audit(ref,[cue(1,0,1,"本当"),cue(2,1,2,"です")])["strictHits"],1)

    def test_insertions_and_reference_omissions(self):
        ref=[cue(1,0,1,"来た")]
        outside=cue(2,2,3,"来た")
        report=audit(ref,[cue(1,0,1,"来た来た来た"),outside])
        self.assertEqual(report["strictHits"],0)
        self.assertEqual(report["unassignedForListening"],[outside])

    def test_uncertainty_is_traceable(self):
        r=audit([cue(1,1,2,"何")],[],[[1,3],[4,5]])
        self.assertEqual(r["lines"][0]["rejectedWindows"],[[1,3]])

    def test_srt_rounding_and_injection(self):
        for rows in ([cue(1,0,.0004,"あ")],[cue(1,0,1,"a\n\nb")],
                     [cue(1,0,1,"あ"),cue(1,1,2,"い")],[cue(1,0,2,"あ"),cue(2,1,3,"い")]):
            with self.assertRaises(ValueError): timeline(rows,3)

    def test_context_is_read_only(self):
        rows=[cue(2,1,2,"いいよ")]
        data=json.loads(messages(rows,[cue(1,0,1,"行く？")])[1]["content"])
        self.assertEqual(data["target"][0]["id"],2)
        self.assertEqual(data["before"][0]["id"],1)
        self.assertEqual(translated(rows,[dict(id=2,text="好啊")]),[cue(2,1,2,"好啊")])
        for result in ([],[dict(id=True,text="好")],[dict(id=1,text="好")],[dict(id=2,text="")]):
            with self.assertRaises(ValueError): translated(rows,result)

    def test_checkpoint_after_stop(self):
        db=sqlite3.connect(":memory:")
        calls=[]
        def gate():
            if calls: raise RuntimeError("game")
        with self.assertRaises(RuntimeError): drain(db,[0,20],lambda i:calls.append(i) or [],gate)
        drain(db,[0,20],lambda i:calls.append(i) or [],lambda:None)
        self.assertEqual(calls,[0,20])
        db.close()

    def test_bounded_retry(self):
        db=sqlite3.connect(":memory:")
        def bad(i): raise OSError("fixture")
        with self.assertRaises(RuntimeError): drain(db,[0],bad,lambda:None)
        self.assertEqual(db.execute("SELECT failures FROM windows").fetchone(),(3,))
        db.close()

    def test_uncertain_output_never_published(self):
        db=sqlite3.connect(":memory:")
        rec=dict(start=0,end=1,text="はい",words=[dict(start=0,end=1,text="はい",p=.97)],review=True)
        drain(db,[0],lambda i:[rec],lambda:None)
        result=export(db,2)
        self.assertEqual(result["segments"],[])
        self.assertEqual(result["uncertain"],[[0,1]])
        db.close()

    def test_source_language_echo(self):
        with self.assertRaises(ValueError):
            translated([cue(1,0,1,"そうです")],[dict(id=1,text="そうです")])

    def test_retry_succeeds_without_losing_prior_window(self):
        db=sqlite3.connect(":memory:")
        calls=[]
        def process(i):
            calls.append(i)
            if i==20 and calls.count(i)==1: raise OSError("temporary")
            return []
        drain(db,[0,20],process,lambda:None)
        self.assertEqual(calls,[0,20,20])
        db.close()

    def test_publish_preserves_hardlinks(self):
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/"source.mp4"
            source.write_bytes(b"fixture")
            video=Path(d)/"lab.mp4"
            os.link(source,video)
            dest=video.with_suffix(".srt")
            rows=[cue(1,0,1,"好")]
            write_new(dest,encode_srt(rows))
            with self.assertRaises(FileExistsError): write_new(dest,b"replacement")
            self.assertEqual(read_srt(dest),rows)
            self.assertTrue(os.path.samefile(source,video))
            self.assertEqual(video.read_bytes(),b"fixture")

    def test_scenario_import(self):
        with tempfile.TemporaryDirectory() as d:
            archive=Path(d)/"fixture.zip"
            sid="123-1"
            with ZipFile(archive,"w") as z:
                for name in ("audio.wav","fp_video.mp4"):
                    z.writestr(sid+"/"+name,b"synthetic")
                info=dict(scenario_id=sid,utterances=[dict(speaker="A",start=100,end=600,text="はい")])
                z.writestr(sid+"/info.json",json.dumps(info))
            dest=prepare(archive,sid,Path(d)/"cases")
            self.assertEqual(json.loads((dest/"reference.json").read_text("utf8"))[0]["end"],.6)


if __name__=="__main__":
    unittest.main()
