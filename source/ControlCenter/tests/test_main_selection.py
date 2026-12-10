import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from select_video import decide


class SelectionTest(unittest.TestCase):
    def kinds(self, names):
        return [decide(names,i,"ABC-123","",3600,1080,"h264")[0] for i in range(len(names))]

    def test_single_with_ancillaries(self):
        self.assertEqual(self.kinds(["ABC-123.mkv","extras/ABC-123.mp4","trailer.mkv","anonymous.mp4"]),
                         ["main","excluded","excluded","review"])

    def test_split(self):
        self.assertEqual(self.kinds(["ABC-123-CD1.mkv","ABC-123-CD2.mkv"]),["main","main"])
        self.assertEqual(self.kinds(["ABC-123-CD2.mkv"]),["review"])

    def test_alternatives(self):
        self.assertEqual(self.kinds(["ABC-123-720p.mp4","ABC-123-1080p.mkv"]),["review","review"])
        self.assertEqual(self.kinds(["XYZ-234.mp4","BCD-456.mkv"]),["review","review"])

    def test_smaller_main(self):
        self.assertEqual(decide(["ABC-123.mp4","trailer.webm"],0,"ABC-123","",1800,720,"vp9",
                                [40000000,80000000])[0],"main")

    def test_title_and_probe(self):
        self.assertEqual(decide(["Tears of Steel.webm"],0,"TOS-2012","Tears of Steel (2012)",754,720,"vp9")[0],"main")
        self.assertEqual(decide(["ABC-123.mkv"],0,"ABC-123","",None,None,None)[0],"review")


if __name__=="__main__":
    unittest.main()
