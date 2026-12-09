"""Inventory BFF-to-owner operations; source contracts, not live calls."""
import csv
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.export_contracts import build_contracts
from tools.export_ui_trace import signature
from services.web.contracts import ROUTES


def build_internal_trace():
    specs=build_contracts()
    rows=[]
    for route in ROUTES:
        if route.service=='web':
            continue
        target='/v1/farms/{farm_id}/'+(route.upstream or route.suffix)
        for method, enabled in [('get',route.read),('post',route.command)]:
            if not enabled: continue
            matches=[p for p,ops in specs[route.service]['paths'].items()
                     if signature(p)==signature(target) and method in ops]
            rows.append(dict(consumer="web",owner=route.service,method=method.upper(),gateway=route.suffix,
                             target=target,query_fields='',status='OWNER_CONTRACT_MATCH' if len(matches)==1 else 'UNRESOLVED'))
    # Explicit inventory of the finite Economics owner reads. Collection
    # pagination is supplied by CoreEvidenceClient._collection.
    direct = [
        ('herd','grazing/plans',('limit','offset')),
        ('herd','groups/{group_id}/snapshot',('as_of',)),
        ('herd','milk/sessions',('limit','offset')),
        ('herd','grazing/assignments',('limit','offset')),
        ('herd','tasks',('limit','offset')),
        ('herd','tasks/{task_id}/executions',('limit','offset')),
        ('herd','milk/sessions/{session_id}/reconciliation',()),
        ('herd','animals/{animal_id}',()),
        ('herd','animals/{animal_id}/growth',('first_weight_id','last_weight_id')),
        ('operations','production-evidence',('from_at','until_at','animal_id','group_id')),
    ]
    for owner,suffix,query in direct:
        target='/v1/farms/{farm_id}/'+suffix
        matches=[ops['get'] for p,ops in specs[owner]['paths'].items()
                 if signature(p)==signature(target) and 'get' in ops]
        valid=False
        if len(matches)==1:
            params=[p for p in matches[0].get('parameters',[]) if p['in']=='query']
            valid=({p['name'] for p in params if p.get('required')} <= set(query)
                   <= {p['name'] for p in params})
        rows.append(dict(consumer='economics',owner=owner,method='GET',gateway='',
                         target=target,query_fields=';'.join(query),
                         status='OWNER_CONTRACT_MATCH' if valid else 'UNRESOLVED'))
    # Explicit source inventory; shared client calls are counted per consumer.
    farm='/v1/farms/{farm_id}/'
    additional=[
        ('web','access','GET','/v1/session',()),
        ('web','access','POST','/v1/login',()),
        ('web','access','POST','/v1/logout',()),
        ('web','access','GET','/v1/oidc/config',()),
        ('web','access','POST','/v1/oidc/start',()),
        ('web','access','POST','/v1/oidc/callback',()),
        ('herd','access','GET',farm+'members/{user_id}',()),
        ('herd','tracking','GET',farm+'alerts/{alert_id}',()),
        ('tracking','herd','GET',farm+'animals/{animal_id}',()),
        ('tracking','herd','GET',farm+'boundaries/{boundary_id}/at',('at',)),
        ('tracking','herd','GET',farm+'shared/animals',('limit',)),
        ('operations','herd','GET',farm+'animals/{animal_id}',()),
        ('operations','herd','GET',farm+'groups/{group_id}/snapshot',('as_of',)),
        ('operations','herd','GET',farm+'health/records/{record_id}',()),
    ]
    additional.extend((consumer,'access','POST','/v1/authorize',())
                      for consumer in ('herd','operations','tracking','economics','adapter'))
    additional.extend((consumer,'economics','POST','/internal/v1/events',())
                      for consumer in ('herd','operations','tracking'))
    for consumer,owner,method,target,query in additional:
        matches=[ops[method.lower()] for path,ops in specs[owner]['paths'].items()
                 if signature(path)==signature(target) and method.lower() in ops]
        valid=False
        if len(matches)==1:
            params=[p for p in matches[0].get('parameters',[]) if p['in']=='query']
            valid=({p['name'] for p in params if p.get('required')} <= set(query)
                   <= {p['name'] for p in params})
        rows.append(dict(consumer=consumer,owner=owner,method=method,gateway='',target=target,
                         query_fields=';'.join(query),status='OWNER_CONTRACT_MATCH' if valid else 'UNRESOLVED'))
    return rows

if __name__=='__main__':
    rows=build_internal_trace()
    writer=csv.DictWriter(sys.stdout,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    if any(r['status']=='UNRESOLVED' for r in rows):sys.exit(1)
