"""Amane 0.28.0 requests and resumable film-specific cleanup."""
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from urllib.parse import urlsplit

from deletion_catalog import require


METADATA_REASONS = {
    'ABSENT': 'Amane 已确认元数据记录不存在',
    'NOT_ASSOCIATED': '此影片没有关联的 Amane 元数据',
    'RETAINED_SHARED': 'Amane 元数据仍被其他影片使用，已保留',
    'RETAINED_UNVERIFIED_MEDIA': 'Amane 媒体身份未核实，元数据已保留',
    'RETAINED_NO_ATOMIC_REBIND_GUARD': 'Amane 元数据因缺少安全的并发删除保护，已保留',
}


class ResponseLost(OSError):
    """The request outcome must be resolved using the resource's GET route."""


class AmaneApi:
    def __init__(self, cfg):
        self.cfg = cfg
        self.verified = False

    def request(self, method, route, data=None):
        if not self.verified:
            status, body = self._send('GET', 'system/desktop')
            require(status == 200 and isinstance(body, dict) and isinstance(body.get('data_dir'), str)
                    and Path(body['data_dir']) == Path(self.cfg['amaneData']), "Amane API 数据目录不符")
            self.verified = True
        return self._send(method, route, data)

    def _send(self, method, route, data=None):
        base = urlsplit(self.cfg['amaneUrl'])
        require(base.scheme == 'http' and base.hostname in ('127.0.0.1', 'localhost')
                and base.port and base.username is None and base.path in ('', '/')
                and not base.query and not base.fragment, "Amane API 必须使用现有本机地址")
        token = (Path(self.cfg['amaneData']) / 'token').read_text(encoding='utf-8').strip()
        require(bool(token) and all(33 <= ord(char) <= 126 for char in token), "Amane 认证配置无效")
        conn = HTTPConnection('127.0.0.1', port=base.port, timeout=8)
        headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
        body = None
        if data is not None:
            body = json.dumps(data).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            conn.request(method, '/api/' + route, body, headers)
            response = conn.getresponse()
            raw = response.read()
        except (OSError, HTTPException):
            raise ResponseLost(f"Amane {method} {route} 响应未确认") from None
        finally:
            conn.close()
        if response.status != 200:
            return response.status, None
        try:
            return response.status, json.loads(raw)
        except (ValueError, UnicodeError):
            raise ResponseLost(f"Amane {method} {route} 响应无法解析") from None


def task_scope(data, plan):
    ids = data.get('media_file_ids') or []
    require(isinstance(ids, list), "Amane 任务关联字段无效")
    owned = {str(i) for i in ids}
    if data.get('media_file_id') is not None:
        owned.add(str(data['media_file_id']))
    staged = Path(plan['staged'])
    task_path = data.get('path')
    same = isinstance(task_path, str) and Path(task_path) in (staged, staged.parent)
    media = str(plan['media'])
    return same or media in owned, owned == {media} or (same and not owned)


