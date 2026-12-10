"""Project ASGI entry point. The upstream launcher still verifies its own release."""
import contextvars
import fcntl
import hashlib
import json
import os
import re
import tempfile
from html import escape
import threading
import time
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from starlette.responses import JSONResponse
from starlette.responses import HTMLResponse, Response
from fastapi import Depends, FastAPI, HTTPException, Request
from app.api.deps import api_key_or_jwt
from app.core.database import SessionLocal
from app.api import app as upstream
from app.api.services import javdb_service as javdb
from app.api.services import javdb_comment_resource_service as comment_resources
from app.api.v1 import img_proxy

UNTIL = datetime.fromisoformat("2026-11-28T13:09:00+08:00")
PERMISSION = Path("/data/avbd-javdb-manual.json")
DENIED = Path("/data/avbd-javdb-refused.json")
CHECK = Path("/data/avbd-javdb-check.json")
probe = contextvars.ContextVar("javdb_probe", default=None)
login = contextvars.ContextVar("javdb_login", default=False)
manual = contextvars.ContextVar("manual_javdb", default=False)
core_requests = threading.RLock()
secondary_requests = threading.RLock()
session_state = threading.Lock()
speculative_score = contextvars.ContextVar("javdb_card_score", default=False)
refused_at = 0.0
credential_cooldowns = {}


def audit(event, **fields):
    print("AVBD-JavDB "+json.dumps(dict(event=event,**fields),ensure_ascii=True),flush=True)


