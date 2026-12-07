"""Optional read-only SAHOOL field-context adapter, isolated from business writes."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit, quote
from uuid import uuid4
import httpx
from fastapi import FastAPI, Request
from common.api import DomainError, bearer_token, install_errors
from common.correlation import current_correlation
from common.db import Database, canonical_json, fingerprint
from services.herd.models import offset_datetime

SCHEMA = Path(__file__).with_name('schema.sql').read_text()
SOURCE_COMMIT = '33e7022cdb8a9eb9a8cb8f6ce1efeb9b0b21591f'
UPSTREAM_PATH = '/api/v1/fields/{field_id}/ai-context-pack'
CONTEXT_FIELDS = ('weather_history', 'imagery_timeline', 'drawing_context', 'readiness')


def load_mapping(path):
    raw = Path(path).read_bytes()
    if len(raw) > 1024*1024:
        raise ValueError('Adapter mapping file is too large')
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {'version','mappings'} or value['version'] != 1 or not isinstance(value['mappings'], list):
        raise ValueError('Adapter requires explicit version 1 mappings')
    mappings = {}
    for row in value['mappings']:
        if not isinstance(row, dict) or set(row) != {'tenant_id','farm_id','sahool_tenant_id','sahool_field_id'}:
            raise ValueError('Invalid adapter mapping fields')
        if any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}',v) for v in row.values()):
            raise ValueError('Invalid adapter mapping identifier')
        key = (row['tenant_id'],row['farm_id'])
        if key in mappings:
            raise ValueError('Duplicate adapter scope mapping')
        mappings[key] = row
    return mappings


def credential(path):
    with Path(path).open('rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError('Adapter token must be a private regular file')
        value = stream.read(8193).decode('ascii').strip()
    if not re.fullmatch(r'[A-Za-z0-9._~-]{20,8192}',value):
        raise ValueError('Adapter bearer token has an invalid shape')
    return value


def origin(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path not in {'','/'} or parsed.query or parsed.fragment
                or '?' in value or '#' in value or '\\' in value or any(ord(c)<33 or ord(c)==127 for c in value)
                or parsed.port is not None and not 1<=parsed.port<=65535):
            raise ValueError('Invalid fixed adapter origin')
        if parsed.scheme == 'http' and parsed.hostname not in {'localhost','127.0.0.1','::1','sahool-platform'}:
            raise ValueError('Remote SAHOOL origin must use HTTPS')
    except (TypeError, ValueError) as error:
        raise ValueError('Invalid fixed adapter origin') from error
    return value.rstrip('/')


def create_app(db_path, access_client, *, sahool_url=None, mappings_file=None, token_file=None, transport=None, clock=None):
    db = Database(db_path)
    db.initialize(SCHEMA)
    configured = all((sahool_url,mappings_file,token_file))
    if any((sahool_url,mappings_file,token_file)) and not configured:
        raise ValueError('SAHOOL_URL, mapping and token file must be configured together')
    base = origin(sahool_url) if configured else None
    mappings = load_mapping(mappings_file) if configured else {}
    if configured:
        credential(token_file)  # Fail closed at startup; reread for explicit rotation.
    app = FastAPI(title='Optional SAHOOL adapter',version='9.0.0')
    install_errors(app)
    app.state.database = db

    def now():
        value = (clock or (lambda:datetime.now(timezone.utc)))()
        value = offset_datetime(value) if isinstance(value,str) else value
        if value.utcoffset() is None:
            raise RuntimeError('Adapter clock must be timezone aware')
        return value.astimezone(timezone.utc)

    def cached(p,digest):
        with closing(db.connect(principal=p)) as con:
            row = con.execute('SELECT s.* FROM adapter_snapshots s JOIN adapter_authorizations a '
                              'ON a.tenant_id=s.tenant_id AND a.farm_id=s.farm_id AND a.mapping_hash=s.mapping_hash '
                              'WHERE s.tenant_id=? AND s.farm_id=? AND s.mapping_hash=? AND a.eligible=1 '
                              'ORDER BY s.fetched_at DESC,s.id DESC LIMIT 1',(p.tenant_id,p.farm_id,digest)).fetchone()
        if row:
            age = int((now()-offset_datetime(row['fetched_at'])).total_seconds())
            if 0<=age<=86400:
                return {**json.loads(row['body_json']), 'status':'cached_stale','stale':True,
                        'cache_age_seconds':age,'reason':'upstream_unavailable'}
        return {'available':False,'status':'unavailable','stale':None,'context':None,'reason':'upstream_unavailable'}

    def begin_refresh(p,digest):
        with db.transaction(principal=p) as con:
            row=con.execute('SELECT request_sequence FROM adapter_authorizations WHERE tenant_id=? AND farm_id=? AND mapping_hash=?',
                            (p.tenant_id,p.farm_id,digest)).fetchone()
            sequence=row['request_sequence']+1 if row else 1
            if row:
                con.execute('UPDATE adapter_authorizations SET request_sequence=? WHERE tenant_id=? AND farm_id=? AND mapping_hash=?',
                            (sequence,p.tenant_id,p.farm_id,digest))
            else:
                con.execute('INSERT INTO adapter_authorizations VALUES(?,?,?,?,?,?,?)',
                            (p.tenant_id,p.farm_id,digest,0,now().isoformat(),1,0))
            return sequence

    def eligibility(con,p,digest,allowed,sequence):
        row=con.execute('SELECT decision_sequence FROM adapter_authorizations WHERE tenant_id=? AND farm_id=? AND mapping_hash=?',
                        (p.tenant_id,p.farm_id,digest)).fetchone()
        if row['decision_sequence']>sequence:
            return False
        con.execute('UPDATE adapter_authorizations SET eligible=?,checked_at=?,decision_sequence=? '
                    'WHERE tenant_id=? AND farm_id=? AND mapping_hash=?',
                    (1 if allowed else 0,now().isoformat(),sequence,p.tenant_id,p.farm_id,digest))
        return True

    def revoke_cache(p,digest,sequence):
        with db.transaction(principal=p) as con:
            eligibility(con,p,digest,False,sequence)

    @app.get('/health/live')
    async def live():
        return {'status':'live','service':'sahool-adapter'}

    @app.get('/health/ready')
    async def ready():
        try:
            db.require_schema(SCHEMA)
        except Exception as error:
            raise DomainError(503,'DATABASE_NOT_READY','قاعدة محوّل سهول غير جاهزة.') from error
        return {'status':'ready','service':'sahool-adapter','configured':configured,'dependency':'optional'}

    @app.get('/v1/farms/{farm_id}/context')
    async def context(farm_id:str,request:Request):
        p = await access_client.authorize(bearer_token(request),farm_id,'herd.read')
        if p.farm_id != farm_id:
            raise DomainError(503,'ACCESS_PROTOCOL_ERROR','تعذر التحقق من نطاق المزرعة.')
        if not configured:
            return {'available':False,'status':'unconfigured','stale':None,'context':None}
        mapping = mappings.get((p.tenant_id,p.farm_id))
        if mapping is None:
            raise DomainError(404,'SAHOOL_MAPPING_NOT_FOUND','لا يوجد ربط معتمد لهذه المزرعة.')
        digest = fingerprint({'origin':base,'mapping':mapping,'contract':SOURCE_COMMIT})
        sequence = begin_refresh(p,digest)
        try:
            headers = {'Authorization':'Bearer '+credential(token_file)}
        except (OSError,ValueError,UnicodeError) as error:
            revoke_cache(p,digest,sequence)
            raise DomainError(503,'SAHOOL_CREDENTIAL_UNAVAILABLE','تعذر قراءة بيانات الربط؛ راجع المسؤول.') from error
        if current_correlation.get():
            headers['X-Correlation-ID'] = current_correlation.get()
        path = UPSTREAM_PATH.format(field_id=quote(mapping['sahool_field_id'],safe=''))
        try:
            async with asyncio.timeout(7):
                async with httpx.AsyncClient(base_url=base,transport=transport,timeout=5,trust_env=False,follow_redirects=False) as client:
                    async with client.stream('GET',path,headers=headers,params={'days':30,'include_events':'false'}) as response:
                        if response.status_code in {500,502,503,504}:
                            return cached(p,digest)
                        if response.status_code != 200:
                            revoke_cache(p,digest,sequence)
                            raise DomainError(502,'SAHOOL_ACCESS_REJECTED','لم يسمح المصدر بقراءة السياق؛ لم تُعرض نسخة محفوظة.')
                        raw = bytearray()
                        async for part in response.aiter_bytes(chunk_size=8192):
                            raw.extend(part)
                            if len(raw)>262144:
                                raise DomainError(502,'SAHOOL_PROTOCOL_ERROR','استجابة المصدر تجاوزت الحد المسموح.')
                        value = json.loads(raw)
            if (not isinstance(value,dict) or value.get('tenant_id') != mapping['sahool_tenant_id']
                    or value.get('field_id') != mapping['sahool_field_id']):
                revoke_cache(p,digest,sequence)
                raise DomainError(502,'SAHOOL_SCOPE_MISMATCH','لم يتطابق نطاق السياق مع الربط المعتمد.')
            generated = offset_datetime(value['generated_at'])
            if (generated-now()).total_seconds()>60:
                raise ValueError('Future source timestamp')
            context_data = {}
            for name in CONTEXT_FIELDS:
                item = value.get(name)
                if item is not None and not isinstance(item,dict):
                    raise ValueError('Invalid context block')
                context_data[name] = item  # Absent evidence stays null; no invented zero.
            result = {'id':str(uuid4()),'available':True,'status':'current_response','stale':False,
                      'cache_age_seconds':0,'farm_id':farm_id,'source':'sahool',
                      'source_field_id':mapping['sahool_field_id'],'source_generated_at':value['generated_at'],
                      'fetched_at':now().isoformat(),'source_contract_commit':SOURCE_COMMIT,
                      'context':context_data,'measurement_freshness':'see_each_source_observation'}
            with db.transaction(principal=p) as con:
                if not eligibility(con,p,digest,True,sequence):
                    raise DomainError(503,'SAHOOL_REFRESH_SUPERSEDED','وصل قرار أحدث من المصدر؛ أعد تحديث السياق.')
                con.execute('INSERT INTO adapter_snapshots VALUES(?,?,?,?,?,?)',
                            (result['id'],p.tenant_id,p.farm_id,digest,result['fetched_at'],canonical_json(result)))
            return result
        except (httpx.HTTPError,TimeoutError):
            return cached(p,digest)
        except (ValueError,TypeError,KeyError,UnicodeError,RecursionError) as error:
            revoke_cache(p,digest,sequence)
            raise DomainError(502,'SAHOOL_PROTOCOL_ERROR','تعذر التحقق من سياق المصدر؛ لم تُعرض نسخة محفوظة.') from error

    return app
