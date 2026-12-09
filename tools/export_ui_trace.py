"""Bind every declared Arabic workbench action/read to the actual bounded BFF contract.

This inventory is source evidence. It does not claim that every route was exercised
in a browser, nor that OpenAPI describes every dynamic authorization requirement.
"""
import argparse
import csv
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def signature(path):
    return re.sub(r'\{\$?\w+\}','{}',path.strip('/'))


def catalog():
    script="""import {actions,collections,domainPages} from './services/web/static/workbench.mjs';
const sample=f=>f.kind==='array'?[Object.fromEntries(f.fields.filter(x=>x.required||x.nullable||x.kind==='boolean').map(x=>[x.name,x.nullable&&!x.required?null:sample(x)]))]:f.kind==='object'?Object.fromEntries(f.fields.filter(x=>x.required||x.nullable||x.kind==='boolean').map(x=>[x.name,x.nullable&&!x.required?null:sample(x)])):f.kind==='file'?{content_base64:'eA==',media_type:'text/plain'}:f.kind==='multiselect'?[f.options[0][0]]:f.kind==='select'?f.options[0][0]:f.kind==='boolean'?false:'1';
function wire(a){const raw=Object.fromEntries(a.fields.filter(f=>f.required||f.nullable||f.kind==='boolean').map(f=>[f.name,f.nullable&&!f.required?null:sample(f)]));let body=Object.fromEntries(Object.entries(raw).filter(([k])=>!k.startsWith('$')));if(body.file){body={...body,...body.file};delete body.file;}if(a.build)body=a.build(body,{pathValues:raw});return body;}
console.log(JSON.stringify({pages:domainPages,actions:actions.map(a=>({...a,build:!!a.build,wire_sample:wire(a),wire_required_fields:Object.keys(wire(a))})),collections}));"""
    return json.loads(subprocess.run(['node','--input-type=module','-e',script],cwd=ROOT,
                                    capture_output=True,text=True,check=True,timeout=20).stdout)


def nested_required_errors(schema, value, root=None, path=''):
    """Check required keys recursively, without pretending synthetic values are valid."""
    root = schema if root is None else root
    if '$ref' in schema:
        target = root
        for key in schema['$ref'][2:].split('/'):
            target = target[key]
        return nested_required_errors(target, value, root, path)
    if 'anyOf' in schema:
        candidates = [nested_required_errors(x, value, root, path) for x in schema['anyOf']
                      if x.get('type') != 'null' or value is None]
        return min(candidates, key=len) if candidates else [path]
    if isinstance(value, dict):
        errors = [f'{path}.{k}' for k in schema.get('required', []) if k not in value]
        for k, v in value.items():
            if k in schema.get('properties', {}):
                errors.extend(nested_required_errors(schema['properties'][k], v, root, f'{path}.{k}'))
        return errors
    if isinstance(value, list) and 'items' in schema:
        return [e for i,v in enumerate(value) for e in nested_required_errors(schema['items'],v,root,f'{path}[{i}]')]
    return []


def build_trace():
    from services.web.contracts import ROUTES
    values=catalog();rows=[]
    for kind in ('actions','collections'):
        for item in values[kind]:
            if item['page'] not in values['pages']:raise ValueError('Unreachable UI page: '+item['id'])
            route=next((r for r in ROUTES if signature(r.suffix)==signature(item['path'])),None)
            if route is None or (kind=='actions' and not route.command) or (kind=='collections' and not route.read):
                raise ValueError('Unadmitted UI operation: '+item['id'])
            fields=item.get('queryfields',item.get('fields',[]))
            input_fields=[f['name'] for f in fields]
            if kind=='collections' and set(route.query)!=set(name for name in input_fields if not name.startswith('$')):
                raise ValueError('Read filters disagree with gateway: '+item['id'])
            if kind=='actions':
                missing={name for name,field in route.command.model_fields.items() if field.is_required()}-set(item['wire_required_fields'])
                if missing:raise ValueError('Missing required write fields: '+item['id']+': '+', '.join(sorted(missing)))
                nested=nested_required_errors(route.command.model_json_schema(),item['wire_sample'])
                if nested:raise ValueError('Missing nested write fields: '+item['id']+': '+', '.join(nested))
            rows.append({'ui_id':item['id'],'title_ar':item['title'],'page':item['page'],
                'method':'POST' if kind=='actions' else 'GET','public_route':'/v1/livestock'+item['path'],
                'legacy_route':'/api/farms/{farm_id}'+item['path'],'owner':route.service,
                'permission':';'.join([item['permission'],*item.get('permissions',[])]),
                'ui_fields':';'.join(input_fields),'owner_model':
                route.command.__module__+'.'+route.command.__name__ if kind=='actions' else '',
                'owner_fields':';'.join(route.command.model_fields) if kind=='actions' else ';'.join(route.query),
                'wire_transform':'explicit build function' if item.get('build') else 'typed fields',
                'paging':item.get('paging') or '', 'evidence_scope':'SOURCE_CONTRACT_VERIFIED'})
    return rows


