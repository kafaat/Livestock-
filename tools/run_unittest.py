"""Run the actual unittest catalog once and record strict JUnit plus method events.

This adapter is for unittest, not pytest. It does not claim pytest event
reconciliation. Unified Local Lab records the command, source and report hashes.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import unittest
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def flatten(suite):
    for item in suite:
        if isinstance(item,unittest.TestSuite):yield from flatten(item)
        else:yield item


class RecordedResult(unittest.TextTestResult):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.records={};self.events=[];self.subtest_counts={'total':0,'passed':0,'failed':0,'errors':0}

    def startTest(self,test):
        super().startTest(test)
        self.records[test.id()]={'id':test.id(),'status':'running','started':time.perf_counter(),'messages':[]}
        self.events.append({'event':'start','id':test.id(),'at':datetime.now(timezone.utc).isoformat()})

    def mark(self,test,status,details=None):
        item=self.records[test.id()]
        if item['status']!='error' or status=='error':item['status']=status
        if details:item['messages'].append(details)

    def addSuccess(self,test):
        super().addSuccess(test);self.mark(test,'passed')

    def addFailure(self,test,err):
        super().addFailure(test,err);self.mark(test,'failed',self._exc_info_to_string(err,test))

    def addError(self,test,err):
        super().addError(test,err);self.mark(test,'error',self._exc_info_to_string(err,test))

    def addSkip(self,test,reason):
        super().addSkip(test,reason);self.mark(test,'skipped',reason)

    def addExpectedFailure(self,test,err):
        super().addExpectedFailure(test,err);self.mark(test,'failed','Unexpected expected-failure policy')

    def addUnexpectedSuccess(self,test):
        super().addUnexpectedSuccess(test);self.mark(test,'failed','Unexpected success is not a clean gate')

    def addSubTest(self,test,subtest,err):
        super().addSubTest(test,subtest,err)
        self.subtest_counts['total']+=1
        if err is None:status='passed'
        elif issubclass(err[0],test.failureException):status='failed'
        else:status='errors'
        self.subtest_counts[status]+=1
        if err:self.mark(test,'error' if status=='errors' else 'failed',self._exc_info_to_string(err,test))
        self.events.append({'event':'subtest','id':test.id(),'subtest':str(subtest),'status':status})

    def stopTest(self,test):
        item=self.records[test.id()];item['seconds']=time.perf_counter()-item.pop('started')
        if item['status']=='running':item['status']='error';item['messages'].append('No terminal test status')
        self.events.append({'event':'finish','id':test.id(),'status':item['status'],'seconds':item['seconds']})
        super().stopTest(test)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--catalog',action='store_true');parser.add_argument('--junit',type=Path)
    parser.add_argument('--module',action='append',dest='modules',help='Run only these named modules for an affected-component gate.')
    args=parser.parse_args()
    suite=(unittest.defaultTestLoader.loadTestsFromNames(args.modules) if args.modules else
           unittest.defaultTestLoader.discover(str(ROOT/'tests'),pattern='test_*.py',top_level_dir=str(ROOT)))
    ids=[t.id() for t in flatten(suite)]
    if not ids or len(ids)!=len(set(ids)) or any('_FailedTest' in i for i in ids):
        print('Collection failed or duplicated: '+json.dumps(ids),file=sys.stderr);return 2
    if args.catalog:
        print('\n'.join(ids));return 0
    junit=args.junit or (Path(os.environ['PORTABLE_CI_LAB_JUNIT_XML']) if 'PORTABLE_CI_LAB_JUNIT_XML' in os.environ else None)
    if junit is None:
        parser.error('Provide --junit or run through Unified Local Lab')
    if junit.exists():parser.error('Evidence path already exists; choose a fresh run')
    junit.parent.mkdir(parents=True,exist_ok=True)
    result=unittest.TextTestRunner(verbosity=2,resultclass=RecordedResult).run(suite)
    if set(result.records)!=set(ids):
        print('Execution/catalog mismatch',file=sys.stderr);return 2
    records=[result.records[i] for i in ids]
    counts={name:sum(r['status']==status for r in records) for name,status in [('passed','passed'),('failed','failed'),('errors','error'),('skipped','skipped')]}
    counts['total']=len(ids)
    suite_xml=ET.Element('testsuite',name='livestock-v6-unittest',tests=str(counts['total']),failures=str(counts['failed']),errors=str(counts['errors']),skipped=str(counts['skipped']))
    for row in records:
        classname,name=row['id'].rsplit('.',1)
        case=ET.SubElement(suite_xml,'testcase',classname=classname,name=name,time=f'{row["seconds"]:.6f}')
        if row['status']!='passed':
            tag={'failed':'failure','error':'error','skipped':'skipped'}[row['status']]
            ET.SubElement(case,tag).text='\n'.join(row['messages'])
    ET.ElementTree(suite_xml).write(junit,encoding='utf-8',xml_declaration=True)
    junit.with_suffix('.events.jsonl').write_text(''.join(json.dumps(e,ensure_ascii=False)+'\n' for e in result.events))
    catalog='\n'.join(ids)+'\n';junit.with_suffix('.catalog.txt').write_text(catalog)
    summary={'runner':'unittest','test_counts':counts,'subtest_counts_separate':result.subtest_counts,
             'catalog_sha256':hashlib.sha256(catalog.encode()).hexdigest(),'catalog_matches_execution':True,
             'pytest_events_claimed':False,'production_accepted':False}
    junit.with_suffix('.summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(summary,ensure_ascii=False))
    return 0 if result.wasSuccessful() and not counts['skipped'] and not counts['failed'] and not counts['errors'] else 1


if __name__=='__main__':raise SystemExit(main())
