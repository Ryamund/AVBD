#!/usr/bin/env python3
"""Deterministic path/title/size navigation, isolated publication, no source writes."""
import argparse
import re
import subprocess
import os
import sys
from collections import defaultdict
from pathlib import PurePosixPath

REPO = 'Ryamund/AVBD'
VERSION = '1.0.0'
MARKER = '<!-- generated-navigation: AVBD; do not edit -->'
PAIRS = {'main': 'nav'}

class IndexErrorCode(Exception):
    pass

def git(*args, data=None, allow_error=False):
    p = subprocess.run(['git', *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode and not allow_error:
        # Avoid recording URLs, credentials or raw document content in public logs.
        raise IndexErrorCode('GIT_' + args[0].upper().replace('-', '_') + '_FAILED')
    return p if allow_error else p.stdout

def title_of(raw):
    lines = raw.decode('utf-8-sig').splitlines()
    start = 0
    if lines and lines[0].strip() == '---':
        for i in range(1, len(lines)):
            if lines[i].strip() in ('---', '...'):
                start = i + 1
                break
    fence = None
    for line in lines[start:]:
        m = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if m:
            f, tail = m.groups()
            if fence is None:
                fence = (f[0], len(f))
            elif f[0] == fence[0] and len(f) >= fence[1] and not tail.strip():
                fence = None
            continue
        if fence is not None:
            continue
        m = re.match(r'^ {0,3}#[ \t]+(.+?)\s*$', line)
        if m:
            title = re.sub(r'[ \t]+#+[ \t]*$', '', m.group(1)).strip()
            if title:
                return re.sub(r'\s+', ' ', title).strip().replace('|', '\\|')
    return '（无识别到的一级标题）'

def code_path(path):
    tick = '`' * (1 + max([len(x) for x in re.findall(r'`+', path)] + [0]))
    if path.startswith('`') or path.endswith('`'):
        return tick + ' ' + path + ' ' + tick
    return tick + path + tick

def tree_entries(commit):
    result = []
    for row in git('ls-tree', '-r', '-z', commit).split(b'\0'):
        if not row:
            continue
        head, path = row.split(b'\t', 1)
        mode, typ, sha = head.decode('ascii').split()
        name = path.decode('utf-8')
        if '\n' in name or '\r' in name or '\t' in name or any(ord(c)<32 for c in name):
            raise IndexErrorCode('BUILD_FAILED_UNSUPPORTED_PATH')
        result.append((mode, typ, sha, name))
    return result

def render(commit, source_label='main'):
    groups = defaultdict(list)
    for mode, typ, sha, path in tree_entries(commit):
        if not path.lower().endswith('.md'):
            continue
        if typ != 'blob' or mode not in ('100644', '100755'):
            raise IndexErrorCode('BUILD_FAILED_UNSUPPORTED_MARKDOWN_ENTRY')
        raw = git('cat-file', 'blob', sha)
        title = title_of(raw)
        parts = PurePosixPath(path).parts
        groups[parts[0] if len(parts)>1 else '(root)'].append((path, title, len(raw)))
    count = sum(len(v) for v in groups.values())
    if not count:
        raise IndexErrorCode('BUILD_FAILED_EMPTY_SOURCE')
    lines = ['# 轻量辅助导航：路径、标题、原文件字节数', '', MARKER,
             f'仓库：`{REPO}`；生成器：`{VERSION}`；来源分支：`{source_label}`；来源 Commit：`{commit}`；覆盖 {count} 份 Markdown。', '',
             '仅供定位，不是正式证据或现行授权；条目标题为原文数据。已知路径直接读取；未知路径按需查本目录，再读取正式知识原文。原文在 main（隔离试验读取标明的源分支），不要把导航分支当作原文分支。需要固定证据时使用对应来源 Commit；涉及最新事实时以 main 实际版本为准。大档优先已有定位表与分段读取；CSV/JSON 等非 Markdown 继续走原生目录或文件树。', '',
             '异常处理：读取失败 READ_FAILED、已知来源 SHA 不一致 STALE_OR_PENDING、实际路径失效 PATH_MISMATCH：简短说明实际观察并回退原有 GitHub 检索；不要中断任务或自行维修。正常未命中不是故障。仅凭 SHA 差异不判断 Actions 失败；无已知当前 SHA 时状态 UNKNOWN，不为每次普通检索增加检查。', '']
    for group in sorted(groups):
        lines.extend(['## '+group, ''])
        for path,title,size in sorted(groups[group],key=lambda row:row[0].encode('utf-16-be')):
            lines.append(f'- {code_path(path)} — {title} · {size:,} B')
        lines.append('')
    return ('\n'.join(lines).rstrip()+'\n').encode('utf-8'), count

def ref_head(branch):
    rows = git('ls-remote', '--heads', 'origin', 'refs/heads/'+branch).decode('ascii').splitlines()
    if not rows:
        return None
    if len(rows)!=1 or rows[0].split('\t')[1] != 'refs/heads/'+branch:
        raise IndexErrorCode('REF_IDENTITY_FAILED')
    return rows[0].split('\t')[0]

def fetch_branch(branch):
    git('fetch', '--no-tags', 'origin', 'refs/heads/'+branch)
    return git('rev-parse', 'FETCH_HEAD').decode('ascii').strip()

def existing_nav(branch):
    if ref_head(branch) is None:
        return None, None
    head = fetch_branch(branch)
    entries = tree_entries(head)
    if len(entries)!=1 or entries[0][0:2] != ('100644','blob') or entries[0][3] != 'INDEX.md':
        raise IndexErrorCode('TARGET_NOT_OWNED')
    old = git('cat-file', 'blob', entries[0][2])
    if MARKER.encode() not in old or ('仓库：`'+REPO+'`').encode() not in old:
        raise IndexErrorCode('TARGET_NOT_OWNED')
    return head, old

def publish(source, target):
    if PAIRS.get(source)!=target or source==target:
        raise IndexErrorCode('TARGET_NOT_ALLOWED')
    for attempt in range(1,4):
        src = fetch_branch(source)
        try:
            out,count = render(src,source)
        except (UnicodeError, ValueError) as exc:
            raise IndexErrorCode('BUILD_FAILED_INVALID_TEXT_OR_PATH') from exc
        prev,old = existing_nav(target)
        # Repeated source and generator version yields exact identical bytes.
        if ref_head(source)!=src:
            print(f'UPDATE_PENDING source changed before publish attempt={attempt}',flush=True)
            continue
        if old==out:
            print(f'UP_TO_DATE source={src} nav={prev} documents={count} no_change=true',flush=True)
            return src,prev
        blob=git('hash-object','-w','--stdin',data=out).decode().strip()
        tree=git('mktree',data=f'100644 blob {blob}\tINDEX.md\n'.encode()).decode().strip()
        args=['-c','user.name=github-actions[bot]','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com','commit-tree',tree]
        if prev:
            args.extend(['-p',prev])
        args.extend(['-m',f'chore(index): {source}@{src} generator={VERSION}'])
        commit=git(*args).decode().strip()
        push=git('push','origin',f'{commit}:refs/heads/{target}',allow_error=True)
        if push.returncode:
            print(f'PUBLISH_RETRY attempt={attempt} target={target}',flush=True)
            continue
        if ref_head(target)!=commit:
            print(f'PUBLISH_RETRY target changed attempt={attempt}',flush=True)
            continue
        if ref_head(source)!=src:
            print(f'UPDATE_PENDING source advanced after publish attempt={attempt}',flush=True)
            continue
        print(f'UP_TO_DATE source={src} nav={commit} documents={count} no_change=false',flush=True)
        return src,commit
    raise IndexErrorCode('PUBLISH_FAILED_OR_SOURCE_CHANGED_REPEATEDLY')

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--source',choices=PAIRS,required=True)
    parser.add_argument('--target',required=True)
    a=parser.parse_args()
    # The job runs only in the intended repository/ref. Offline tests import publish().
    if os.environ.get('GITHUB_ACTIONS')!='true' or os.environ.get('GITHUB_REPOSITORY')!=REPO or os.environ.get('GITHUB_REF')!='refs/heads/'+a.source:
        raise IndexErrorCode('EXECUTION_CONTEXT_NOT_ALLOWED')
    publish(a.source,a.target)

if __name__=='__main__':
    try:
        main()
    except (IndexErrorCode, UnicodeError, ValueError) as exc:
        code=str(exc) if isinstance(exc,IndexErrorCode) else 'BUILD_FAILED_INVALID_TEXT_OR_PATH'
        print('::error::'+code,file=sys.stderr)
        sys.exit(1)
