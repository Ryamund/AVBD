"""Create new isolated text assets through the production provenance producer API.

No pre-existing transaction is granted retrospectively. Paths stay in one owned
scratch. Real NTFS IDs/content and real copy events are used; no security mocks.
"""
from pathlib import Path
import os
import shutil

from deletion_ntfs import opened,content_sha,snapshot
from deletion_provenance import prepare,finish,event_file,write_event,read_event

def produce_text_paths(scratch,state,asset,provider,source,target,staged,original,content):
    scratch=Path(scratch).resolve()
    paths=[Path(p) for p in (source,target,staged,original)]
    if len(set(paths))!=4 or any(not p.resolve().is_relative_to(scratch) or p.exists() for p in paths):
        raise ValueError('Fixture must create four new paths within its owned scratch')
    if any(p.suffix!='.asset' for p in paths) or not Path(state).resolve().is_relative_to(scratch):
        raise ValueError('Fixture accepts only isolated text assets and state')
    source,target,staged,original=paths
    source.parent.mkdir(parents=True,exist_ok=True);source.write_bytes(content)
    if provider=='local-file':
        # A canonical original can be the source itself. It still has a real
        # object/content capture; no hardlink or same-byte identity fiction is
        # necessary for tests of copied staged/published assets.
        original=source
    else:
        original.parent.mkdir(parents=True,exist_ok=True);original.write_bytes(content)
    with opened(source,content=True) as (handle,identity):
        observed={**identity,'contentSha256':content_sha(handle,identity['size'])}
        events={}
        for role,destination in (('staged',staged),('published',target)):
            intent=prepare(asset,role,'verified-copy',observed,destination)
            path=event_file(state,asset,role);write_event(path,intent)
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,destination)
            completed=finish(intent,snapshot(destination));write_event(path,completed)
            if read_event(state,asset,role)!=completed:raise AssertionError('Production event roundtrip failed')
            events[role]=completed
        if provider=='local-file':
            origin=snapshot(original)
            if any(origin[k]!=observed[k] for k in ('fileId','size','contentSha256')):
                raise AssertionError('Selected original is not the registered object and version')
            origin.update(asset=asset,operation=events['staged']['operation'],capturedAt=events['staged']['preparedAt'])
            return original,origin
        return original,None
