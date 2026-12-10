"""One bounded OpenRouter comparison using only the public FLEURS evaluation references."""
import getpass
import hashlib
import json
import time
import urllib.request
from pathlib import Path

REFERENCE = Path(r"D:\Applications\AVBD-AI\reference")
BASE = "https://openrouter.ai/api/v1"
MODEL = "deepseek/deepseek-v4.1-flash"
from subtitle_translation import messages, translated as validate_translation


def comparison_rows():
    from json import loads
    return [{"id":i,"text":r["text"]} for i,r in enumerate(loads((REFERENCE/"ja-expanded.json").read_text(encoding="utf8"))[:8],1)]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def run(key, model_id=MODEL, comparison=False):
    allowed=(MODEL,"google/gemini-2.5-flash","openai/gpt-5.4-mini","qwen/qwen3-235b-a22b-2507")
    if model_id not in allowed:
        raise ValueError("Unapproved model")
    opener=urllib.request.build_opener(NoRedirect())
    with opener.open(BASE+"/models",timeout=20) as response:
        model=next(m for m in json.load(response)["data"] if m["id"]==model_id)
    if float(model["pricing"].get("request") or 0):
        raise ValueError("Unbudgeted request charge")
    rates={k:float(model["pricing"][k])*1_000_000 for k in ("prompt","completion")}
    rows=comparison_rows()
    request_messages=messages(rows,independent=True)
    signature=hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()
    output=REFERENCE/(("comparison3-"+model_id.replace("/","_")+".json") if comparison else "cloud-public-comparison.json")
    if output.exists():
        print("Existing cloud attempt saved; no further charge.")
        return
    # Explicit price ceiling per million tokens. UTF-8 byte count bounds text tokens conservatively.
    limits={"prompt":1.0,"completion":6.0}
    tokens=len(json.dumps(request_messages,ensure_ascii=False).encode())+512
    if any(rates[k]>limits[k] for k in rates) or len(allowed)*(tokens+1800*limits["completion"])/1_000_000>.50:
        raise ValueError("Published price exceeds trial limit")
    body={"model":model_id,"messages":request_messages,"temperature":0,"max_tokens":1800,
          "response_format":{"type":"json_object"},
          "provider":{"max_price":limits,"allow_fallbacks":False},"usage":{"include":True}}
    record=dict(model=model_id,sourceSha256=signature,rowsRequested=len(rows),publishedPerMillion=rates,retries=0)
    # Exclusive creation prevents a second invocation spending after an ambiguous failure.
    with output.open("x",encoding="utf8") as out:
        start=time.monotonic()
        try:
            request=urllib.request.Request(BASE+"/chat/completions",data=json.dumps(body).encode(),
                headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
            with opener.open(request,timeout=80) as response:
                answer=json.load(response)
            record["usage"]=answer.get("usage",{})
            translated=json.loads(answer["choices"][0]["message"]["content"])["rows"]
            translated=validate_translation(rows,translated)
            record["translations"]=translated
        except Exception as exc:
            record["error"]=type(exc).__name__
            record["httpStatus"]=getattr(exc,"code",None)
            raise
        finally:
            record["seconds"]=round(time.monotonic()-start,2)
            json.dump(record,out,ensure_ascii=False,indent=2)
    print("Cloud trial finished",record["seconds"],record["usage"].get("cost"))


if __name__=="__main__":
    run(getpass.getpass("OpenRouter key (hidden): "))
