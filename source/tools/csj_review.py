"""Quality checks for the two CSJ fixtures only."""
import re
import textwrap
import unicodedata

from subtitle_trial import encode_srt, read_srt, validate


def obj_schema(fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


def pieces(clip, rows, fixture, name_confirmed=False):
    # Official CSJ interview clock starts at 8.805 in this excerpt. Split the
    # existing ASR text at clause onsets covered by timed right-speaker units.
    anchors = {16: [(24, "辞書"), (26, "くっついてほら"), (28, "するとき"),
                    (29, "動詞が"), (30, "最後に"), (31, "っていうのは"), (33, "言語学")],
               17: [(36, "語源的"), (38, "なんとか"), (42, "そういう意味")]}
    units = {int(i): float(t) for i, t in re.findall(
        r"(?m)^(\d+) (\d+\.\d+)-[\d.]+ R:", fixture.read_text("utf-8-sig"))}
    out = []
    for row in rows:
        old_id = row["id"]
        text = row["text"]
        starts = [(0, row["start"])]
        origin = "large-v3-vad1"
        if clip == "interview_aps-smp":
            for unit, word in anchors.get(old_id, []):
                index = text.index(word, starts[-1][0]+1)
                start = round(units[unit] - 8.805, 3)
                if not starts[-1][1] < start < row["end"]:
                    raise ValueError(f"Reference clock mismatch at {unit}")
                starts.append((index, start))
        elif old_id == 16 and name_confirmed:
            text = "平野、平らな野っ原ですか"
            origin = "listening-confirmed CSJ transcription, units 27/29 (name question)"
        stops = starts[1:] + [(len(text), row["end"])]
        for (a, start), (b, end) in zip(starts, stops):
            out.append(dict(id=len(out)+1, parent=old_id, start=start, end=end,
                            text=text[a:b], origin=origin))
    return out


def check_text(source, value):
    if not isinstance(value, str) or not value.strip() or any(
            unicodedata.category(c).startswith("C") for c in value) or "-->" in value:
        raise ValueError("Empty or malformed subtitle")
    if re.search(r"[\u3041-\u309f\u30a1-\u30fa\uff66-\uff9f]", value):
        raise ValueError("Japanese kana remain in subtitle")
    if not re.search(r"[\u3400-\u9fff]", value) and not re.fullmatch(r"[A-Za-z0-9 .-]+", value):
        raise ValueError("No usable translation")
    if len(value) > 2*len(source) + 6:
        raise ValueError("Expansion too large for source fragment")


def translate_one(request, row, context, seconds, attempts):
    schema = obj_schema({"text": {"type": "string"}})
    judge_schema = obj_schema({"verdict": {"type": "string", "enum":
        ["pass", "wrong_meaning", "omission", "extra_dialogue", "wrong_language", "uncertain"]},
        "reason": {"type": "string"}})
    feedback = ""
    for _ in range(3):
        event = {"target": row["id"]}
        attempts.append(event)
        try:
            answer = request("把唯一的日语目标片段译成简洁自然的简体中文字幕。残句保留残句，"
                             "语气、专名和术语要准确。场景只供消歧。只返回当前译文。",
                             {"target": row["text"], "scene": context["scene"],
                              "revision": feedback}, schema)
            value = answer["text"]
            event["candidate"] = value
            check_text(row["text"], value)
            value = value.strip()
            if len(value) > 36 or len(value) > max(4, seconds*12):
                raise ValueError("Translation too long for its display time")
            verdict = request("你是独立的日中字幕审校。逐字比较目标原意和候选译文，留意动作方向、"
                              "人名、术语、否定、遗漏及从相邻对白引入的多余信息。目标可能是半句话，"
                              "不要要求补全。相同汉字仅在确为中文通用词或姓名且符合语境时可接受。"
                              "只有每一项都正确才返回 pass。给出具体理由。",
                              {"target": row["text"], "candidate": value, "context_only": context},
                              judge_schema)
            event["audit"] = verdict
            if verdict["verdict"] != "pass" or not verdict["reason"].strip():
                raise ValueError(str(verdict))
            return value
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            feedback = str(error)
            event["rejected"] = feedback
    raise ValueError(feedback)


def checked_srt(dest, clip, rows, duration):
    validate(rows, duration)
    temp = dest / (clip+".review.srt")
    data = encode_srt(rows)
    temp.write_bytes(data)
    back = read_srt(temp)
    if len(back) != len(rows) or data != temp.read_bytes():
        raise ValueError("SRT write/read mismatch")
    for i, (actual, expected) in enumerate(zip(back, rows), 1):
        if (actual["id"] != i or actual["text"] != " ".join(expected["text"].splitlines())
                or any(abs(actual[k]-expected[k]) > .00051 for k in ("start", "end"))):
            raise ValueError(f"SRT readback differs at {i}")
        check_text(expected["source"], actual["text"].replace(" ", ""))
    return temp


def wrap(text):
    return "\n".join(textwrap.wrap(text, width=18, break_on_hyphens=False))