class AmaneCleanup:
    def __init__(self, api, plan, state, save):
        self.api, self.plan, self.state, self.save = api, plan, state, save
        self.media = 'media/' + str(int(plan['media']))

    def get(self, route, missing=True):
        status, result = self.api.request('GET', route)
        if status == 404 and missing:
            return None
        require(status == 200 and isinstance(result, dict), f"Amane GET {route} 返回 HTTP {status} 或无效对象")
        return result

    def media_row(self):
        row = self.get(self.media)
        if row is not None:
            require(row.get('id') == self.plan['media'] and isinstance(row.get('path'), str)
                    and Path(row['path']) == Path(self.plan['staged']) and 'metadata_id' in row
                    and row['metadata_id'] == self.plan['meta'], "Amane 媒体身份已变化")
        return row

    def verify_media(self):
        if self.state.get('media') == 'ABSENT':
            return
        try:
            row = self.media_row()
        except (OSError, ValueError):
            self.state['media'] = 'UNCONFIRMED'
            self.save()
            raise
        if row is not None and not self.state.get('mediaVerified'):
            self.state['mediaVerified'] = True
            self.save()

    def task(self, task_id):
        row = self.get(f'tasks/{task_id}')
        if row is not None:
            require(row.get('id') == task_id and isinstance(row.get('payload'), dict)
                    and task_scope(row['payload'], self.plan)[1], f"Amane 任务 {task_id} 归属已变化")
            require(str(row.get('status', '')).lower() in ('done', 'failed'), f"Amane 任务 {task_id} 不可删除")
        return row

    def children(self, task_id):
        found = set()
        offset = 0
        while True:
            row = self.get(f'tasks/{task_id}/children?offset={offset}&limit=200', missing=False)
            items, total = row.get('items'), row.get('total')
            require(isinstance(items, list) and type(total) is int and offset + len(items) <= total
                    and all(isinstance(i, dict) and type(i.get('id')) is int for i in items),
                    f"Amane 任务 {task_id} 后继列表无效")
            found.update(i['id'] for i in items)
            offset += len(items)
            if offset == total:
                return found
            require(bool(items), f"Amane 任务 {task_id} 后继分页不完整")

    def external_successor(self, task_id, selected):
        frontier, visited = [task_id], {task_id}
        while frontier:
            children = self.children(frontier.pop())
            if (outside := children - selected):
                return sorted(outside)
            frontier.extend(children - visited)
            visited.update(children)
        return []

    def pending_tasks(self):
        outcomes = self.state.setdefault('tasks', {})
        ids = [int(i) for i in self.plan['taskIds'] if str(i) not in outcomes]
        pending = []
        for i in ids:
            if self.task(i) is None:
                outcomes[str(i)] = 'ABSENT'
                self.save()
            else:
                pending.append(i)
        return pending

    def cleanup_tasks(self):
        pending = self.pending_tasks()
        if not pending:
            return
        require(self.state.get('mediaVerified'), "Amane 媒体已不存在且缺少已核验身份，保留关联任务")
        try:
            status, body = self.api.request('POST', 'tasks/batch', {'action': 'delete', 'task_ids': pending})
        except (ResponseLost, TimeoutError):
            status, body = None, None
        self.state['batchResponse'] = {'http': status}
        counts = ('affected', 'skipped', 'missing')
        valid = status == 200 and isinstance(body, dict) and all(
            type(body.get(k)) is int and body[k] >= 0 for k in counts)
        if valid:
            self.state['batchResponse'].update({k: body[k] for k in counts})
        self.save()
        remaining = [i for i in pending if self.task(i) is not None]
        outcomes = self.state['tasks']
        for i in set(pending) - set(remaining):
            outcomes[str(i)] = 'ABSENT'
        self.save()
        if status is not None:
            require(valid and sum(body[k] for k in counts) == len(pending)
                    and body['skipped'] == len(remaining), "Amane 任务批量结果与逐项核验不一致")
        for i in remaining:
            external = self.external_successor(i, set(pending))
            require(bool(external), f"Amane 任务 {i} 仍存在且未证实外部后继，暂缓重试")
            self.state.setdefault('externalSuccessors', {})[str(i)] = external
            outcomes[str(i)] = 'RETAINED_EXTERNAL_SUCCESSOR'
            self.save()

    def delete_absent(self, route, read):
        try:
            status, _ = self.api.request('DELETE', route)
        except (ResponseLost, TimeoutError):
            status = None
        require(read() is None, f"Amane DELETE {route} 未确认，HTTP {status}，记录仍存在")
        require(status in (None, 204, 404), f"Amane DELETE {route} 返回意外 HTTP {status}")

    def cleanup(self):
        self.cleanup_tasks()
        if self.state.get('media') != 'ABSENT':
            try:
                if self.media_row() is not None:
                    self.delete_absent(self.media, self.media_row)
            except (OSError, ValueError):
                self.state['media'] = 'UNCONFIRMED'
                self.save()
                raise
            self.state['media'] = 'ABSENT'
            self.save()
        if 'metadata' not in self.state:
            outcome = self.cleanup_metadata()
            self.state.update(metadata=outcome, metadataReason=METADATA_REASONS[outcome])
            self.save()

    def cleanup_metadata(self):
        key = self.plan['meta']
        if key is None:
            return 'NOT_ASSOCIATED'
        if not self.state.get('mediaVerified'):
            return 'RETAINED_UNVERIFIED_MEDIA'
        require(self.media_row() is None, "Amane 目标媒体重新出现，保留元数据")
        route = f'metadata/{int(key)}'
        row = self.get(route)
        if row is None:
            return 'ABSENT'
        require(isinstance(row.get('metadata'), dict) and row['metadata'].get('id') == key
                and isinstance(row.get('files'), list), "Amane 元数据标识或文件列表无效")
        if row['files']:
            return 'RETAINED_SHARED'
        # Amane 0.28.0 can detach new references during its native DELETE.
        # A successful GET with files=[] cannot authorize that operation.
        return 'RETAINED_NO_ATOMIC_REBIND_GUARD'
