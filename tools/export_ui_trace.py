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
console.log(JSON.stringify({pages:domainPages,actions:actions.map(a=>({...a,build:!!a.build})),collections}));"""
    return json.loads(subprocess.run(['node','--input-type=module','-e',script],cwd=ROOT,
                                    capture_output=True,text=True,check=True,timeout=20).stdout)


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


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();rows=build_trace();args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator='\n');writer.writeheader();writer.writerows(rows)
    print(json.dumps({'actions':sum(r['method']=='POST' for r in rows),'readers':sum(r['method']=='GET' for r in rows),
                      'all_pages_reachable':True,'all_routes_admitted':True,'query_fields_match_gateway':True,
                      'browser_execution_claimed':False}))


if __name__=='__main__':main()
