"""Validate and publish the cached Blender subtitles for the AVBD Sintel sample."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


ROOT = Path("D:/MediaLibrary")
SOURCE = ROOT / "Downloads/Completed/Sintel/Sintel.mp4"
BASELINE = ROOT / "Library/Sintel (2010)"
PUBLISHED = ROOT / "Library/Sintel (2010) - AVBD BT/Sintel (2010).mp4"
VIDEO_HASH = "1dc6f2ca9762dfcc7d1b1843129a3e4f351d1fe935dea2241c7b359c11ebc1d8"
SUBTITLE_HASHES = {
    "zh-CN": "45a56746d16dfe1d5300a6503105dac169ee7cbc1b23547700571c2b63339e79",
    "zh-TW": "9f8365c9d780bd5d69c217e680ee1be60cc10b621e1f304f0716a3c215966da5",
}
TIMING = re.compile(r"(?m)^(\d\d:\d\d:\d\d,\d{3})\s+-->\s+(\d\d:\d\d:\d\d,\d{3})")


def file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_unchanged_path(path):
    if path.resolve(strict=True) != path:
        raise ValueError(f"Unexpected redirected path: {path}")


def check_tracks():
    tracks = {}
    for language, expected in SUBTITLE_HASHES.items():
        path = BASELINE / f"Sintel (2010).{language}.srt"
        verify_unchanged_path(path)
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError(f"Unexpected cached subtitle hash: {language}")
        timing = TIMING.findall(content.decode("utf-8-sig"))
        if len(timing) != 26 or timing[0][0] != "00:01:47,250" or timing[-1][1] != "00:10:29,800":
            raise ValueError(f"Unexpected cached subtitle timeline: {language}")
        tracks[language] = content
    return tracks


def publish(tracks):
    verify_unchanged_path(PUBLISHED)
    if not os.path.samefile(SOURCE, PUBLISHED):
        raise ValueError("Published movie is not the original NTFS file")

    targets = {lang: PUBLISHED.with_suffix(f".{lang}.srt") for lang in tracks}
    for lang, path in targets.items():
        if os.path.lexists(path):
            verify_unchanged_path(path)
            if file_sha256(path) != SUBTITLE_HASHES[lang]:
                raise FileExistsError(f"Existing subtitle differs: {lang}")

    result = {}
    for lang, path in targets.items():
        if path.exists():
            result[lang] = "reused"
            continue
        with tempfile.TemporaryDirectory(prefix=".avbd-sub-", dir=PUBLISHED.parent) as directory:
            staged = Path(directory) / "subtitle.srt"
            staged.write_bytes(tracks[lang])
            try:
                os.link(staged, path)
            except FileExistsError:
                verify_unchanged_path(path)
                if file_sha256(path) != SUBTITLE_HASHES[lang]:
                    raise
                result[lang] = "reused"
            else:
                result[lang] = "published"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="write the matched sidecars")
    args = parser.parse_args()
    verify_unchanged_path(SOURCE)
    if SOURCE.stat().st_size != 129_241_752 or file_sha256(SOURCE) != VIDEO_HASH:
        raise ValueError("Downloaded Sintel file does not match the verified edition")
    tracks = check_tracks()
    result = publish(tracks) if args.publish else {lang: "matched" for lang in tracks}
    print(json.dumps({"video_sha256": VIDEO_HASH, "subtitles": result}))


if __name__ == "__main__":
    main()
