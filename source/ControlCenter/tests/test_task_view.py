import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from processing_status import aggregate, identity


def row(name, item):
    return dict(hash="a"*40,filmKey=identity(name,""),key=name,name=name,item=item,
                time=1,stage="整理",subtitle="待检查",reason="",meta="",integrity="核验",
                provider="迅雷",task="1",waiting=not bool(item))


class FilmCounts(unittest.TestCase):
    def test_parts_collection_and_partial_publication(self):
        films=aggregate([row("ABC-123-CD1.mp4","9"),row("ABC-123-CD2.mp4",""),row("DEF-456.mkv","12")])
        self.assertEqual(len(films),2)
        split=next(r for r in films if r["filmKey"]=="ABC-123")
        self.assertFalse(split["indexed"])
        self.assertEqual(split["item"],"9")
        self.assertEqual(split["emby"],"已入库 1/2 段")
        self.assertTrue(split["processing"])

    def test_one_movie_two_downloads(self):
        a=row("ABC-123.mp4","4")
        b=dict(row("ABC-123.mkv","5"),hash="b"*40,provider="qBittorrent")
        films=aggregate([a,b])
        self.assertEqual(len(films),1)
        self.assertTrue(films[0]["indexed"])
        self.assertIn("qBittorrent",films[0]["provider"])


if __name__=="__main__":unittest.main()
