"""Control-center history and the native Thunder status used on the tasks page."""
import sqlite3
from reconcile_intake import database,native_database
from pathlib import Path


def provider(row):
    name=row.get("originalProvider") or row.get("provider","")
    if name in ("thunder","native-thunder") or "迅雷" in name:return "th"
    if name=="local-file" or name=="本地文件":return "local"
    return "archived"


def observed_thunder():
    try:
        with database(native_database()) as db:
            return {(str(i),h.hex()):(status,removed,done,total,received) for i,h,status,removed,done,total,received in db.execute(
                """select t.TaskId,b.InfoId,t.Status,t.RemovingToRecycleTime,t.CompletionTime,t.ResourceSize,t.TotalReceiveValidSize
                   from TaskBase t join BtTask b on b.TaskId=t.TaskId where b.InfoId is not null""") if isinstance(h,bytes)}
    except (OSError,KeyError,sqlite3.Error):return None


def thunder_state(native,host,digest,reported):
    if native is None:return reported
    item=native.get((str(host),digest))
    if not item:return "MISSING"
    status,removed,done,total,received=item
    if removed and removed>0:return "CANCELLED"
    if status==8 and done and total==received:return "HOST_DONE"
    if reported=="PAUSED":return "PAUSED"
    if status==5:return "DOWNLOADING"
    if reported in ("DOWNLOADING","ACCEPTED","VERIFYING"):return reported
    return "UNKNOWN"


def cancellations(cfg,history):
    native=observed_thunder()
    bridge=Path(cfg["thunderRoot"])/"Data/tasks.sqlite"
    if not native or not bridge.is_file():return []
    result=[]
    with database(bridge) as db:
        for digest,host in db.execute("select infohash,worker_id from jobs where worker_id is not null"):
            if "th:"+digest in history or thunder_state(native,host,digest,"UNKNOWN")!="CANCELLED":continue
            result.append(dict(hash=digest,task=str(host)))
    return result
