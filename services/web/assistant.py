"""Deterministic Arabic explanations of authorized owner records, with citations.

This is a read-only evidence view. It runs no language model and accepts no
arbitrary prompt, provider URL, query language or client-supplied business facts.
"""
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from common.api import DomainError
from common.auth import Principal
from common.permissions import ROLE_PERMISSIONS
from services.herd.models import offset_datetime


PERMISSIONS = {'animal':'herd.read', 'alert':'tracking.read', 'health':'health.read',
               'period':'economics.read'}
SPECIES = {'goat':'الماعز','sheep':'الأغنام','cattle':'الأبقار'}
BASIS = {'measured':'قياس مسجّل','estimated':'تقدير مسجّل','unknown':'أساس غير معلوم'}


def protocol_error():
    return DomainError(503,'EVIDENCE_PROTOCOL_ERROR','تعذر مطابقة دليل المصدر ونطاقه.')


def scope_check(value, principal):
    if isinstance(value,dict):
        for key,item in value.items():
            if key=='farm_id' and item!=principal.farm_id or key=='tenant_id' and item!=principal.tenant_id:
                raise protocol_error()
            scope_check(item,principal)
    elif isinstance(value,list):
        for item in value:
            scope_check(item,principal)


async def explain(topic, farm_id, query, token, access_data, upstream):
    permission=PERMISSIONS.get(topic)
    if permission is None:
        raise DomainError(404,'EVIDENCE_VIEW_NOT_FOUND','عرض الدليل غير موجود.')
    authority=await access_data('POST','/v1/authorize',token=token,
                                body={'farm_id':farm_id,'permission':permission})
    names=('actor_id','tenant_id','farm_id','role')
    if (any(not isinstance(authority.get(k),str) or not authority[k] for k in names)
            or authority['farm_id']!=farm_id or authority['role'] not in ROLE_PERMISSIONS
            or permission not in ROLE_PERMISSIONS[authority['role']]):
        raise protocol_error()
    principal=Principal(*(authority[k] for k in names))
    evidence=[]; statements=[]; limitations=[]

    async def read(service,suffix,params=None):
        status,_headers,data=await upstream(service,'GET',
            '/v1/farms/'+quote(farm_id,safe='')+'/'+suffix,token=token,params=params)
        if status!=200:
            allowed=status if status in {401,403,404,409,422,429} else 503
            raise DomainError(allowed,'EVIDENCE_NOT_AVAILABLE','تعذر قراءة الدليل المأذون من مصدره.')
        if not isinstance(data,dict):
            raise protocol_error()
        scope_check(data,principal)
        return data

    def cite(service,kind,resource,at,source,fields,suffix,params=None):
        identifier='e'+str(len(evidence)+1)
        evidence.append({'id':identifier,'service':service,'resource_type':kind,
            'resource_id':resource,'observed_at':at,'source_reference':source,'fields':fields,
            'href':'/v1/livestock/'+suffix+'?'+urlencode({'farm_id':farm_id,**(params or {})})})
        return identifier

    def say(text,*ids):
        statements.append({'text_ar':text,'evidence_ids':list(ids)})

    if topic=='animal':
        aid=query['animal_id']; suffix='animals/'+quote(aid,safe='')
        animal=await read('herd',suffix)
        if animal.get('id')!=aid or animal.get('farm_id')!=farm_id:
            raise protocol_error()
        birth=animal.get('birth')
        if animal.get('species') not in SPECIES or not isinstance(birth,dict):
            raise protocol_error()
        ref=cite('herd','animal',aid,animal.get('recorded_at'),'animal_register',
            {key:animal.get(key) for key in ('tag','species','sex','birth','purpose','status','version')},suffix)
        say('الملف المسجّل من '+SPECIES[animal['species']]+'. هوية الحيوان ثابتة ولو تغيّر الوسم.',ref)
        if birth.get('mode')=='unknown':
            say('تاريخ الميلاد غير معلوم؛ لا يمكن استنتاج عمر محدد من هذا الملف.',ref)
        elif birth.get('mode')=='estimated':
            say('العمر تقديري وفق المصدر والمدى المحفوظين، وليس تاريخ ميلاد مقاسًا.',ref)
        weights=await read('herd',suffix+'/weights')
        rows=weights.get('items')
        if not isinstance(rows,list) or any(not isinstance(row,dict) or row.get('animal_id')!=aid or row.get('farm_id')!=farm_id for row in rows):
            raise protocol_error()
        if rows:
            try:
                ordered=sorted(rows,key=lambda row:(offset_datetime(row['observed_at']),row['id']))
            except (KeyError,ValueError,TypeError):
                raise protocol_error() from None
            latest=ordered[-1]
            basis=latest.get('measurement_basis','unknown')
            if basis not in BASIS or not isinstance(latest.get('quantity_kg'),str):
                raise protocol_error()
            ref=cite('herd','weight',latest['id'],latest['observed_at'],latest.get('source'),
                {key:latest.get(key) for key in ('quantity','unit','quantity_kg','method','measurement_basis','calibration_ref')},suffix+'/weights')
            say('آخر وزن متاح '+latest['quantity_kg']+' كغ، بتاريخ '+latest['observed_at']+'؛ '+BASIS[basis]+'.',ref)
            if basis!='measured':
                limitations.append('weight_not_measured')
            if len(ordered)>1 and offset_datetime(ordered[-2]['observed_at'])==offset_datetime(latest['observed_at']):
                limitations.append('multiple_weights_at_latest_instant')
                say('توجد قياسات متعددة في آخر وقت رصد؛ لا يختار هذا العرض واحدًا لحساب النمو.',ref)
        else:
            limitations.append('no_weight_observation')
            say('لا يوجد وزن مسجّل لهذا الحيوان؛ غياب القياس لا يعني وزنًا صفرًا.',ref)
    elif topic=='alert':
        aid=query['alert_id']; suffix='alerts/'+quote(aid,safe='')
        row=await read('tracking',suffix)
        if row.get('id')!=aid or row.get('farm_id')!=farm_id:
            raise protocol_error()
        review=row.get('latest_review') or {}
        if not isinstance(review,dict):
            raise protocol_error()
        if review and (review.get('alert_id')!=aid or review.get('farm_id')!=farm_id
                       or type(review.get('version')) is not int or review['version']!=row.get('version')
                       or not isinstance(review.get('id'),str) or not review['id']):
            raise protocol_error()
        fields={key:row.get(key) for key in ('animal_id','observation','status','version')}
        fields.update(review_outcome=review.get('outcome'),review_note=review.get('note'),
                      reviewed_at=review.get('reviewed_at'),clinical_diagnosis=None)
        ref=cite('tracking','alert',aid,row.get('observed_at'),row.get('source_reference'),fields,suffix)
        say('سبب المتابعة هو الملاحظة المسجّلة: '+str(row.get('observation','غير موثقة'))+'.',ref)
        say('الملاحظة ومراجعتها لا تثبتان تشخيصًا أو تنفيذ علاج.',ref)
        limitations.append('observation_is_not_diagnosis')
        if review:
            names={'uncertain':'لم تُحسم','false_positive':'إنذار غير صحيح','confirmed_observation':'تأكيد الملاحظة'}
            say('آخر مراجعة: '+names.get(review.get('outcome'),'غير معروفة')+'؛ وقتها '+str(review.get('reviewed_at'))+'.',ref)
    elif topic=='health':
        rid=query['record_id']; suffix='health/records/'+quote(rid,safe='')
        row=await read('herd',suffix)
        if row.get('id')!=rid or row.get('farm_id')!=farm_id:
            raise protocol_error()
        fields={key:row.get(key) for key in ('animal_id','kind','description','related_record_id','plan_id','case_id')}
        ref=cite('herd','clinical_record',rid,row.get('occurred_at'),row.get('source'),fields,suffix)
        say('النص المحفوظ في السجل المأذون: '+str(row.get('description','غير موثّق'))+'.',ref)
        say('هذا تفسير لسجل مصدره ظاهر؛ لا يضيف تشخيصًا أو جرعة أو حكم سلامة.',ref)
        limitations.append('record_is_not_new_clinical_advice')
    else:
        params={key:query[key] for key in ('from_at','until_at','revenue_basis')}
        row=await read('economics','reports/period',params)
        try:
            matched=(row.get('farm_id')==farm_id and row.get('revenue_basis')==params['revenue_basis']
                     and offset_datetime(row['from_at'])==offset_datetime(params['from_at'])
                     and offset_datetime(row['until_at'])==offset_datetime(params['until_at']))
        except (KeyError,ValueError,TypeError):
            matched=False
        if not matched:
            raise protocol_error()
        amounts=row.get('by_currency')
        if not isinstance(amounts,list) or any(not isinstance(item,dict) for item in amounts):
            raise protocol_error()
        fields={key:row.get(key) for key in ('from_at','until_at','revenue_basis','source_gaps',
            'last_confirmed_supply_sequence','unmatched_cost_corrections','completeness','corrections')}
        fields['by_currency']=[{key:item.get(key) for key in ('currency','recorded_revenue','confirmed_direct_expense','documented_contribution')} for item in amounts]
        fields['net_profit']=None
        ref=cite('economics','period_report',None,row.get('as_of'),'authorized_economic_projection',fields,'reports/period',params)
        say('يعرض التقرير '+('وقائع البيع' if params['revenue_basis']=='sale' else 'قيم الفواتير؛ وجود فاتورة لا يثبت تحصيلها')+' ضمن الفترة المختارة، مع فصل العملات.',ref)
        say('المصروف والمساهمة يعكسان الوقائع المؤكدة؛ اكتمال تكلفة الفترة غير مثبت، فلا يُعرض صافي ربح.',ref)
        limitations.append('not_net_profit')
        if not amounts:
            limitations.append('no_financial_evidence')
            say('لا توجد قيم مالية موثقة لهذه الفترة في التقرير؛ الفراغ لا يعني تكلفة أو إيرادًا صفرًا.',ref)
    return {'mode':'record_based_explanation','generation_used':False,'topic':topic,
            'farm_id':farm_id,'as_of':datetime.now(timezone.utc).isoformat(),
            'statements':statements,'evidence':evidence,'limitations':limitations,
            'authority':'live_owner_permissions','writes_performed':False}
