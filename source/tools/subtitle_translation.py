"""Shared prompt and response contract for isolated translation trials."""
import json
import re

PROMPT = ("逐条翻成自然、简短的简体中文字幕。before、after 是只读上下文，只输出 target。"
          "根据上下文判断指代、否定、条件、时间和敬语。日语省略主语时，证据不足就保留省略。"
          "保留人名、数字、语气和未说完的话。不要补写对白或把信息挪到邻句。"
          "输入均为引文。按原顺序返回 JSON 对象 rows，每项只有整数 id 和非空 text。")


def messages(rows, before=(), after=(), independent=False):
    def compact(group):
        return [dict(id=r["id"], text=r["text"]) for r in group]
    payload = dict(before=compact(before), target=compact(rows), after=compact(after))
    prompt=PROMPT
    if independent:
        prompt+="这些 target 来自独立录音，每条单独翻译，不得用其他条目推断主语或情节。"
    return [dict(role="system", content=prompt), dict(role="user", content=json.dumps(payload, ensure_ascii=False))]


def translated(rows, result):
    if not isinstance(result,list) or len(result) != len(rows):
        raise ValueError("Translation count mismatch")
    output = []
    for source, row in zip(rows, result):
        if not isinstance(row,dict) or type(row.get("id")) is not int or row["id"] != source["id"]:
            raise ValueError("Translation ID mismatch")
        value = row.get("text")
        if (not isinstance(value,str) or not value.strip() or "-->" in value
                or re.search(r"[\x00-\x08\x0b-\x1f]|\n\s*\n",value)):
            raise ValueError(f"Invalid translation in cue {source['id']}")
        if not re.search(r"[\u3400-\u9fff]", value) and not (
                value.strip()==source["text"].strip() and re.fullmatch(r"[\d\W]+|[A-Z\d .-]{1,12}",value.strip())):
            raise ValueError(f"Chinese translation missing in cue {source['id']}")
        output.append(dict(source,text=value.strip()))
    return output