# Explicit source witnesses for bespoke UI paths outside the workbench catalog.
# A missing witness is not proof that an API has no external consumer.
DIRECT_UI = {
    ('GET','animals'): ('app.mjs', "const suffixes=['/animals'"),
    ('GET','feed-lots'): ('app.mjs', "'/feed-lots','/feed-issues','/cost-summary'"),
    ('GET','feed-issues'): ('app.mjs', "'/feed-lots','/feed-issues','/cost-summary'"),
    ('GET','cost-summary'): ('app.mjs', "'/feed-lots','/feed-issues','/cost-summary'"),
    ('POST','animals'): ('app.mjs', 'path: `${base}/animals`'),
    ('POST','feed-lots'): ('app.mjs', 'path: `${base}/feed-lots`'),
    ('POST','feed-issues'): ('app.mjs', 'path: `${base}/feed-issues`'),
    ('POST','feed-issues/{issue_id}/void'): ('app.mjs', 'path: `${base}/feed-issues/${encodeURIComponent(context.issueId)}/void`'),
    ('GET','attachments/{attachment_id}'): ('workbench.mjs', "link.href=ctx.base+'/attachments/'"),
}


def build_reverse_trace():
    from services.web.contracts import ROUTES
    used={}
    for row in build_trace():
        key=(row['method'],signature(row['public_route'].removeprefix('/v1/livestock')))
        used.setdefault(key,[]).append(row['ui_id'])
    rows=[]
    for route in ROUTES:
        for method, enabled in [('GET',route.read),('POST',route.command)]:
            if not enabled:continue
            ids=used.get((method,signature(route.suffix)),[])
            witness=DIRECT_UI.get((method,route.suffix))
            status='NO_UI_CONSUMER_PROVEN'; evidence=''
            if ids:status='CATALOG_SOURCE';evidence=';'.join(ids)
            elif witness:
                file,needle=witness
                path=ROOT/'services/web/static'/file
                lines=path.read_text().splitlines()
                matches=[str(i) for i,line in enumerate(lines,1) if needle in line]
                if matches:status='DIRECT_UI_SOURCE';evidence=str(path.relative_to(ROOT))+':'+','.join(matches)
            if status=='NO_UI_CONSUMER_PROVEN' and route.upstream:
                target=next((r for r in ROUTES if r.suffix==route.upstream and r.service==route.service
                             and not r.upstream and (r.read if method=='GET' else r.command)),None)
                if target and target.query==route.query and target.required_query==route.required_query and target.binary==route.binary and (method=='GET' or target.command is route.command):
                    status='COMPATIBILITY_ALIAS';evidence='services/web/contracts.py -> /'+target.suffix
            rows.append(dict(method=method,route='/'+route.suffix,owner=route.service,status=status,evidence=evidence))
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--reverse',action='store_true');args=parser.parse_args();rows=build_reverse_trace() if args.reverse else build_trace();args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator='\n');writer.writeheader();writer.writerows(rows)
    if args.reverse:
        from collections import Counter
        print(json.dumps(dict(Counter(r['status'] for r in rows))));return
    print(json.dumps({'actions':sum(r['method']=='POST' for r in rows),'readers':sum(r['method']=='GET' for r in rows),
                      'all_pages_reachable':True,'all_routes_admitted':True,'query_fields_match_gateway':True,
                      'browser_execution_claimed':False}))


if __name__=='__main__':main()
