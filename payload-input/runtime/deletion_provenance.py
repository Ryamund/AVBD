"""Versioned path grants emitted by a trusted intake operation."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import uuid


ROLES = {"staged", "published"}
KINDS = {"hardlink", "move", "verified-copy"}


def event_file(state, asset, role):
    if not re.fullmatch(r"[a-f0-9]{40,64}-[0-9]+", asset) or role not in ROLES:
        raise ValueError("IDENTITY_UNPROVEN：无效资产或文件角色")
    return Path(state) / "file-identity" / (asset + "-" + role + ".json")


def validate_identity(value):
    if (not isinstance(value, dict) or not isinstance(value.get("path"), str)
            or not Path(value["path"]).is_absolute()
            or not re.fullmatch(r"[a-f0-9]+:[a-f0-9]{32}", value.get("fileId") or "")
            or not re.fullmatch(r"[a-f0-9]{64}", value.get("contentSha256") or "")
            or type(value.get("size")) is not int or value["size"] < 0):
        raise ValueError("IDENTITY_UNPROVEN：文件身份凭证格式不完整")


def same_version(left, right):
    return all(left.get(key) == right.get(key) for key in ("fileId", "size", "contentSha256"))


def prepare(asset, role, kind, before_snapshot, destination, operation=None):
    event_file(".", asset, role)
    validate_identity(before_snapshot)
    target = Path(destination)
    if kind not in KINDS or not target.is_absolute() or Path(before_snapshot["path"]) == target:
        raise ValueError("IDENTITY_UNPROVEN：无效的文件来源变更")
    operation = operation or uuid.uuid4().hex
    if not re.fullmatch(r"[a-f0-9]{32}", operation):
        raise ValueError("IDENTITY_UNPROVEN：无效的入库操作记录")
    return {"schemaVersion": 1, "asset": asset, "role": role, "kind": kind, "operation": operation,
            "preparedAt": datetime.now(timezone.utc).isoformat(), "source": before_snapshot,
            "path": str(target), "status": "PREPARED"}


def finish(intent, destination_snapshot):
    validate_identity(destination_snapshot)
    source = intent["source"]
    validate_identity(source)
    if (Path(destination_snapshot["path"]) != Path(intent["path"])
            or destination_snapshot["size"] != source["size"]
            or destination_snapshot["contentSha256"] != source["contentSha256"]):
        raise ValueError("IDENTITY_UNPROVEN：路径变更结果与源内容不一致")
    same_object = destination_snapshot["fileId"] == source["fileId"]
    if same_object != (intent["kind"] in {"hardlink", "move"}):
        raise ValueError("IDENTITY_UNPROVEN：路径变更的文件对象身份不一致")
    if intent["status"] == "COMPLETE":
        if not same_version(intent["target"], destination_snapshot):
            raise ValueError("IDENTITY_UNPROVEN：重复提交与原完成事件冲突")
        return intent
    return {**intent, "status": "COMPLETE", "target": destination_snapshot,
            "completedAt": datetime.now(timezone.utc).isoformat()}


def write_event(path, event):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(event, stream, ensure_ascii=False, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        prior = read_event(path.parent.parent, event["asset"], event["role"])
        if prior == event:
            return
        if prior is None and event["status"] == "PREPARED":
            # On Windows rename refuses to overwrite an existing intake intent.
            temporary.rename(path)
        elif prior and prior["status"] == "PREPARED" and event["status"] == "COMPLETE":
            for key in prior:
                if key != "status" and prior[key] != event.get(key):
                    raise ValueError("IDENTITY_UNPROVEN：已准备的入库操作不能被替换")
            os.replace(temporary, path)
        else:
            raise ValueError("IDENTITY_UNPROVEN：入库操作记录已存在或无法证明")
    finally:
        temporary.unlink(missing_ok=True)


def read_event(state, asset, role):
    path = event_file(state, asset, role)
    try:
        event = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (not isinstance(event, dict) or event.get("schemaVersion") != 1 or event.get("asset") != asset or event.get("role") != role
            or event.get("status") not in {"PREPARED", "COMPLETE"} or event.get("kind") not in KINDS
            or not re.fullmatch(r"[a-f0-9]{32}", event.get("operation") or "")
            or not event.get("preparedAt") or not Path(event.get("path", "")).is_absolute()):
        raise ValueError("IDENTITY_UNPROVEN：入库操作记录不完整")
    validate_identity(event.get("source"))
    if event["status"] == "COMPLETE":
        if not event.get("completedAt"):
            raise ValueError("IDENTITY_UNPROVEN：缺少完成时点")
        finish(event, event.get("target"))
    return event


def grants(state, asset, source, staged, target, original=None):
    result = {}
    source = Path(source)
    for role, path in (("staged", staged), ("published", target)):
        event = read_event(state, asset, role)
        if event is None or event["status"] != "COMPLETE":
            continue
        before, after = event["source"], event["target"]
        if Path(before["path"]) != source or Path(after["path"]) != Path(path):
            raise ValueError("IDENTITY_UNPROVEN：入库记录的授权路径与当前资产冲突")
        for location, identity in ((source, before), (Path(path), after)):
            if location in result and not same_version(result[location], identity):
                raise ValueError("IDENTITY_UNPROVEN：入库记录的文件对象身份或内容冲突")
            result[location] = identity
    if original is not None:
        validate_identity(original)
        if source in result and same_version(result[source], original):
            result[Path(original["path"])] = original
    return result
