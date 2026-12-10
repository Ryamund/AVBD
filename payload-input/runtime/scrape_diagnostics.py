"""Read Amane's recorded site outcomes and check the published sidecars."""
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path


def latest_tasks(db):
    result = {}
    for ident, payload, output, status, error in db.execute(
        "SELECT id,payload,result,status,error FROM tasks WHERE type='scrape' COLLATE NOCASE ORDER BY id"
    ):
        query = json.loads(payload or "{}")
        if query.get("media_file_id"):
            result[query["media_file_id"]] = (ident, query, json.loads(output or "{}") or {}, status, error)
    return result


def site_reason(out):
    status = out.get("http_status")
    text = " ".join(str(out.get(k) or "") for k in ("reason","detail")).lower()
    if out.get("outcome") in ("ok","cache_hit"):
        return "缓存命中" if out["outcome"] == "cache_hit" else "已正常取得元数据"
    if status == 401 or re.search(r"missing.{0,15}(token|credential|cookie)|unauthorized", text):
        return "缺少凭据或凭据无效"
    if status == 451 or "geo_restricted" in text:
        return "地区限制"
    if status in (403,429) or re.search(r"cloudflare|captcha|challenge|rate.limit", text):
        return "访问保护中"
    if re.search(r"timeout|timed.out|connect|dns|network|ssl|tls|proxy", text):
        return "网络连接失败"
    if re.search(r"parse|parsing|validation|decode", text):
        return "元数据解析失败"
    if status == 404 or "not_found" in text:
        return "来源查询无匹配数据"
    if out["site"] == "avbd.download-record" and "no_usable_metadata" in text:
        return "AVdb 本机记录无可复用结果"
    return "来源未返回可用字段" if "no_usable_metadata" in text else (out.get("reason") or "来源结果未记录")


def describe(task, metadata, target, logs, hold):
    ident, query, result, status, error = task
    number = query.get("number")
    route = []
    misses = set()
    task_dir = logs / "tasks" / f"task-{ident}"
    http = {}
    captured = False
    try:
        with (task_dir / "task.log").open(encoding="utf-8-sig") as stream:
            for line in stream:
                e = json.loads(line)
                if e.get("event") == "scraping started":
                    route = e.get("crawlers", [])
                elif e.get("event") == "search miss":
                    misses.add(e.get("site"))
    except (OSError, ValueError):
        pass
    try:
        captured = json.loads((task_dir/"manifest.json").read_text("utf8")).get("http_captured") is True
        for line in (task_dir/"http/index.jsonl").read_text("utf8").splitlines():
            e = json.loads(line)
            http.setdefault(e.get("site"),[]).append(f"{e.get('method','')} HTTP {e.get('status') or '未收到响应'}")
    except (OSError,ValueError):
        pass
    lines = [f"Amane #{ident} · {number or '编号未记录'} · {query.get('content_type') or '类型未记录'} · {status}",
             "任务实际路由：" + (" → ".join(route) or "未记录")]
    outcomes = result.get("outcomes", [])
    reasons = []
    for out in outcomes:
        reason = site_reason(out)
        if out["site"] in misses:
            reason = "来源检索未匹配" if out["site"] != "official" else "制作商路由或检索未匹配"
        transport = "本地查询" if out["site"] == "avbd.download-record" else (
            "、".join(http[out["site"]]) if out["site"] in http else
            "本次使用缓存" if out.get("outcome") == "cache_hit" else
            "任务捕获中无外部请求" if captured else
            f"HTTP {out['http_status']}" if out.get("http_status") else "外发 HTTP 状态未记录")
        lines.append(f"{out['site']} · {reason} · {transport}")
        reasons.append(reason)
    if hold and "javdb" not in route:
        lines.append("JavDB 未在本次已记录来源中；本机保留人工恢复标记。")
    if metadata:
        title, posters, thumbs = metadata
        nfo = target.with_suffix(".nfo") if target else None
        try:
            root = ET.parse(nfo).getroot() if nfo and nfo.is_file() else None
            nfo_ok = root is not None and bool(title) and (
                root.findtext("title") == title or
                (number and root.findtext("num") == number and root.findtext("title") == f"{number} {title}"))
        except (OSError, ET.ParseError):
            nfo_ok = False
        missing = []
        if not nfo_ok:
            missing.append("NFO 标题未核实")
        for kind, urls in (("poster", posters), ("thumb", thumbs)):
            have = bool(target and any(p.is_file() and p.stat().st_size for p in target.parent.glob(kind+".*")))
            lines.append(f"{kind}：" + ("已落盘" if have else "缺失" if urls else "来源未提供"))
            if urls and not have:
                missing.append(kind)
        label = "元数据落盘失败或尚未整理" if missing else "已正常取得元数据"
        lines.append("NFO：" + ("标题匹配" if nfo_ok else "缺失或标题不匹配"))
    elif not number:
        label = "编号识别失败" if status.upper()=="FAILED" else "等待识别编号"
    elif not outcomes:
        label = "无可用刮削源" if re.search(r"没有可用来源|no available",error or "",re.I) else "未记录逐来源结果"
    elif all(out["site"] == "avbd.download-record" for out in outcomes):
        label = "类型路由仅含本地来源" if set(route)=={"avbd.download-record"} else "仅记录本地查询"
    else:
        label = " / ".join(dict.fromkeys(reasons))
    return label, "\n".join(lines)
