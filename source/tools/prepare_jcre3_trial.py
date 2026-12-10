"""Prepare one J-CRe3 recording from the publisher's archive for an isolated trial.

Source: https://github.com/riken-grp/J-CRe3 (CC BY-SA 4.0).
Ueda et al., J-CRe3, LREC-COLING 2024, https://aclanthology.org/2024.lrec-main.829/
Speaker overlaps are retained in the reference JSON, including both speaker IDs.
"""
import argparse
import json
import re
import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile


def prepare(archive, scenario, parent):
    if not re.fullmatch(r"[0-9]+(?:-[0-9]+)+",scenario):
        raise ValueError("Invalid scenario ID")
    wanted={"audio.wav","info.json","fp_video.mp4"}
    target=parent/scenario
    if target.exists():
        raise FileExistsError(target)
    parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as temporary, ZipFile(archive) as z:
        stage=Path(temporary)/scenario
        stage.mkdir()
        found=set()
        for entry in z.infolist():
            parts=entry.filename.split("/")
            if len(parts)<2 or parts[-2]!=scenario or parts[-1] not in wanted:
                continue
            name=parts[-1]
            with z.open(entry) as src,(stage/name).open("xb") as dest:
                shutil.copyfileobj(src,dest)
            found.add(name)
        if found!=wanted:
            raise ValueError("Incomplete scenario")
        info=json.loads((stage/"info.json").read_text(encoding="utf-8-sig"))
        if info["scenario_id"]!=scenario:
            raise ValueError("Mismatched recording")
        rows=[dict(id=i,speaker=r["speaker"],start=r["start"]/1000,end=r["end"]/1000,text=r["text"])
              for i,r in enumerate(info["utterances"],1)]
        if not rows or any(not r["text"].strip() or not 0<=r["start"]<r["end"] for r in rows):
            raise ValueError("Invalid reference")
        (stage/"reference.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),"utf8")
        (stage/"ATTRIBUTION.txt").write_text(__doc__+"\nReference JSON converted from info.json. CC BY-SA 4.0.\n","utf8")
        stage.rename(target)
    return target


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive",type=Path)
    cli.add_argument("scenario",default="20220302-56130207-1",nargs="?")
    args=cli.parse_args()
    print(prepare(args.archive,args.scenario,Path(__file__).resolve().parent.parent/"SubtitleLab"/"fixtures"))
