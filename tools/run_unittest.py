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
from tools.atomic_publish import publish_files


def flatten(suite):
    for item in suite:
        if isinstance(item,unittest.TestSuite):yield from flatten(item)
        else:yield item


class RecordedResult(unittest.TextTestResult):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.records={};self.fixture_records=[];self.events=[];self.subtest_counts={'total':0,'passed':0,'failed':0,'errors':0}

    def startTest(self,test):
        super().startTest(test)
        self.records[test.id()]={'id':test.id(),'status':'running','started':time.perf_counter(),'messages':[]}
        self.events.append({'event':'start','id':test.id(),'at':datetime.now(timezone.utc).isoformat()})

    def mark(self,test,status,details=None):
        item=self.records.get(test.id())
        if item is None:
            # unittest reports class/module fixtures without startTest/stopTest.
            # Keep each callback: several class cleanups can share the same id.
            if status=='passed':
                status='error';details='Success reported without startTest'
            self.fixture_records.append({'id':test.id(),'status':status,'seconds':0,
                                         'messages':[details] if details else []})
            self.events.append({'event':'fixture','id':test.id(),'status':status,
                                'index':len(self.fixture_records)})
            return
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


def count_records(records):
    counts={name:sum(r['status']==status for r in records) for name,status in [('passed','passed'),('failed','failed'),('errors','error'),('skipped','skipped')]}
    counts['total']=len(records)
    not_run=sum(row['status']=='not_run' for row in records)
    if not_run:counts['not_run']=not_run
    return counts


def junit_suite(name,records,synthetic_class=None):
    counts=count_records(records)
    suite_xml=ET.Element('testsuite',name=name,tests=str(counts['total']),failures=str(counts['failed']),
                         errors=str(counts['errors']+counts.get('not_run',0)),skipped=str(counts['skipped']))
    for index,row in enumerate(records,1):
        if synthetic_class:classname,case_name=synthetic_class,f'{row["id"]} [{index}]'
        else:classname,case_name=row['id'].rsplit('.',1)
        case=ET.SubElement(suite_xml,'testcase',classname=classname,name=case_name,time=f'{row["seconds"]:.6f}')
        if row['status']!='passed':
            tag={'failed':'failure','error':'error','skipped':'skipped','not_run':'error'}[row['status']]
            attributes={'type':'not_run'} if row['status']=='not_run' else {}
            ET.SubElement(case,tag,attributes).text='\n'.join(row['messages'])
    return suite_xml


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
    bundle=[junit,*(junit.with_suffix(suffix) for suffix in ('.events.jsonl','.catalog.txt','.summary.json'))]
    if any(os.path.lexists(path) for path in bundle):parser.error('Evidence path already exists; choose a fresh run')
    junit.parent.mkdir(parents=True,exist_ok=True)
    result=unittest.TextTestRunner(verbosity=2,resultclass=RecordedResult).run(suite)
    missing=[i for i in ids if i not in result.records]
    unexpected=[i for i in result.records if i not in set(ids)]
    incomplete=[i for i,row in result.records.items() if 'seconds' not in row]
    for i in incomplete:
        row=result.records[i]
        row['seconds']=time.perf_counter()-row.pop('started')
        row['status']='error';row['messages'].append('Missing stopTest: method did not complete its lifecycle')
        result.events.append({'event':'incomplete','id':i,'status':'error'})
    records=[result.records[i] if i in result.records else
             {'id':i,'status':'not_run','seconds':0,'messages':['Collected method never received startTest; it was not executed.']}
             for i in ids]
    result.events.extend({'event':'not_run','id':i,'status':'not_run'} for i in missing)
    matches=not (missing or unexpected or incomplete)
    if not matches:print('Execution/catalog mismatch; see reported unexecuted or incomplete methods',file=sys.stderr)
    counts=count_records(records)
    suite_xml=junit_suite('livestock-unittest',records)
    extra_suites=[]
    if result.fixture_records:
        extra_suites.append(junit_suite('livestock-unittest-fixtures',result.fixture_records,'unittest.fixtures'))
    if unexpected:
        extra_suites.append(junit_suite('livestock-unittest-uncatalogued',[
            {'id':i,'status':'error','seconds':result.records[i]['seconds'],
             'messages':['Method executed outside the collected catalog.',json.dumps(result.records[i])]}
            for i in unexpected],'unittest.uncatalogued'))
    if extra_suites:
        suites=[suite_xml,*extra_suites]
        suite_xml=ET.Element('testsuites',**{name:str(sum(int(s.get(name)) for s in suites))
                                           for name in ['tests','failures','errors','skipped']})
        suite_xml.extend(suites)
    report=ET.tostring(suite_xml,encoding='utf-8',xml_declaration=True)
    events=''.join(json.dumps(e,ensure_ascii=False)+'\n' for e in result.events).encode()
    catalog='\n'.join(ids)+'\n'
    summary={'runner':'unittest','test_counts':counts,'subtest_counts_separate':result.subtest_counts,
             'catalog_sha256':hashlib.sha256(catalog.encode()).hexdigest(),'catalog_matches_execution':matches,
             'pytest_events_claimed':False,'production_accepted':False}
    if result.fixture_records or not matches:
        summary['execution_counts']={'collected':len(ids),'started':len(result.records),'completed':len(result.records)-len(incomplete)}
        summary['execution_discrepancy']={'not_started':missing,'incomplete':incomplete,'unexpected':unexpected}
    if result.fixture_records:
        summary['fixture_counts_separate']=count_records(result.fixture_records)
        summary['fixture_results']=result.fixture_records
    if unexpected:summary['unexpected_results']=[result.records[i] for i in unexpected]
    contents={junit:report,bundle[1]:events,bundle[2]:catalog.encode()}
    # The summary binds the set; the JUnit report is linked last as its commit marker.
    summary['bundle_sha256']={path.name:hashlib.sha256(data).hexdigest() for path,data in contents.items()}
    contents[bundle[3]]=(json.dumps(summary,ensure_ascii=False,indent=2)+'\n').encode()
    publish_files(contents,commit=junit)
    print(json.dumps(summary,ensure_ascii=False))
    return 0 if result.wasSuccessful() and matches and not result.fixture_records and not counts['skipped'] and not counts['failed'] and not counts['errors'] else 1


if __name__=='__main__':raise SystemExit(main())
