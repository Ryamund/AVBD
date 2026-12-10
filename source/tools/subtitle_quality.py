"""CPU-only cue audit. Reference evidence is never an input to recognition."""
import argparse
import json
import math
from pathlib import Path

from subtitle_benchmark import distance, normalized


def timeline(rows, duration):
    if not rows or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Empty timeline or invalid duration")
    previous = 0
    ids = set()
    for cue in rows:
        start, end = cue["start"], cue["end"]
        text = cue["text"]
        if (type(cue["id"]) is not int or cue["id"] <= 0 or cue["id"] in ids
                or not isinstance(text, str) or not text.strip()
                or any(not line.strip() or "-->" in line for line in text.splitlines())
                or not 0 <= start < end <= duration
                or not previous <= round(start * 1000) < round(end * 1000)):
            raise ValueError(f"Invalid SRT cue {cue['id']}")
        ids.add(cue["id"])
        previous = round(end * 1000)


def overlap(a, b):
    return max(0, min(a["end"], b["end"]) - max(a["start"], b["start"]))


def audit(reference, segments, uncertain=()):
    groups = [[] for _ in reference]
    unassigned = []
    for cue in segments:
        overlaps = [overlap(cue, ref) for ref in reference]
        if not any(overlaps):
            unassigned.append(cue)
            continue
        groups[overlaps.index(max(overlaps))].append(cue)
    lines = []
    for ref, group in zip(reference, groups):
        source = normalized(ref["text"])
        if not source:
            raise ValueError("Non-dialogue reference requires adjudication")
        output = normalized(" ".join(s["text"] for s in group))
        errors = distance(source, output)
        covered = sum(overlap(s, ref) for s in group)
        union = ref["end"] - ref["start"] + sum(s["end"] - s["start"] for s in group) - covered
        iou = covered / union
        rejected = [w for w in uncertain if w[0] < ref["end"] and ref["start"] < w[1]]
        lines.append(dict(reference=ref, candidates=group, rejectedWindows=rejected,
                          errors=errors, chars=len(source), timeIoU=iou,
                          strict=errors / len(source) <= .30 and iou >= .50))
    extra = sum(len(normalized(s["text"])) for s in unassigned)
    return dict(lines=lines, unassignedForListening=unassigned,
                strictHits=sum(r["strict"] for r in lines), count=len(lines),
                alignedCER=(extra + sum(r["errors"] for r in lines))/sum(r["chars"] for r in lines))


if __name__ == "__main__":
    from subtitle_trial import read_srt
    parser = argparse.ArgumentParser()
    parser.add_argument("reference", type=Path)
    parser.add_argument("recognition", type=Path)
    parser.add_argument("duration", type=float)
    args = parser.parse_args()
    records = json.loads(args.recognition.read_text(encoding="utf-8-sig"))
    if args.reference.suffix.lower()==".json":
        refs=json.loads(args.reference.read_text(encoding="utf8"))
        if not refs or len({r["id"] for r in refs})!=len(refs):
            raise ValueError("Empty or duplicated reference")
        for ref in refs:
            timeline([ref],args.duration)  # Simultaneous speakers are valid evidence.
    else:
        refs = read_srt(args.reference)
        timeline(refs, args.duration)
    if records["segments"]:
        timeline(records["segments"], args.duration)
    print(json.dumps(audit(refs, records["segments"], records.get("uncertain", [])), ensure_ascii=False))
