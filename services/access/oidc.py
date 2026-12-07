"""Optional OIDC code flow; external identity never grants local farm authority."""
from __future__ import annotations

import base64
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from jwt.algorithms import RSAAlgorithm
from pydantic import BaseModel, ConfigDict, Field

from common.api import DomainError
from common.db import Database


def _url(value: str, *, local: bool, issuer: bool=False) -> str:
    try:
        parts=urlsplit(value);port=parts.port
        okay=(parts.scheme=='https' or (local and parts.scheme=='http' and parts.hostname in {'localhost','127.0.0.1','::1'}))
        okay=okay and bool(parts.hostname) and not parts.username and not parts.password and not parts.fragment and not parts.query
        okay=okay and not any(c.isspace() for c in value) and (port is None or 1<=port<=65535)
    except ValueError:okay=False
    if not okay:raise ValueError('OIDC URLs require a credential-free HTTPS URL; explicit loopback-only test mode permits HTTP.')
    return value.rstrip('/') if issuer else value


def _origin(value):
    p=urlsplit(value)
    return p.scheme,p.hostname,p.port or (443 if p.scheme=='https' else 80)


@dataclass(frozen=True)
class OIDCSettings:
    issuer:str
    client_id:str
    redirect_uri:str
    client_secret_file:str|None=None
    allow_local_test:bool=False
    transport:object|None=None

    def __post_init__(self):
        object.__setattr__(self,'issuer',_url(self.issuer,local=self.allow_local_test,issuer=True))
        _url(self.redirect_uri,local=self.allow_local_test)
        if not self.client_id or len(self.client_id)>128 or any(c.isspace() for c in self.client_id):
            raise ValueError('OIDC client_id must be a non-empty bounded identifier.')

    @classmethod
    def from_env(cls,environment=None):
        env=os.environ if environment is None else environment
        names=('OIDC_ISSUER','OIDC_CLIENT_ID','OIDC_REDIRECT_URI')
        if not any(env.get(k) for k in names):return None
        if not all(env.get(k) for k in names):raise ValueError('All OIDC issuer/client/redirect settings are required together.')
        local=env.get('OIDC_ALLOW_LOCAL_TEST','false')
        if local not in {'true','false'}:raise ValueError('OIDC_ALLOW_LOCAL_TEST must be true or false.')
        return cls(env[names[0]],env[names[1]],env[names[2]],env.get('OIDC_CLIENT_SECRET_FILE'),local=='true')

    def secret(self):
        if not self.client_secret_file:return None
        path=Path(self.client_secret_file)
        if not path.is_file() or path.stat().st_mode & 0o077:raise ValueError('OIDC secret must be a private regular file.')
        value=path.read_text().strip()
        if not 16<=len(value)<=4096:raise ValueError('OIDC secret file is outside supported bounds.')
        return value


def _hash(value):return hashlib.sha256(value.encode()).hexdigest()


def link_identity(db_path, *, issuer:str, subject:str, user_id:str, database=None):
    """Explicit administrator operation; never inferred from provider email/roles."""
    from services.access.app import SCHEMA
    if not issuer or not subject or len(subject)>255:raise ValueError('Explicit issuer and subject are required.')
    db=database if database is not None else Database(db_path)
    db.initialize(SCHEMA)
    with db.transaction() as con:
        user=con.execute('SELECT id,tenant_id FROM users WHERE id=? AND disabled=0',(user_id,)).fetchone()
        if not user:raise ValueError('Active local user is required for identity binding.')
        previous=con.execute('SELECT user_id FROM oidc_links WHERE issuer=? AND subject=?',(issuer,subject)).fetchone()
        if previous:
            if previous['user_id']!=user_id:raise ValueError('Identity is already linked to another local user.')
            return {'linked':True,'user_id':user_id}
        con.execute('INSERT INTO oidc_links VALUES(?,?,?,?,?)',
                    (issuer,subject,user['tenant_id'],user_id,datetime.now(timezone.utc).isoformat()))
    return {'linked':True,'user_id':user_id}


