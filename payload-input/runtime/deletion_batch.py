"""Durable batch coordination and same-origin grouping for film deletion."""
import re
import uuid
from deletion_catalog import read,require


def group(catalog,plan):
    result=[]
    for key,row in catalog.rows.items():
        if row.get('hash')!=plan['hash'] or row.get('stage') in ('excluded','archived-user'):
            continue
        if catalog.tombstones.get(key,{}).get('mode') in ('delete','records'):
            continue
        try:
            film=catalog.film(key)
            result.append({k:film[k] for k in ('key','name','number','poster','source','target')})
        except (ValueError,OSError,KeyError):
            result.append(dict(key=key,name='归属待核实',number='',poster='',source=row.get('source',''),target=row.get('target','')))
    return result


def batch_preview(manager,keys,mode):
    from film_deletion import store
    keys=list(dict.fromkeys(keys))
    require(0<len(keys)<=500,'请选择 1 至 500 部影片')
    existing={t['plan']['key']:t for f in manager.tx.glob('*.json')
              if (t:=read(f,{})).get('confirmed') and 'children' not in t and t.get('phase')!='COMPLETED'}
    plans=[]
    for key in keys:
        require(key not in existing,'该影片已有待恢复事务，请从原事务重试')
        plans.append(manager.plan(key))
    uid=uuid.uuid4().hex
    children=[]
    for plan in plans:
        cid=uuid.uuid4().hex
        store(manager.tx/(cid+'.json'),dict(id=cid,plan=plan,mode=mode,phase='WAITING_CONFIRMATION',
              confirmed=False,done=[],log=[],released=0))
        children.append(cid)
    batch=dict(id=uid,mode=mode,phase='WAITING_CONFIRMATION',confirmed=False,children=children,
               paused=False)
    store(manager.tx/('batch-'+uid+'.json'),batch)
    return batch


def batch_run(manager,uid,confirm=False):
    from film_deletion import store,Manager
    require(re.fullmatch('[a-f0-9]{32}',uid),'无效批次')
    path=manager.tx/('batch-'+uid+'.json');batch=read(path,{})
    require(batch.get('id')==uid,'批次不存在')
    if batch['phase']=='COMPLETED':
        return batch
    children=[read(manager.tx/(cid+'.json'),{}) for cid in batch['children']]
    if not batch['confirmed']:
        require(confirm,'需要确认批次')
        # Validate every snapshot before authorizing the batch, without deleting anything.
        for child in children:
            require(manager.plan(child['plan']['key'])==child['plan'],'预览已变化，请重新打开')
            require(batch['mode']=='records' or not child['plan']['issues'],'存在归属不明的资产')
        batch['confirmed']=True
    batch.update(phase='RUNNING',paused=False);store(path,batch)
    for child in children:
        if (manager.tx/('pause-'+uid)).exists():
            batch.update(phase='PAUSED',paused=True);break
        if child['phase']=='COMPLETED':
            continue
        # The batch confirmation durably authorizes each original child transaction.
        child['confirmed']=True;store(manager.tx/(child['id']+'.json'),child)
        try:
            Manager(manager.c.cfg,manager.s).run(child['id'])
        except Exception as error:
            child.update(phase='PARTIAL_FAILURE',error=str(error));store(manager.tx/(child['id']+'.json'),child)
    if not batch['paused']:
        batch['phase']='COMPLETED' if all(read(manager.tx/(c+'.json'),{}).get('phase')=='COMPLETED'
                                         for c in batch['children']) else 'PARTIAL_FAILURE'
    store(path,batch)
    return batch