def read_state(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def save_state(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf8") as out:
        json.dump(data,out,ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def mapped():
    domains={"javdb.com","www.javdb.com","jdforrepam.com","tp.spfcas.com"}
    for line in Path("/etc/hosts").read_text().splitlines():
        parts=line.split("#",1)[0].lower().split()
        if parts and (parts[0].startswith("127.") or parts[0]=="::1") and domains.intersection(parts[1:]):
            return True
    return False


def safe_message(value):
    value=re.sub(r"https?://\S+|[A-Za-z0-9_./+=-]{32,}", "…", str(value))
    return " ".join(value.split())[:240]


def status():
    record=read_state(CHECK)
    reason=restriction()
    denial=read_state(DENIED)
    local=mapped()
    message="容器域名仍指向回环地址" if local else "容器项目回环映射已解除"
    if record:
        message+="。最近实际检查 "+record["checkedAt"]+"。"+record["message"]
        if denial.get("time",0)>record.get("finished",0):
            message+="。后续访问："+denial.get("reason","站点拒绝请求")
    else:
        message+="。"+(reason or "人工访问已启用")
    return dict(limited=bool(reason or local),mapped=local,background=False,message=message,check=record)


def restriction():
    if time.time() < UNTIL.timestamp():
        return "JavDB 账号临时停用，预计北京时间 2026-11-28 13:09 恢复。后台请求已暂停，本地资料可用。"
    last_denial=refused_at
    if DENIED.exists():
        try:
            last_denial=max(last_denial,float(json.loads(DENIED.read_text())["time"]))
        except (OSError, ValueError, TypeError, KeyError):
            return "JavDB 拒绝记录待核实，项目已暂停外部请求。"
    try:
        approval = json.loads(PERMISSION.read_text())
        confirmed=float(approval["confirmedAt"])
        if approval["siteConfirmed"] is True and UNTIL.timestamp() <= confirmed <= time.time() and confirmed > last_denial:
            return ""
    except (OSError, ValueError, TypeError, KeyError):
        pass
    if last_denial:
        return "JavDB 已拒绝访问，等待站点重新确认允许访问。后台请求已暂停。"
    return "预计恢复时间已到，等待确认站点允许人工访问。后台采集保持暂停。"


def is_expired_session(reply, payload):
    if reply.status_code not in (200,401) or not isinstance(payload,dict):
        return False
    error=payload.get("error")
    code=error.get("code") if isinstance(error,dict) else payload.get("code")
    # Only unambiguous expiry is account-scoped. Unknown refusals keep the site hold.
    return str(code).casefold() in {"token_expired","session_expired","invalid_token","expired_token"}


def guarded(original):
    def send(request, **kwargs):
        global refused_at
        attempt=probe.get()
        checking=attempt is not None
        previous=read_state(CHECK) if login.get() else {}
        logging_in=(login.get() and previous.get("category")=="login" and not mapped()
                    and read_state(DENIED).get("time",0)<=previous.get("finished",0)
                    and time.time()>=UNTIL.timestamp())
        reason = restriction()
        if checking:
            if request.method!="GET" or urlsplit(request.url).path!=attempt["path"] or attempt["sent"]:
                raise javdb.JavdbUpstreamError("本次人工检查的请求额度已用完",http_status_code=503)
            kwargs["allow_redirects"]=False
        if (reason and not (checking or logging_in)) or not (manual.get() or checking):
            audit("blocked",route=manual.get() or "background",path=urlsplit(request.url).path,reason="hold" if reason else "background")
            raise javdb.JavdbUpstreamError(reason or "JavDB 后台自动访问已暂停。", http_status_code=503)
        route = manual.get() or ""
        core = (checking or logging_in or route.endswith(("/search", "/movies/latest", "/magnets"))
                or (re.fullmatch(r"/api/v1/javdb/movies/[A-Za-z0-9]+", route) and not speculative_score.get()))
        entered = time.monotonic()
        with core_requests if core else secondary_requests:
            scope=hashlib.sha256(repr(sorted(request.headers.items())).encode()).digest()
            with session_state:
                cooling = credential_cooldowns.get(scope,0)>time.monotonic()
            if request.method=="GET" and cooling:
                raise javdb.JavdbAuthenticationError("当前会话已失效，请在站点允许后重新认证。",http_status_code=401)
            reason = restriction()
            if reason and not (checking or logging_in):
                audit("blocked", route=manual.get() or "check", reason="hold")
                raise javdb.JavdbUpstreamError(reason, http_status_code=503)
            if checking:
                attempt["sent"]=True
            started = time.monotonic()
            try:
                reply = original(request, **kwargs)
            finally:
                audit("transport", route=route or "check", lane="core" if core else "secondary",
                      queue_ms=round(1000*(started-entered)), network_ms=round(1000*(time.monotonic()-started)))
            if checking:
                attempt["http"]=reply.status_code
            rejected = reply.status_code in (401,403,429) or reply.headers.get("cf-mitigated") == "challenge"
            payload=None
            if "json" in reply.headers.get("Content-Type","") and not kwargs.get("stream"):
                try:
                    payload=reply.json()
                    rejected=rejected or isinstance(payload,dict) and (payload.get("authentication_required") is True or
                        (isinstance(payload.get("error"),dict) and payload["error"].get("code")=="authentication_required"))
                except ValueError:
                    pass
            message=" ".join(str(payload.get(k,"")) for k in ("error","message","code")).casefold() if isinstance(payload,dict) else ""
            suspended=any(term in message for term in ("account_suspended","account_disabled","account suspended",
                          "account has been suspended","账号已停用","帳號已停用","临时停用","暫時停用","账号封禁","帳號停權"))
            login_required = is_expired_session(reply,payload) or reply.status_code==401 or (
                isinstance(payload,dict) and (payload.get("authentication_required") is True or
                 isinstance(payload.get("error"),dict) and payload["error"].get("code")=="authentication_required"))
            if not suspended and login_required:
                if checking:
                    attempt["category"]="login"
                    attempt["notice"]=safe_message(message) or "站点要求重新登录"
                now=time.monotonic()
                with session_state:
                    for key in [key for key,until in credential_cooldowns.items() if until<=now]:
                        credential_cooldowns.pop(key)
                    credential_cooldowns[scope]=now+300
                reply.close()
                raise javdb.JavdbAuthenticationError("当前会话已失效，请重新认证。",http_status_code=401)
            if rejected or suspended:
                refused_at=time.time()
                notice=safe_message(message) or ("站点拒绝访问，未给出账号停用原因" if reply.status_code==403 else "站点拒绝本次请求")
                retry=reply.headers.get("Retry-After")
                if retry:notice+="；Retry-After "+safe_message(retry)
                save_state(DENIED,{"status":reply.status_code,"time":refused_at,"reason":notice,"retryAfter":retry})
                if checking:
                    attempt.update(category="restriction" if suspended else "refused",notice=notice)
                reply.close()
                raise javdb.JavdbUpstreamError("JavDB 拒绝访问，已停止重试及后台访问。", http_status_code=503)
            return reply
    return send


for session in (javdb._SESSION,javdb._JAVTXT_SESSION):
    session.send = guarded(session.send)
javdb.JAVDB_GET_RETRY_COUNT = 0
native_request_json = javdb._request_json


def cached_browse_json(path, params=None, *, token=None, **options):
    def load():
        return native_request_json(path, params, token=token, **options)

    # The native bounded cache coalesces concurrent requests, isolates tokens
    # and base URLs, and retains successful data for 60s. Recovery needs a live
    # response and explicitly configured calls retain their original semantics.
    if (path not in {"/api/v1/movies/latest", "/api/v2/search", "/api/v2/tags"}
            or not manual.get() or probe.get() is not None or options or restriction()):
        return load()
    key = json.dumps(params or {}, sort_keys=True, separators=(",", ":"))
    return javdb._cached_movie_response("browse:" + path, key, token, load)


javdb._request_json = cached_browse_json
# Keep local synopsis and extracted-comment reads; suppress optional network
# jobs at admission so opening a detail cannot start a scan or a polling loop.
javdb.JAVTXT_SUMMARY_WORKERS = 0


def skip_comment_scan(movie_id, token):
    return False


comment_resources.schedule_comment_resource_sync = skip_comment_scan


class ImageRequests:
    """Only intercept upstream cache misses made by the vendor image proxy."""
    original = img_proxy.requests
    exceptions = original.exceptions
    lock = threading.Lock()

    @classmethod
    def get(cls, url, **kwargs):
        host = urlsplit(url).hostname or ""
        if host not in {"tp.spfcas.com", "jdforrepam.com", "javdb.com", "www.javdb.com"}:
            return cls.original.get(url, **kwargs)
        with cls.lock:
            reason = restriction()
            if reason or not manual.get():
                raise HTTPException(503, reason or "JavDB 后台自动访问已暂停。")
            reply = cls.original.get(url, **kwargs)
            if reply.status_code == 429 or reply.headers.get("cf-mitigated") == "challenge":
                retry = reply.headers.get("Retry-After")
                save_state(DENIED, {"time": time.time(), "status": reply.status_code,
                                    "reason": "图片站点要求限流或人工验证", "retryAfter": retry})
                reply.close()
                raise HTTPException(503, "JavDB 拒绝访问，已停止重试及后台访问。")
            return reply


img_proxy.requests = ImageRequests


# Response overlays for the signed frontend shipping with this AVdb release.
# Workbox precaches these modules. Its two revision keys must change with them.
MAIN_JS = "Github-Avdb-UI-index-20261125-1910.js"
CARDS_JS = "build-modern-queriesObserver-20261125-1910.js"
DIST = Path(javdb.__file__).resolve().parents[3] / "frontend" / "dist"
FRONTEND_CHANGES = {
    "/assets/" + MAIN_JS: [
        ('yt.error=((e,n)=>jN(e,{...n??{},duration:Xt}))',
         'const avbdGuardMessage=e=>typeof e==="string"&&/^(项目访问保护|JavDB (已拒绝|拒绝|账号临时停用|拒绝记录|后台自动访问)|预计恢复时间已到)/.test(e);'
         'yt.error=((e,n)=>jN(e,{...n??{},...(avbdGuardMessage(e)?{id:"avbd-javdb-protection"}:{}),duration:Xt}))'),
        ('retry:(e,n)=>e>3?!1:', 'retry:(e,n)=>n?.config?.url?.includes("/javdb/")||'
         'avbdGuardMessage(n?.response?.data?.detail)||avbdGuardMessage(n?.response?.data?.message)||e>3?!1:'),
    ],
    "/assets/" + CARDS_JS: [
        ('enabled:!!l,retry:!1,staleTime:3e5}),x=J({queryKey:["SystemConfig"]',
         'enabled:!!l&&["success","error"].includes(d.getQueryState(["javdb-movie-magnets",r,y(l?.number)])?.status),'
         'retry:!1,staleTime:3e5}),x=J({queryKey:["SystemConfig"]'),
        ('h=b.useRef(null);return b.useLayoutEffect(()=>{const l=h.current;h.current=t;',
         'h=b.useRef(null),shownList=b.useRef(!t);if(!t)shownList.current=true;'
         'return b.useLayoutEffect(()=>{const l=h.current;h.current=t;'),
        ('className:t?"hidden":"contents",children:i}', 'className:t?"hidden":"contents",children:shownList.current?i:null}'),
        ('(await xn(r,{page:$,limit:ot})).data,enabled:!!l',
         '(await xn(r,{page:$,limit:ot})).data,enabled:!!l&&T.isFetched'),
        ('e.jsx(sm,{movieId:l.id,isJavdbLoggedIn:t,onOpen:o})',
         'T.isFetched?e.jsx(sm,{movieId:l.id,isJavdbLoggedIn:t,onOpen:o}):null'),
        # Grid cards were querying missing scores and probing reviews for every
        # visible movie. Show the supplied score and load reviews on click.
        ('enabled:n&&!!t.id&&!le,retry:!1', 'enabled:false,retry:!1'),
        ('(v.data?.reviews??[]).length>0}),enabled:s&&!!t.id',
         '(v.data?.reviews??[]).length>0}),enabled:false'),
        ('return!s||o.data!==!0?null:', 'return!s||!t.id?null:'),
        ('(await xl(t,{page:u,limit:sr})).data,enabled:!!t',
         '(await xl(t,{page:u,limit:sr})).data,enabled:!!t&&h==="lists"'),
        # Refresh the local extraction cache only. Old error/running rows can
        # otherwise promise a retry or keep the detail polling a stopped job.
        ('refetchInterval:ie=>ie.state.data?.sync?.status==="running"?2e3:!1',
         'refetchInterval:false'),
        ('try{await al(r),await d.invalidateQueries', 'try{await d.invalidateQueries'),
        ('},[r,d]),O=!!l;b.useEffect(()=>{O&&j()},[O,j]);', '},[r,d]);'),
        ('正在提取评论区资源…', '正在读取本地评论区资源…'),
        ('正在后台提取评论区磁力/ED2K，当前已发现', '后台提取已暂停，已保存'),
        ('className:"px-1 py-1 text-xs text-destructive",children:"评论区资源提取失败，下次打开影片详情时会自动重试。"',
         'className:"px-1 py-1 text-xs text-muted-foreground",children:"上次评论区资源提取失败。后台提取已暂停。"'),
    ],
}


# AVBD exposes the Windows Thunder bridge as its sole downloader.
from app.api.services import config_service
from app.modules.downloadclient.manager import downloadManager

def allowed_downloader(key):
    return not key.lower().startswith("downloader.") or key == "Downloader.thunder"

_save_option = config_service.save_option
def save_option(payload, *args, **kwargs):
    if not allowed_downloader(payload.key):
        raise HTTPException(400, "AVBD 仅支持 Windows 迅雷")
    return _save_option(payload, *args, **kwargs)
config_service.save_option = save_option

_reload_downloader = downloadManager.reload
def reload_downloader(name, config):
    if name != "Downloader.thunder":
        raise ValueError("AVBD 仅支持 Windows 迅雷")
    return _reload_downloader(name, config)
downloadManager.reload = reload_downloader

# Keep the upstream signed assets intact. Serve the settings page with only
# the Thunder card and version its service worker cache entry on delivery.
DOWNLOADER_ASSETS = {}
for asset in (DIST / "assets").glob("_authenticated-settings-downloader-*.js"):
    content = asset.read_text(encoding="utf8")
    card_list = re.search(r'\[\{id:"115",name:"115"\}[^\]]{0,650}\]', content)
    if not card_list or '{id:"thunder",' not in card_list[0]:
        raise RuntimeError("无法识别 AVdb 下载器设置列表")
    DOWNLOADER_ASSETS["/assets/" + asset.name] = [(card_list[0], '[{id:"thunder",name:"Windows 迅雷"}]')]
FRONTEND_CHANGES.update(DOWNLOADER_ASSETS)

@lru_cache(maxsize=3)
def frontend_overlay(path):
    file = DIST / path.lstrip("/")
    if not file.is_file():
        return None
    source = file.read_text(encoding="utf8")
    if path == "/sw.js":
        changes = []
        for asset in FRONTEND_CHANGES:
            if not (DIST / asset.lstrip('/')).is_file():
                continue
            body = frontend_overlay(asset)
            if body is None:
                return None
            revision = hashlib.sha256(body).hexdigest()[:20]
            entry = 'url:"' + asset.lstrip("/") + '",revision:'
            changes.append((entry + 'null', entry + '"' + revision + '"'))
        changes.append(('s.precacheAndRoute([', 'self.skipWaiting();self.addEventListener("activate",'
                        'event=>event.waitUntil(self.clients.claim()));s.precacheAndRoute(['))
    else:
        changes = FRONTEND_CHANGES[path]
    for old, new in changes:
        if source.count(old) != 1:
            audit("frontend_version_mismatch", route=path)
            return None
        source = source.replace(old, new)
    return source.encode("utf8")


def recover():
    from datetime import timezone,timedelta
    from app.api.services import javdb_image_auth
    with (CHECK.parent/"avbd-javdb-check.lock").open("a") as gate:
        try:
            fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {"message":"人工检查正在进行"}
        if mapped() or time.time()<UNTIL.timestamp():
            return {"message":"项目域名映射或站点原定暂停期仍生效，请先核对"}
        old=read_state(CHECK)
        if time.time()-old.get("finished",0)<60:
            return old
        denial=read_state(DENIED)
        retry=denial.get("retryAfter")
        if retry:
            from email.utils import parsedate_to_datetime
            try:
                until=denial["time"]+int(retry) if str(retry).isdigit() else parsedate_to_datetime(retry).timestamp()
                if time.time()<until:return {"message":"站点 Retry-After 尚未到期："+safe_message(retry)}
            except (KeyError,ValueError,TypeError):
                return {"message":"请先人工核对站点 Retry-After："+safe_message(retry)}
        checked=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
        r=dict(checkedAt=checked,stages={},category="login")
        attempt={}
        def call(stage,path,fn):
            nonlocal attempt
            attempt={"path":path,"sent":False}
            r["stages"][stage]=attempt
            p=probe.set(attempt)
            try:return fn()
            finally:probe.reset(p)
        try:
            with SessionLocal() as db:
                token=javdb.get_saved_token(db)
                if not token:raise ValueError("本机未保存原账号会话")
                locally_invalid=javdb_image_auth.is_invalid(db,token)
            r["locallyMarkedInvalid"]=bool(locally_invalid)
            r["category"]="network"
            data=call("list","/api/v1/movies/latest",lambda:javdb.latest_movies(token=token,limit=3))
            rows=data.get("movies") or data.get("items") or []
            movies=[m for m in rows if isinstance(m,dict) and m.get("id") and m.get("number") and m.get("title")]
            if not movies:
                r["category"]="content"
                raise ValueError("在线列表没有同时含有 ID、编号、标题的真实影片")
            first=movies[0]
            number=str(first["number"])
            attempt.update(passed=True,count=len(movies),number=number)
            time.sleep(5.1)
            movie_id=str(first["id"])
            detail=call("detail","/api/v4/movies/"+movie_id,lambda:javdb.movie_detail(movie_id,token=token,use_cache=False,
                timeout_seconds=10,retry_count=0,include_summary_fallback=False)).get("movie") or {}
            if str(detail.get("id"))!=movie_id or str(detail.get("number"))!=number or not detail.get("title"):
                r["category"]="content"
                raise ValueError("详情缺少影片字段，或编号与列表不匹配")
            attempt.update(passed=True,number=number)
            time.sleep(5.1)
            profile=call("account","/api/v1/users",lambda:javdb.account_profile(token=token))
            user=profile.get("user") or profile
            if not isinstance(user,dict) or not any(user.get(k) for k in ("id","username","email","uid","name")):
                r["category"]="account"
                raise ValueError("已有会话返回的资料中未确认账号身份")
            attempt["passed"]=True
            if locally_invalid:
                r["category"]="login"
                raise ValueError("站点已接受原账号，AVdb 仍保留会话失效标记，请在个人设置重新登录")
            r.update(category="ok",message=f"原账号验证成功，列表 {len(movies)} 条，{number} 详情匹配。人工在线浏览已恢复，自动采集关闭。")
            save_state(PERMISSION,{"siteConfirmed":True,"confirmedAt":time.time()})
        except Exception as exc:
            category=attempt.get("category") or r["category"]
            if isinstance(exc,javdb.JavdbAuthenticationError) and category not in ("restriction","refused"):
                category="login"
            elif category=="network" and attempt.get("http"):
                category="upstream"
            steps={"login":"在 AVdb 设置 → 个人 → 在线账户正常登录原账号，再点击检查。","network":"核对原网络连接后手动再查。",
                   "restriction":"遵守站点提示的限制和恢复时间。","refused":"在原账号的正常网站页面核对访问提示后再查。"}
            why=attempt.get("notice") or safe_message(exc)
            list_ok=r["stages"].get("list",{})
            prefix=f"在线列表通过（{list_ok['count']} 条）。" if list_ok.get("passed") else ""
            if "detail" in r["stages"] and not r["stages"]["detail"].get("passed"):prefix+="详情未通过。"
            r.update(category=category,message=prefix+(f"HTTP {attempt['http']}。" if attempt.get("http") else "")+why+"。"+steps.get(category,"核对站点业务响应后再手动检查。"))
            save_state(DENIED,{**read_state(DENIED),"time":time.time(),"reason":r["message"]})
        r["finished"]=time.time()
        save_state(CHECK,r)
        return r


recovery_api=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)


@recovery_api.post("/avbd/access-check")
def web_check(request:Request, auth=Depends(api_key_or_jwt)):
    if request.headers.get("x-avbd-check")!="manual" or urlsplit(request.headers.get("origin","")).netloc!=request.headers.get("host"):
        raise HTTPException(403,"请使用本机 AVdb 的人工检查入口")
    return recover()


def panel(message):
    return ('<aside role="status" id="avbd-access-notice">'+escape(message)+
            ' <a href="/avbd/recovery">检查并恢复访问</a></aside>')


async def protected_page(scope, receive, send, reason):
    # The vendor verifies the files on disk. Add the notice only to a served HTML response.
    scope=dict(scope, headers=[(k,v) for k,v in scope["headers"] if k not in
               (b"accept-encoding",b"if-none-match",b"if-modified-since",b"range")],
               extensions={k:v for k,v in scope.get("extensions",{}).items() if k!="http.response.pathsend"})
    start=None
    parts=[]
    async def render(event):
        nonlocal start
        if event["type"]=="http.response.start" and event["status"]==200:
            headers=dict(event["headers"])
            if b"text/html" in headers.get(b"content-type",b"") and not headers.get(b"content-encoding"):
                start=event
                return
        if start is None or event["type"]!="http.response.body":
            return await send(event)
        parts.append(event.get("body",b""))
        if event.get("more_body"):return
        body=b"".join(parts)
        banner=panel(reason).encode()
        pos=body.lower().find(b"<body")
        end=body.find(b">",pos)+1 if pos>=0 else 0
        body=body[:end]+banner+body[end:]
        filtered=[(k,v) for k,v in start["headers"] if k not in (b"content-length",b"etag",b"cache-control",b"last-modified")]
        await send(dict(start,headers=filtered+[(b"content-length",str(len(body)).encode()),(b"cache-control",b"no-store")]))
        await send(dict(event,body=body))
    await upstream(scope,receive,render)


async def app(scope, receive, send):
    if scope["type"]!="http":
        return await upstream(scope,receive,send)
    path=scope["path"].rstrip("/")
    if path.startswith("/api/v1/config/"):
        key = path.rsplit("/", 1)[-1]
        query = parse_qs(scope["query_string"].decode("latin1"))
        if (not allowed_downloader(key) or
            ("/downloader/" in path and
             (key != "directories" or query.get("downloader_id") != ["thunder"]))):
            return await JSONResponse({"detail":"AVBD 仅支持 Windows 迅雷"}, status_code=404)(scope, receive, send)
    if scope["method"] == "GET" and (path in FRONTEND_CHANGES or path == "/sw.js"):
        overlay = frontend_overlay(path)
        if overlay is not None:
            return await Response(overlay, media_type="application/javascript",
                                  headers={"Cache-Control": "no-cache"})(scope, receive, send)
    reason=restriction()
    if path=="/avbd/access-check":
        return await recovery_api(scope,receive,send)
    if path=="/avbd/recovery":
        html=('<!doctype html><meta charset=utf-8><title>检查并恢复 JavDB 访问</title><h1>JavDB 人工访问</h1><p id="result">'+
            escape(status()["message"])+'</p><button id="check">检查并恢复访问</button> <a href="/">返回 AVdb</a>'+
            """<script>check.onclick=async()=>{check.disabled=true;result.textContent='正在核对原账号、在线列表和详情…';try{
            const r=await fetch('/avbd/access-check',{method:'POST',headers:{'X-AVBD-Check':'manual'}});
            const b=await r.json();result.textContent=r.status===401?'请先登录本机 AVdb，再返回此页检查。':b.message||b.detail;
            }catch{result.textContent='本地检查未完成，请重新打开此页查看最近结果。'}finally{check.disabled=false}}</script>""")
        return await HTMLResponse(html,headers={"Cache-Control":"no-store"})(scope,receive,send)
    if scope["method"]=="GET" and (path=="" or (reason and b"text/html" in dict(scope["headers"]).get(b"accept",b""))) and not path.startswith(("/api/","/avbd/")):
        return await protected_page(scope,receive,send,status()["message"])
    if path=="/avbd/access-status":
        return await JSONResponse(status(),
                                  headers={"Cache-Control":"no-store"})(scope,receive,send)
    auth_path=path.endswith(("/javdb/account/login","/javdb/account/login/authorization")) and scope["method"]=="POST"
    if reason and (path.endswith("/javdb/movies/latest") or (auth_path and read_state(CHECK).get("category")!="login")):
        return await JSONResponse({"detail":reason,"message":reason},status_code=503,
                                  headers={"Cache-Control":"no-store"})(scope,receive,send)
    browsing = ("/javdb/" in path and "subscription" not in path and not path.endswith("/sync")
                or path == "/api/v1/img-proxy")
    token=manual.set(path if browsing and (scope["method"]=="GET" or auth_path) else False)
    auth_scope=login.set(auth_path)
    card_scope = speculative_score.set(browsing and parse_qs(scope["query_string"].decode("latin1")).get("fresh_score") in (["true"], ["1"]))
    started = time.monotonic()
    try:
        if "/javdb/" in path or "/img-proxy" in path:
            async def recorded(event):
                if event["type"]=="http.response.start":
                    audit("response",route=path,status=event["status"],elapsed_ms=round(1000*(time.monotonic()-started)),mime=dict(event["headers"]).get(b"content-type",b"").decode("latin1"))
                await send(event)
            return await upstream(scope,receive,recorded)
        return await upstream(scope,receive,send)
    finally:
        speculative_score.reset(card_scope)
        login.reset(auth_scope)
        manual.reset(token)