class Start(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Callback(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    state:str=Field(min_length=20,max_length=128)
    code:str=Field(min_length=1,max_length=1024)
    browser_binding:str=Field(min_length=16,max_length=128)


async def _json_request(settings,method,url,**kwargs):
    _url(url,local=settings.allow_local_test)
    if _origin(url)!=_origin(settings.issuer):
        raise DomainError(503,'OIDC_DISCOVERY_INVALID','إعداد مزود الهوية لا يطابق الجهة المعتمدة.')
    import asyncio
    try:
        async with asyncio.timeout(6), httpx.AsyncClient(transport=settings.transport,timeout=5,trust_env=False,follow_redirects=False) as client:
            async with client.stream(method,url,**kwargs) as response:
                if response.status_code!=200:raise DomainError(503,'OIDC_PROVIDER_UNAVAILABLE','مزود الهوية غير متاح حاليًا.')
                data=bytearray()
                async for part in response.aiter_bytes(chunk_size=4096):
                    data.extend(part)
                    if len(data)>65536:raise DomainError(503,'OIDC_PROVIDER_INVALID','تعذر التحقق من استجابة مزود الهوية.')
        value=json.loads(data)
        if not isinstance(value,dict):raise ValueError('object expected')
        return value
    except (httpx.HTTPError,ValueError,UnicodeError,TimeoutError) as error:
        raise DomainError(503,'OIDC_PROVIDER_INVALID','تعذر التحقق من استجابة مزود الهوية.') from error


async def _discovery(settings):
    value=await _json_request(settings,'GET',settings.issuer+'/.well-known/openid-configuration')
    if value.get('issuer')!=settings.issuer:raise DomainError(503,'OIDC_DISCOVERY_INVALID','جهة إصدار الهوية غير مطابقة.')
    for key in ('authorization_endpoint','token_endpoint','jwks_uri'):
        candidate=value.get(key)
        if not isinstance(candidate,str):raise DomainError(503,'OIDC_DISCOVERY_INVALID','إعداد مزود الهوية غير مكتمل.')
        try:_url(candidate,local=settings.allow_local_test)
        except ValueError as error:raise DomainError(503,'OIDC_DISCOVERY_INVALID','عنوان مزود الهوية غير صالح.') from error
        if _origin(candidate)!=_origin(settings.issuer):raise DomainError(503,'OIDC_DISCOVERY_INVALID','عنوان مزود الهوية خارج الجهة المعتمدة.')
    return value


def _validate_id_token(token,jwks,settings,nonce,access_token=None):
    if not isinstance(token,str) or len(token)>16384:raise ValueError('Invalid token bounds')
    header=jwt.get_unverified_header(token)
    if header.get('alg')!='RS256' or not isinstance(header.get('kid'),str):raise ValueError('Unsupported token algorithm/key')
    if any(key in header for key in ('jku','x5u')):raise ValueError('Untrusted key location')
    if header.get('crit'):raise ValueError('Unsupported critical token extension')
    keys=jwks.get('keys')
    if not isinstance(keys,list) or len(keys)>32:raise ValueError('Invalid key set')
    selected=[key for key in keys if isinstance(key,dict) and key.get('kid')==header['kid'] and key.get('kty')=='RSA'
              and key.get('use','sig')=='sig' and key.get('alg','RS256')=='RS256']
    if len(selected)!=1:raise ValueError('Ambiguous signing key')
    if 'key_ops' in selected[0] and selected[0]['key_ops']!=['verify']:
        raise ValueError('Signing key is not authorized solely for verification')
    key=RSAAlgorithm.from_jwk(json.dumps(selected[0]))
    if key.key_size<2048:raise ValueError('Weak signing key')
    claims=jwt.decode(token,key,algorithms=['RS256'],issuer=settings.issuer,audience=settings.client_id,
                      options={'require':['iss','aud','sub','exp','iat','nonce']},leeway=0)
    if not isinstance(claims.get('sub'),str) or not 1<=len(claims['sub'])<=255:raise ValueError('Invalid subject')
    if not isinstance(claims.get('nonce'),str) or not hmac.compare_digest(claims['nonce'],nonce):raise ValueError('Invalid nonce')
    audience=claims['aud']
    if isinstance(audience,list) and (len(audience)!=1 or audience[0]!=settings.client_id):raise ValueError('Unexpected additional audience')
    if 'azp' in claims and claims['azp']!=settings.client_id:raise ValueError('Invalid authorized party')
    if 'at_hash' in claims:
        if not isinstance(access_token,str) or not access_token or len(access_token)>16384:
            raise ValueError('Access token required to verify at_hash')
        expected=base64.urlsafe_b64encode(hashlib.sha256(access_token.encode('ascii')).digest()[:16]).rstrip(b'=').decode()
        if not isinstance(claims['at_hash'],str) or not hmac.compare_digest(claims['at_hash'],expected):
            raise ValueError('Access token hash mismatch')
    return claims


def install_oidc(app,db,settings,*,session_payload,authenticated,epoch,session_seconds):
    def configured():
        if settings is None:raise DomainError(503,'OIDC_DISABLED','الدخول المؤسسي غير مفعّل؛ استخدم الدخول المحلي.')
        return settings

    @app.get('/v1/oidc/config')
    def config():return {'enabled':settings is not None}

    @app.post('/v1/oidc/start')
    async def start(body:Start):
        selected=configured();discovery=await _discovery(selected)
        state=secrets.token_urlsafe(32);binding=secrets.token_urlsafe(32)
        nonce=secrets.token_urlsafe(32);verifier=secrets.token_urlsafe(64)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        with db.transaction() as con:
            con.execute('DELETE FROM oidc_attempts WHERE expires_at<?',(epoch()-300,))
            con.execute('INSERT INTO oidc_attempts VALUES(?,?,?,?,?,0)',(_hash(state),_hash(binding),nonce,verifier,epoch()+300))
        query=urlencode({'response_type':'code','client_id':selected.client_id,'redirect_uri':selected.redirect_uri,
                         'scope':'openid','state':state,'nonce':nonce,'code_challenge':challenge,'code_challenge_method':'S256'})
        return {'authorization_url':discovery['authorization_endpoint']+'?'+query,'browser_binding':binding,'expires_in':300}

    @app.post('/v1/oidc/callback')
    async def callback(body:Callback):
        selected=configured()
        with db.transaction() as con:
            attempt=con.execute('SELECT * FROM oidc_attempts WHERE state_hash=?',(_hash(body.state),)).fetchone()
            if not attempt or not hmac.compare_digest(attempt['binding_hash'],_hash(body.browser_binding)):
                raise DomainError(401,'OIDC_STATE_INVALID','جلسة الدخول المؤسسي غير مطابقة لهذا المتصفح.')
            if attempt['expires_at']<=epoch():raise DomainError(401,'OIDC_STATE_EXPIRED','انتهت محاولة الدخول؛ ابدأ مجددًا.')
            if attempt['used']:raise DomainError(409,'OIDC_STATE_USED','استخدمت محاولة الدخول سابقًا.')
            changed=con.execute('UPDATE oidc_attempts SET used=1 WHERE state_hash=? AND used=0',(_hash(body.state),)).rowcount
            if changed!=1:raise DomainError(409,'OIDC_STATE_USED','استخدمت محاولة الدخول سابقًا.')
            attempt=dict(attempt)
        import asyncio
        try:
            async with asyncio.timeout(8):
                discovery=await _discovery(selected)
                form={'grant_type':'authorization_code','code':body.code,'client_id':selected.client_id,
                      'redirect_uri':selected.redirect_uri,'code_verifier':attempt['verifier']}
                client_secret=selected.secret()
                if client_secret:form['client_secret']=client_secret
                result=await _json_request(selected,'POST',discovery['token_endpoint'],data=form)
                jwks=await _json_request(selected,'GET',discovery['jwks_uri'])
        except (TimeoutError,OSError,ValueError) as error:
            raise DomainError(503,'OIDC_PROVIDER_UNAVAILABLE','تعذر إكمال الاتصال بمزود الهوية؛ ابدأ محاولة جديدة.') from error
        try:claims=_validate_id_token(result.get('id_token'),jwks,selected,attempt['nonce'],result.get('access_token'))
        except (jwt.PyJWTError,ValueError,TypeError,KeyError) as error:
            raise DomainError(401,'OIDC_TOKEN_INVALID','تعذر إثبات هوية مزود الدخول.') from error
        token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
        with db.transaction() as con:
            user=con.execute('''SELECT u.id FROM oidc_links l JOIN users u ON u.id=l.user_id AND u.tenant_id=l.tenant_id
                                WHERE l.issuer=? AND l.subject=? AND u.disabled=0''',(selected.issuer,claims['sub'])).fetchone()
            if not user:raise DomainError(403,'OIDC_SUBJECT_UNLINKED','لم يربط المسؤول هذه الهوية بحساب محلي.')
            con.execute('INSERT INTO sessions VALUES(?,?,?,?,?,0)',(_hash(token),user['id'],csrf,epoch(),epoch()+session_seconds))
        response=session_payload(authenticated(token));response['access_token']=token
        return response
