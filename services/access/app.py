"""Standalone local accounts and current farm authorization.

This edition implements opaque revocable sessions. OIDC federation is a separate
unimplemented adapter; it is not simulated by accepting arbitrary JWT claims.
"""
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
import unicodedata
from uuid import uuid4

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator
from starlette.responses import Response

from common.api import DomainError, bearer_token, install_errors
from common.db import Database
from common.permissions import ROLE_PERMISSIONS, BASE_ROLES

SCHEMA = Path(__file__).with_name('schema.sql').read_text()
KDF_ITERATIONS = 600_000
PERMISSIONS = ROLE_PERMISSIONS


def canonical_username(value: str) -> str:
    return unicodedata.normalize('NFKC',value).strip().casefold()


def password_hash(password: str) -> str:
    if not isinstance(password,str) or not 12 <= len(password) <= 128:
        raise ValueError('Password must be 12..128 characters')
    salt=secrets.token_bytes(32)
    digest=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,KDF_ITERATIONS)
    return 'pbkdf2_sha256$'+str(KDF_ITERATIONS)+'$'+base64.b64encode(salt).decode()+'$'+base64.b64encode(digest).decode()


def password_matches(password: str, encoded: str) -> bool:
    try:
        kind,iterations,salt,digest=encoded.split('$')
        if kind!='pbkdf2_sha256' or int(iterations)!=KDF_ITERATIONS:
            return False
        actual=hashlib.pbkdf2_hmac('sha256',password.encode(),base64.b64decode(salt,validate=True),int(iterations))
        return hmac.compare_digest(actual,base64.b64decode(digest,validate=True))
    except (ValueError,TypeError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def provision(db_path, *, username: str, password: str, display_name: str,
              tenant_name: str='مزرعتي',farm_name: str='المزرعة',role: str='owner',
              tenant_id: str|None=None,farm_id: str|None=None,database=None) -> dict:
    """Local administrator CLI/test function. Never exposed as an HTTP bypass."""
    if role not in PERMISSIONS:
        raise ValueError('Invalid role')
    username=canonical_username(username)
    if not username or len(username)>128 or any(ord(c)<32 for c in username):
        raise ValueError('Invalid username')
    if not all(isinstance(s,str) and s.strip() and len(s)<=160 for s in [display_name,tenant_name,farm_name]):
        raise ValueError('Invalid account/farm display name')
    encoded=password_hash(password)
    db=database if database is not None else Database(db_path)
    db.initialize(SCHEMA)
    tenant_id=tenant_id or str(uuid4());farm_id=farm_id or str(uuid4());actor_id=str(uuid4())
    with db.transaction() as con:
        con.execute('INSERT OR IGNORE INTO tenants(id,name) VALUES (?,?)',(tenant_id,tenant_name))
        existing=con.execute('SELECT tenant_id FROM farms WHERE id=?',(farm_id,)).fetchone()
        if existing and existing['tenant_id']!=tenant_id:
            raise ValueError('Farm belongs to a different tenant')
        con.execute('INSERT OR IGNORE INTO farms(id,tenant_id,name) VALUES(?,?,?)',(farm_id,tenant_id,farm_name))
        con.execute('INSERT INTO users(id,tenant_id,username,display_name,password_hash) VALUES(?,?,?,?,?)',
                    (actor_id,tenant_id,username,display_name.strip(),encoded))
        con.execute('INSERT INTO memberships(tenant_id,farm_id,user_id,role) VALUES(?,?,?,?)',
                    (tenant_id,farm_id,actor_id,role if role in BASE_ROLES else 'viewer'))
        if role not in BASE_ROLES:
            con.execute('INSERT INTO role_profiles(tenant_id,farm_id,user_id,role) VALUES(?,?,?,?)',
                        (tenant_id,farm_id,actor_id,role))
    return {'actor_id':actor_id,'tenant_id':tenant_id,'farm_id':farm_id,'username':username,'role':role}


class Login(BaseModel):
    model_config=ConfigDict(extra='forbid')
    username: StrictStr=Field(min_length=1,max_length=128)
    password: StrictStr=Field(min_length=1,max_length=128)

    @field_validator('username')
    @classmethod
    def normalized_username(cls,value):
        value=canonical_username(value)
        if not value or any(ord(c)<32 for c in value):
            raise ValueError('Invalid username')
        return value


class Authorization(BaseModel):
    model_config=ConfigDict(extra='forbid')
    farm_id: StrictStr=Field(min_length=1,max_length=128)
    permission: StrictStr=Field(min_length=1,max_length=64)


def create_app(db_path, *, clock=None, session_seconds:int=8*3600, oidc_settings=None) -> FastAPI:
    if not 1<=session_seconds<=86400:
        raise ValueError('session_seconds outside supported bounds')
    clock=clock or (lambda:datetime.now(timezone.utc))
    db=Database(db_path);db.initialize(SCHEMA)
    app=FastAPI(title='Livestock access',version='7.0.0')
    install_errors(app);app.state.db=db
    # Same KDF work for an unknown account; no default credential is created.
    dummy=password_hash(secrets.token_urlsafe(32))

    def epoch():
        value=clock()
        if value.tzinfo is None:
            raise RuntimeError('Clock must be timezone aware')
        return int(value.timestamp())

    def authenticated(token):
        with closing(db.connect()) as con:
            row=con.execute('''SELECT s.*,u.tenant_id,u.username,u.display_name,u.disabled
                              FROM sessions s JOIN users u ON u.id=s.user_id
                              WHERE s.token_hash=?''',(token_hash(token),)).fetchone()
        if row is None or row['revoked'] or row['disabled'] or row['expires_at']<=epoch():
            raise DomainError(401,'SESSION_EXPIRED','انتهت الجلسة أو أُلغيت. سجل الدخول مجددًا.')
        return row

    def session_payload(row):
        with closing(db.connect()) as con:
            farms=con.execute('''SELECT f.id,f.name,COALESCE(p.role,m.role) AS role FROM memberships m
                                 JOIN farms f ON f.id=m.farm_id AND f.tenant_id=m.tenant_id
                                 LEFT JOIN role_profiles p ON p.tenant_id=m.tenant_id AND p.farm_id=m.farm_id AND p.user_id=m.user_id
                                 WHERE m.user_id=? AND m.tenant_id=? AND m.active=1
                                 ORDER BY f.name,f.id''',(row['user_id'],row['tenant_id'])).fetchall()
        return {'user':{'id':row['user_id'],'username':row['username'],
                        'display_name':row['display_name'],'tenant_id':row['tenant_id']},
                'farms':[{**dict(f),'permissions':sorted(PERMISSIONS[f['role']])} for f in farms], 'csrf_token':row['csrf_token'],
                'expires_at':datetime.fromtimestamp(row['expires_at'],timezone.utc).isoformat()}

    @app.get('/health/live')
    def live():
        return {'status':'live','service':'access'}

    @app.get('/health/ready')
    def ready():
        try:
            db.require_schema(SCHEMA)
            with closing(db.connect()) as con:
                if [row[0] for row in con.execute('SELECT version FROM access_schema')]!=[1]:
                    raise sqlite3.DatabaseError('Unexpected access schema version')
        except sqlite3.Error as exc:
            raise DomainError(503,'SCHEMA_NOT_READY','قاعدة الصلاحيات غير جاهزة.') from exc
        return {'status':'ready','service':'access','schema_version':1,'edition':'local-sqlite'}

    @app.post('/v1/login')
    def login(payload: Login):
        now=epoch();name_hash=token_hash(payload.username);error=None;token=None
        with db.transaction() as con:
            attempt=con.execute('SELECT * FROM login_attempts WHERE username_hash=?',(name_hash,)).fetchone()
            locked=bool(attempt and now-attempt['window_start']<300 and attempt['failed_count']>=5)
            if locked:
                error=DomainError(429,'LOGIN_RATE_LIMIT','محاولات دخول كثيرة. انتظر خمس دقائق ثم أعد المحاولة.')
            else:
                user=con.execute('SELECT * FROM users WHERE username=?',(payload.username,)).fetchone()
                matched=password_matches(payload.password,user['password_hash'] if user else dummy)
                if user is None or not matched or user['disabled']:
                    start=attempt['window_start'] if attempt and now-attempt['window_start']<300 else now
                    count=attempt['failed_count']+1 if attempt and start==attempt['window_start'] else 1
                    con.execute('INSERT OR REPLACE INTO login_attempts VALUES(?,?,?)',(name_hash,start,count))
                    error=DomainError(401,'INVALID_CREDENTIALS','اسم المستخدم أو كلمة المرور غير صحيحة.')
                else:
                    con.execute('DELETE FROM login_attempts WHERE username_hash=?',(name_hash,))
                    token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
                    con.execute('INSERT INTO sessions VALUES(?,?,?,?,?,0)',
                                (token_hash(token),user['id'],csrf,now,now+session_seconds))
        if error:
            raise error
        result=session_payload(authenticated(token));result['access_token']=token
        return result

    @app.get('/v1/session')
    def session(request:Request):
        return session_payload(authenticated(bearer_token(request)))

    @app.post('/v1/logout',status_code=204)
    def logout(request:Request):
        token=bearer_token(request)
        # Revocation is idempotent and does not reveal whether the token existed.
        with db.transaction() as con:
            con.execute('UPDATE sessions SET revoked=1 WHERE token_hash=?',(token_hash(token),))
        return Response(status_code=204)

    @app.post('/v1/authorize')
    def authorize(payload:Authorization,request:Request):
        row=authenticated(bearer_token(request))
        with closing(db.connect()) as con:
            membership=con.execute('''SELECT COALESCE(p.role,m.role) AS role FROM memberships m
                                     LEFT JOIN role_profiles p ON p.tenant_id=m.tenant_id AND p.farm_id=m.farm_id AND p.user_id=m.user_id
                                     WHERE m.user_id=? AND m.tenant_id=? AND m.farm_id=? AND m.active=1''',
                                     (row['user_id'],row['tenant_id'],payload.farm_id)).fetchone()
        if membership is None or payload.permission not in PERMISSIONS[membership['role']]:
            raise DomainError(403,'FORBIDDEN','لا تملك صلاحية هذه العملية في المزرعة.')
        return {'actor_id':row['user_id'],'tenant_id':row['tenant_id'],
                'farm_id':payload.farm_id,'role':membership['role']}

    @app.get('/v1/farms/{farm_id}/members/{user_id}')
    def sharing_subject(farm_id:str,user_id:str,request:Request):
        principal=authorize(Authorization(farm_id=farm_id,permission='sharing.manage'),request)
        with closing(db.connect()) as con:
            subject=con.execute('''SELECT u.id,COALESCE(p.role,m.role) AS role FROM users u
                                  JOIN memberships m ON m.user_id=u.id AND m.tenant_id=u.tenant_id
                                  LEFT JOIN role_profiles p ON p.tenant_id=m.tenant_id AND p.farm_id=m.farm_id AND p.user_id=m.user_id
                                  WHERE u.id=? AND u.tenant_id=? AND m.farm_id=? AND m.active=1 AND u.disabled=0''',
                                  (user_id,principal['tenant_id'],farm_id)).fetchone()
        if subject is None:
            raise DomainError(404,'MEMBER_NOT_FOUND','هذا الحساب غير متاح ضمن المزرعة.')
        return dict(subject)

    from services.access.oidc import install_oidc
    install_oidc(app, db, oidc_settings, session_payload=session_payload,
                 authenticated=authenticated, epoch=epoch, session_seconds=session_seconds)
    return app
