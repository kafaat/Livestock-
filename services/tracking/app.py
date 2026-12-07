"""Independent tracking, historical device assignment and observation review.

No device vendor is implicitly qualified for physical control. Operator imports
are explicitly identified; a fresh location never proves animal health or motion.
"""
from contextlib import closing
from datetime import datetime, timezone
import asyncio
import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Query
from fastapi.responses import JSONResponse

from common.api import DomainError, bearer_token, install_errors, require_key
from common.db import Database, canonical_json, fingerprint
from common.outbox import OUTBOX_SCHEMA, append_event, install_outbox_routes
from services.herd.models import offset_datetime, earliest_birth_date
from .models import Device, Assignment, Batch, Alert, Review, Command

SCHEMA = Path(__file__).with_name('schema.sql').read_text() + OUTBOX_SCHEMA
SCOPE = 'tenant_id=? AND farm_id=?'


def utc(value):
    return offset_datetime(value).astimezone(timezone.utc).isoformat(timespec='microseconds')


def create_app(db_path, access_client, herd_client, *, clock=None):
    db = Database(db_path)
    db.initialize(SCHEMA)
    app = FastAPI(title='Livestock Tracking', version='9.0.0')
    app.state.database = db
    install_errors(app)

    def now():
        value = (clock or (lambda: datetime.now(timezone.utc)))()
        value = offset_datetime(value) if isinstance(value, str) else value
        if value.utcoffset() is None:
            raise RuntimeError('Tracking clock must be timezone aware')
        return value.astimezone(timezone.utc)

    async def authorize(request, farm_id, permission):
        principal = await access_client.authorize(bearer_token(request), farm_id, permission)
        if principal.farm_id != farm_id:
            raise DomainError(503, 'ACCESS_PROTOCOL_ERROR', 'تعذر التحقق من نطاق المزرعة.')
        return principal

    def args(p):
        return (p.tenant_id, p.farm_id)

    def find(con, p, table, ident, code):
        # Table is an internal constant supplied only by owning route functions.
        row = con.execute(f'SELECT * FROM {table} WHERE {SCOPE} AND id=?', (*args(p), ident)).fetchone()
        if row is None:
            raise DomainError(404, code, 'السجل غير موجود في هذه المزرعة.')
        return row

    def replay(con, p, endpoint, key, digest):
        row = con.execute(f'SELECT * FROM tracking_operations WHERE {SCOPE} AND actor_id=? AND endpoint=? AND key=?',
                          (*args(p), p.actor_id, endpoint, key)).fetchone()
        if row:
            if row['request_hash'] != digest:
                raise DomainError(409, 'IDEMPOTENCY_CONFLICT', 'معرف العملية مستخدم بمحتوى مختلف.')
            return json.loads(row['response_json'])

    def probe(p, endpoint, key, digest):
        with closing(db.connect(principal=p)) as con:
            previous = replay(con, p, endpoint, key, digest)
        return JSONResponse(previous, status_code=200) if previous is not None else None

    def write(p, endpoint, key, raw, apply):
        with db.transaction(principal=p) as con:
            previous = replay(con, p, endpoint, key, fingerprint(raw))
            if previous is not None:
                return JSONResponse(previous, status_code=200)
            result = apply(con)
            con.execute('INSERT INTO tracking_operations VALUES(?,?,?,?,?,?,?)',
                        (*args(p), p.actor_id, endpoint, key, fingerprint(raw), canonical_json(result)))
        return JSONResponse(result, status_code=201)

    def event(con, p, key, kind, value, occurred_at):
        append_event(con, p, producer='tracking-service', event_type=kind, resource_id=value['id'],
                     aggregate_version=value.get('version', 1), operation_id=key, payload=value,
                     occurred_at=occurred_at, recorded_at=now().isoformat())

    def observed(value):
        if offset_datetime(value) > now():
            raise DomainError(422, 'FUTURE_OBSERVATION', 'وقت الرصد لا يجوز أن يكون في المستقبل.')
        return utc(value)

    async def animal(request, farm_id, ident):
        value = await herd_client.get_animal(bearer_token(request), farm_id, ident)
        if not isinstance(value, dict) or value.get('id') != ident or value.get('species') not in {'goat','sheep','cattle'}:
            raise DomainError(503, 'CORE_PROTOCOL_ERROR', 'تعذر مطابقة الحيوان من خدمة القطيع.')
        return value

    def assignment_at(con, p, device_id, at):
        return con.execute(f'SELECT * FROM tracking_assignments WHERE {SCOPE} AND device_id=? '
                           'AND effective_from<=? AND (effective_to IS NULL OR effective_to>?) '
                           'ORDER BY effective_from DESC LIMIT 1', (*args(p), device_id, at, at)).fetchone()

    @app.get('/health/live')
    async def live():
        return {'status': 'live', 'service': 'tracking-service'}

    @app.get('/health/ready')
    async def ready():
        try:
            db.require_schema(SCHEMA)
            with closing(db.connect()) as con:
                if [row[0] for row in con.execute('SELECT version FROM tracking_meta')] != [1]:
                    raise ValueError('Unexpected tracking schema version')
        except Exception as error:
            raise DomainError(503, 'DATABASE_NOT_READY', 'قاعدة التتبّع غير جاهزة.') from error
        return {'status': 'ready', 'service': 'tracking-service', 'schema_version': 1,
                'control_qualified': False, 'provider_ingestion': 'operator_import'}

    @app.get('/v1/farms/{farm_id}/devices')
    async def devices(farm_id: str, request: Request, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        p = await authorize(request, farm_id, 'tracking.read')
        with closing(db.connect(principal=p)) as con:
            rows = con.execute(f'SELECT body_json,version FROM tracking_devices WHERE {SCOPE} ORDER BY id LIMIT ? OFFSET ?',
                               (*args(p), limit, offset)).fetchall()
        return {'items': [{**json.loads(r['body_json']), 'version': r['version']} for r in rows]}

    @app.post('/v1/farms/{farm_id}/devices')
    async def create_device(farm_id: str, body: Device, request: Request):
        p = await authorize(request, farm_id, 'tracking.write')
        key = require_key(request)
        raw = await request.json()
        def apply(con):
            if con.execute(f'SELECT id FROM tracking_devices WHERE {SCOPE} AND external_id=?', (*args(p), body.external_id)).fetchone():
                raise DomainError(409, 'DEVICE_EXISTS', 'معرف الجهاز مسجل بالفعل في المزرعة.')
            result = {**body.model_dump(), 'id': str(uuid4()), 'farm_id': farm_id, 'version': 1,
                      'control_qualified': False, 'qualification_status': 'operator_declared_observation_only',
                      'recorded_at': now().isoformat()}
            con.execute('INSERT INTO tracking_devices VALUES(?,?,?,?,?,?)',
                        (result['id'], *args(p), body.external_id, canonical_json(result), 1))
            event(con, p, key, 'tracking.device.registered', result, result['recorded_at'])
            return result
        return write(p, 'devices.create', key, raw, apply)

    @app.get('/v1/farms/{farm_id}/device-assignments')
    async def assignments(farm_id: str, request: Request, device_id: UUID | None = None,
                          limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        p = await authorize(request, farm_id, 'tracking.read')
        where = SCOPE + (' AND device_id=?' if device_id else '')
        values = (*args(p), *([str(device_id)] if device_id else []), limit, offset)
        with closing(db.connect(principal=p)) as con:
            rows = con.execute(f'SELECT * FROM tracking_assignments WHERE {where} ORDER BY effective_from,id LIMIT ? OFFSET ?', values).fetchall()
        return {'items': [{**json.loads(r['body_json']), 'effective_to': r['effective_to']} for r in rows]}

    @app.post('/v1/farms/{farm_id}/device-assignments')
    async def assign(farm_id: str, body: Assignment, request: Request):
        p = await authorize(request, farm_id, 'tracking.write')
        key = require_key(request)
        raw = await request.json()
        previous = probe(p, 'assignments.create', key, fingerprint(raw))
        if previous is not None:
            return previous
        value = await animal(request, farm_id, body.animal_id)
        at = observed(body.effective_from)
        birth = value.get('birth')
        if birth:
            bound = earliest_birth_date(birth)
            if bound is not None and offset_datetime(at).date() < bound:
                raise DomainError(422,'ASSIGNMENT_BEFORE_BIRTH','تاريخ التخصيص يسبق الحد المثبت لميلاد الحيوان.')
        boundary = (await herd_client.get_boundary_at(bearer_token(request), farm_id, body.boundary_id, at)
                    if body.boundary_id else None)
        def apply(con):
            device = find(con, p, 'tracking_devices', body.device_id, 'DEVICE_NOT_FOUND')
            if device['version'] != body.expected_version:
                raise DomainError(409, 'VERSION_CONFLICT', 'تغير إصدار الجهاز؛ حدّث السجل.', {'current_version': device['version']})
            if value['species'] not in json.loads(device['body_json'])['qualified_species']:
                raise DomainError(422, 'SPECIES_MISMATCH', 'هذا النوع غير مسجل ضمن نطاق رصد الجهاز.')
            active = con.execute(f'SELECT * FROM tracking_assignments WHERE {SCOPE} AND device_id=? AND effective_to IS NULL',
                                 (*args(p), body.device_id)).fetchone()
            if active and at <= active['effective_from']:
                raise DomainError(409, 'ASSIGNMENT_ORDER_CONFLICT', 'سجل النقل يجب أن يلي بداية التخصيص الحالي.')
            if con.execute(f'SELECT id FROM tracking_measurements WHERE {SCOPE} AND device_id=? AND observed_at>=? LIMIT 1',
                           (*args(p), body.device_id, at)).fetchone():
                raise DomainError(409, 'HISTORICAL_ASSIGNMENT_CONFLICT', 'توجد قياسات في الفترة؛ لا يمكن تغيير نسبتها بأثر رجعي.')
            version = device['version'] + 1
            result = {**body.model_dump(exclude={'expected_version'}), 'id': str(uuid4()), 'farm_id': farm_id,
                      'species': value['species'], 'effective_from': at, 'effective_to': None,
                      'boundary_at_assignment': boundary,
                      'version': version, 'recorded_at': now().isoformat(), 'recorded_by': p.actor_id}
            if active:
                con.execute(f'UPDATE tracking_assignments SET effective_to=? WHERE {SCOPE} AND id=?', (at, *args(p), active['id']))
            con.execute('INSERT INTO tracking_assignments VALUES(?,?,?,?,?,?,?,?)',
                        (result['id'], *args(p), body.device_id, body.animal_id, at, None, canonical_json(result)))
            con.execute(f'UPDATE tracking_devices SET version=? WHERE {SCOPE} AND id=?', (version, *args(p), body.device_id))
            event(con, p, key, 'tracking.device.assigned', result, at)
            return result
        return write(p, 'assignments.create', key, raw, apply)

    @app.post('/v1/farms/{farm_id}/telemetry:batch')
    async def ingest(farm_id: str, body: Batch, request: Request):
        p = await authorize(request, farm_id, 'tracking.write')
        key = require_key(request)
        raw = await request.json()
        previous = probe(p, 'telemetry.batch', key, fingerprint(raw))
        if previous is not None:
            return previous
        # Resolve administrative provenance outside the owning write transaction.
        # Original events/replays need no live Core dependency. The transaction
        # rechecks historical assignment identity before using these snapshots.
        prepared = {}
        with closing(db.connect(principal=p)) as con:
            for item in body.events:
                identity = (item.device_id, item.provider_event_id)
                digest = fingerprint(item.model_dump())
                if identity in prepared:
                    if prepared[identity]['digest'] != digest:
                        raise DomainError(409, 'PROVIDER_EVENT_CONFLICT', 'معرف القياس مستخدم بقيم مختلفة.')
                    continue
                prior = con.execute(f'SELECT request_hash FROM tracking_measurements WHERE {SCOPE} AND device_id=? AND provider_event_id=?',
                                    (*args(p), *identity)).fetchone()
                if prior:
                    if prior['request_hash'] != digest:
                        raise DomainError(409, 'PROVIDER_EVENT_CONFLICT', 'معرف القياس مستخدم بقيم مختلفة.')
                    prepared[identity] = {'digest': digest, 'existing': True}
                    continue
                find(con, p, 'tracking_devices', item.device_id, 'DEVICE_NOT_FOUND')
                at = observed(item.observed_at)
                assignment = assignment_at(con, p, item.device_id, at)
                assigned = json.loads(assignment['body_json']) if assignment else {}
                prepared[identity] = {'digest': digest, 'existing': False, 'at': at,
                                      'assignment_id': assignment['id'] if assignment else None,
                                      'boundary_id': assigned.get('boundary_id'), 'boundary': None,
                                      'boundary_resolved_at': None}
        resolved = {}
        try:
            async with asyncio.timeout(15):
                for context in prepared.values():
                    if context['existing'] or not context['boundary_id']:
                        continue
                    lookup = (context['boundary_id'], context['at'])
                    if lookup not in resolved:
                        boundary = await herd_client.get_boundary_at(bearer_token(request), farm_id, *lookup)
                        resolved[lookup] = (boundary, now().isoformat())
                    context['boundary'], context['boundary_resolved_at'] = resolved[lookup]
        except TimeoutError as error:
            raise DomainError(503, 'BOUNDARY_UNAVAILABLE', 'تعذر التحقق من حدود الدفعة في الوقت المتاح؛ أعد المحاولة.') from error
        def apply(con):
            results = []
            for item in body.events:
                value = item.model_dump()
                digest = fingerprint(value)
                prior = con.execute(f'SELECT request_hash,body_json FROM tracking_measurements WHERE {SCOPE} AND device_id=? AND provider_event_id=?',
                                    (*args(p), item.device_id, item.provider_event_id)).fetchone()
                if prior:
                    if prior['request_hash'] != digest:
                        raise DomainError(409, 'PROVIDER_EVENT_CONFLICT', 'معرف القياس مستخدم بقيم مختلفة.')
                    results.append(json.loads(prior['body_json']))
                    continue
                find(con, p, 'tracking_devices', item.device_id, 'DEVICE_NOT_FOUND')
                at = observed(item.observed_at)
                assignment = assignment_at(con, p, item.device_id, at)
                context = prepared[(item.device_id, item.provider_event_id)]
                if context['existing'] or context['assignment_id'] != (assignment['id'] if assignment else None):
                    raise DomainError(409, 'TRACKING_CONTEXT_CHANGED', 'تغير التخصيص أثناء التحقق من الحدود؛ أعد العملية نفسها.')
                boundary = context['boundary']
                result = {**value, 'id': str(uuid4()), 'farm_id': farm_id, 'observed_at': at,
                          'received_at': now().isoformat(), 'animal_id': assignment['animal_id'] if assignment else None,
                          'assignment_id': assignment['id'] if assignment else None,
                          'assignment_version': json.loads(assignment['body_json'])['version'] if assignment else None,
                          'boundary_id': context['boundary_id'],
                          'boundary_version': boundary['version'] if boundary else None,
                          'boundary_snapshot': boundary,
                          'boundary_status': 'administrative_reference' if boundary else 'not_recorded',
                          'boundary_resolved_at': context['boundary_resolved_at'],
                          'boundary_assessment': 'not_evaluated',
                          'ingestion_method': 'operator_import', 'version': 1}
                con.execute('INSERT INTO tracking_measurements VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                            (result['id'], *args(p), item.device_id, item.provider_event_id, digest,
                             result['animal_id'], result['assignment_id'], at, result['received_at'], item.kind,
                             canonical_json(result)))
                event(con, p, key, 'tracking.measurement.recorded', result, at)
                results.append(result)
            return {'items': results, 'recorded_at': now().isoformat()}
        return write(p, 'telemetry.batch', key, raw, apply)

    @app.get('/v1/farms/{farm_id}/telemetry')
    async def telemetry(farm_id: str, request: Request, animal_id: UUID | None = None, device_id: UUID | None = None,
                        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        p = await authorize(request, farm_id, 'tracking.read')
        where, values = SCOPE, list(args(p))
        for field, ident in [('animal_id', animal_id), ('device_id', device_id)]:
            if ident:
                where += f' AND {field}=?'
                values.append(str(ident))
        with closing(db.connect(principal=p)) as con:
            rows = con.execute(f'SELECT body_json FROM tracking_measurements WHERE {where} ORDER BY observed_at DESC,id LIMIT ? OFFSET ?',
                               (*values, limit, offset)).fetchall()
        return {'items': [json.loads(row['body_json']) for row in rows]}

    def read_map(p,stale_after,allowed=None):
        instant = now()
        extra=''
        ids=[]
        if allowed is not None:
            ids=sorted(set(allowed))
            extra=' AND animal_id IN ('+','.join('?' for _ in ids)+')' if ids else ' AND 1=0'
        with closing(db.connect(principal=p)) as con:
            rows = con.execute('SELECT * FROM (SELECT body_json,animal_id,ROW_NUMBER() OVER '
                               '(PARTITION BY animal_id ORDER BY observed_at DESC,received_at DESC,id DESC) AS position '
                               f'FROM tracking_measurements WHERE {SCOPE} AND kind=? AND animal_id IS NOT NULL{extra}) AS latest WHERE position=1',
                               (*args(p), 'position',*ids)).fetchall()
            assigned = con.execute(f'SELECT DISTINCT animal_id FROM tracking_assignments WHERE {SCOPE} '
                                   f'AND effective_from<=? AND (effective_to IS NULL OR effective_to>?){extra}',
                                   (*args(p), instant.isoformat(timespec='microseconds'), instant.isoformat(timespec='microseconds'),*ids)).fetchall()
        items = []
        for row in rows:
            value = json.loads(row['body_json'])
            age = max(0, int((instant - offset_datetime(value['observed_at'])).total_seconds()))
            items.append({**value, 'age_seconds': age, 'status': 'stale' if age > stale_after else 'recent',
                          'stale_after_seconds': stale_after, 'motion_state': 'unknown'})
        located = {item['animal_id'] for item in items}
        for row in assigned:
            if row['animal_id'] not in located:
                items.append({'animal_id': row['animal_id'], 'status': 'unknown', 'latitude': None,
                              'longitude': None, 'accuracy_m': None, 'observed_at': None, 'age_seconds': None,
                              'stale_after_seconds': stale_after, 'motion_state': 'unknown'})
        assigned_ids = {row['animal_id'] for row in assigned}
        current_located = assigned_ids & located
        current_recent = {item['animal_id'] for item in items if item['status']=='recent'} & assigned_ids
        return {'items': sorted(items, key=lambda x: x['animal_id']), 'as_of': instant.isoformat(),
                'coverage': {'scope': 'known_assigned_animals', 'currently_assigned': len(assigned),
                             'located_animals': len(current_located), 'recently_located_animals':len(current_recent),
                             'historically_located_animals':len(located), 'farm_total': None, 'complete': False}}

    @app.get('/v1/farms/{farm_id}/map')
    async def map_view(farm_id: str, request: Request, stale_after: int = Query(300, ge=1, le=86400)):
        p = await authorize(request, farm_id, 'tracking.read')
        return read_map(p,stale_after)

    @app.get('/v1/farms/{farm_id}/shared/map')
    async def shared_map(farm_id:str,request:Request,stale_after:int=Query(300,ge=1,le=86400)):
        p = await authorize(request,farm_id,'shared.read')
        grants=await herd_client.get_shared_animals(bearer_token(request),farm_id)
        result=read_map(p,stale_after,[item['id'] for item in grants['items'] if item['can_locate']])
        # A partner sees only the location facts explicitly shared now, with no raw
        # provider identifiers, assignments, actor IDs or other private telemetry.
        fields={'animal_id','latitude','longitude','accuracy_m','observed_at','age_seconds','status','stale_after_seconds','motion_state'}
        result['items']=[{key:value for key,value in item.items() if key in fields} for item in result['items']]
        result['coverage']['scope']='currently_authorized_location_shares'
        result['coverage']['grant_page_limit']=100
        return result

    @app.post('/v1/farms/{farm_id}/alerts')
    async def alert(farm_id: str, body: Alert, request: Request):
        p = await authorize(request, farm_id, 'tracking.write')
        key = require_key(request)
        raw = await request.json()
        previous = probe(p, 'alerts.create', key, fingerprint(raw))
        if previous is not None:
            return previous
        await animal(request, farm_id, body.animal_id)
        at = observed(body.observed_at)
        def apply(con):
            result = {**body.model_dump(), 'id': str(uuid4()), 'farm_id': farm_id, 'version': 1,
                      'status': 'awaiting_review', 'clinical_diagnosis': None, 'recorded_at': now().isoformat(),
                      'recorded_by': p.actor_id}
            con.execute('INSERT INTO tracking_alerts VALUES(?,?,?,?,?,?)',
                        (result['id'], *args(p), body.animal_id, 1, canonical_json(result)))
            event(con, p, key, 'tracking.observation.flagged', result, at)
            return result
        return write(p, 'alerts.create', key, raw, apply)

    @app.get('/v1/farms/{farm_id}/alerts')
    async def alerts(farm_id: str, request: Request, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        p = await authorize(request, farm_id, 'tracking.read')
        with closing(db.connect(principal=p)) as con:
            rows = con.execute(f'SELECT body_json FROM tracking_alerts WHERE {SCOPE} ORDER BY id LIMIT ? OFFSET ?', (*args(p), limit, offset)).fetchall()
        return {'items': [json.loads(row['body_json']) for row in rows]}

    @app.get('/v1/farms/{farm_id}/alerts/{alert_id}')
    async def read_alert(farm_id: str, alert_id: UUID, request: Request):
        p = await authorize(request, farm_id, 'tracking.read')
        with closing(db.connect(principal=p)) as con:
            row = find(con, p, 'tracking_alerts', str(alert_id), 'ALERT_NOT_FOUND')
            return json.loads(row['body_json'])

    @app.post('/v1/farms/{farm_id}/alerts/{alert_id}/reviews')
    async def review(farm_id: str, alert_id: UUID, body: Review, request: Request):
        p = await authorize(request, farm_id, 'tracking.write')
        key = require_key(request)
        raw = await request.json()
        def apply(con):
            row = find(con, p, 'tracking_alerts', str(alert_id), 'ALERT_NOT_FOUND')
            if row['version'] != body.expected_version:
                raise DomainError(409, 'VERSION_CONFLICT', 'تغير إصدار الملاحظة؛ حدّث السجل.')
            result = {**body.model_dump(exclude={'expected_version'}), 'id': str(uuid4()), 'farm_id': farm_id,
                      'alert_id': str(alert_id), 'version': row['version']+1, 'reviewer_id': p.actor_id,
                      'reviewed_at': now().isoformat(), 'clinical_diagnosis': None}
            con.execute('INSERT INTO tracking_reviews VALUES(?,?,?,?,?)', (result['id'], *args(p), str(alert_id), canonical_json(result)))
            revised = {**json.loads(row['body_json']), 'version': result['version'], 'status': 'reviewed', 'latest_review': result}
            con.execute(f'UPDATE tracking_alerts SET body_json=?,version=? WHERE {SCOPE} AND id=?',
                        (canonical_json(revised), result['version'], *args(p), str(alert_id)))
            event(con, p, key, 'tracking.observation.reviewed', result, result['reviewed_at'])
            return result
        return write(p, f'alerts/{alert_id}/reviews.create', key, raw, apply)

    @app.get('/v1/farms/{farm_id}/alerts/{alert_id}/reviews')
    async def reviews(farm_id: str, alert_id: UUID, request: Request):
        p = await authorize(request, farm_id, 'tracking.read')
        with closing(db.connect(principal=p)) as con:
            find(con, p, 'tracking_alerts', str(alert_id), 'ALERT_NOT_FOUND')
            rows = con.execute(f'SELECT body_json FROM tracking_reviews WHERE {SCOPE} AND alert_id=? ORDER BY id', (*args(p), str(alert_id))).fetchall()
        return {'items': [json.loads(row['body_json']) for row in rows]}

    @app.post('/v1/farms/{farm_id}/commands')
    async def command(farm_id: str, body: Command, request: Request):
        p = await authorize(request, farm_id, 'tracking.write')
        require_key(request)
        with closing(db.connect(principal=p)) as con:
            find(con, p, 'tracking_devices', body.device_id, 'DEVICE_NOT_FOUND')
        if offset_datetime(body.expires_at) <= now():
            raise DomainError(409, 'COMMAND_EXPIRED', 'انتهت صلاحية الأمر قبل إرساله.')
        raise DomainError(412, 'CONTROL_NOT_QUALIFIED', 'لا يوجد مزود تحكم مؤهل ومثبت لهذا الجهاز والنوع؛ لم يُرسل أي أمر.')

    install_outbox_routes(app, db, access_client, producer='tracking-service', permission='tracking.write')
    return app
