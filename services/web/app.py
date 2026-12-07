"""Same-origin web boundary. Domain services remain separate applications."""
import asyncio
import hmac
import json
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.staticfiles import StaticFiles

from common.api import DomainError, install_errors, require_key
from common.auth import AccessClient

STATIC=Path(__file__).with_name('static')


class LoginInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    username:StrictStr=Field(min_length=1,max_length=128)
    password:StrictStr=Field(min_length=1,max_length=128)


def create_app(*,access_url:str,herd_url:str,operations_url:str,public_origin:str,
               allow_insecure_local:bool=False,transports:dict|None=None) -> FastAPI:
    parsed=urlsplit(public_origin)
    if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.path not in {'','/'} or parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None:
        raise ValueError('public_origin must be an explicit HTTP(S) origin')
    public_origin=public_origin.rstrip('/')
    secure=parsed.scheme=='https'
    if not secure and not (allow_insecure_local and parsed.hostname in {'127.0.0.1','localhost','::1'}):
        raise ValueError('HTTP cookies allowed only in explicitly selected loopback local mode')
    transports=transports or {}
    urls={'access':access_url.rstrip('/'),'herd':herd_url.rstrip('/'),'operations':operations_url.rstrip('/')}
    access=AccessClient(access_url,transport=transports.get('access'))
    cookie_name='__Host-livestock_session' if secure else 'livestock_local_session'
    app=FastAPI(title='Livestock web',version='0.5.0',docs_url=None,redoc_url=None)
    install_errors(app);app.state.cookie_name=cookie_name

    @app.middleware('http')
    async def browser_boundary(request:Request,call_next):
        # Host is not used to construct the trusted origin or upstream URLs.
        try:
            actual_host=urlsplit('//'+request.headers.get('host','')).hostname
        except ValueError:
            actual_host=None
        if actual_host is None or actual_host.lower()!=parsed.hostname.lower():
            return JSONResponse({'error':{'code':'INVALID_HOST','message':'عنوان التطبيق غير صالح.','details':{}}},status_code=400)
        if request.method not in {'GET','HEAD','OPTIONS'}:
            if request.headers.get('origin')!=public_origin:
                return JSONResponse({'error':{'code':'ORIGIN_REJECTED','message':'افتح النموذج من عنوان التطبيق نفسه.','details':{}}},status_code=403)
            if request.headers.get('content-type','').split(';',1)[0].strip().lower()!='application/json':
                return JSONResponse({'error':{'code':'JSON_REQUIRED','message':'صيغة الطلب غير صالحة.','details':{}}},status_code=415)
            length=request.headers.get('content-length')
            if length and (not length.isdecimal() or int(length)>65536):
                return JSONResponse({'error':{'code':'PAYLOAD_TOO_LARGE','message':'الطلب أكبر من الحد المسموح.','details':{}}},status_code=413)
        response=await call_next(request)
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        if secure:
            response.headers['Strict-Transport-Security']='max-age=31536000'
        return response

    def cookie_token(request):
        token=request.cookies.get(cookie_name)
        if not token:
            raise DomainError(401,'UNAUTHENTICATED','سجل الدخول للمتابعة.')
        return token

    async def session(request):
        return await access.request('GET','/v1/session',token=cookie_token(request))

    async def authorize_write(request):
        current=await session(request)
        supplied=request.headers.get('x-csrf-token','')
        expected=current.get('csrf_token')
        if not isinstance(expected,str) or not supplied or len(supplied)>128 or not hmac.compare_digest(supplied.encode(),expected.encode()):
            raise DomainError(403,'CSRF_REJECTED','انتهت صلاحية النموذج. حدّث الجلسة ثم أعد المحاولة.')

    async def call_service(service,method,path,*,token=None,body=None,key=None):
        headers={}
        if token:headers['Authorization']='Bearer '+token
        if key:headers['Idempotency-Key']=key
        try:
            async with httpx.AsyncClient(base_url=urls[service],transport=transports.get(service),
                                        timeout=10,trust_env=False,follow_redirects=False) as client:
                response=await client.request(method,path,headers=headers,json=body)
        except httpx.HTTPError as exc:
            raise DomainError(503,'SERVICE_UNAVAILABLE','تعذر تأكيد نتيجة العملية. احتفظ بها وتحقق قبل تكرارها.') from exc
        if len(response.content)>2_000_000:
            raise DomainError(503,'SERVICE_PROTOCOL_ERROR','تعذر قراءة استجابة الخدمة.')
        if response.status_code==204:
            return Response(status_code=204)
        try:
            result=response.json()
        except (ValueError,UnicodeError) as exc:
            raise DomainError(503,'SERVICE_PROTOCOL_ERROR','تعذر قراءة استجابة الخدمة.') from exc
        if response.is_redirect:
            raise DomainError(503,'SERVICE_PROTOCOL_ERROR','تعذر قراءة استجابة الخدمة.')
        headers={k:v for k,v in response.headers.items() if k.lower() in {'idempotent-replay','idempotency-replayed'}}
        return JSONResponse(result,status_code=response.status_code,headers=headers)

    async def forward(request,service,path):
        token=cookie_token(request)
        body=None;key=None
        if request.method not in {'GET','HEAD'}:
            await authorize_write(request)
            key=require_key(request)
            try:
                body=await request.json()
            except (json.JSONDecodeError,UnicodeDecodeError) as exc:
                raise DomainError(400,'INVALID_JSON','تعذر قراءة الطلب. تحقق من صيغة البيانات.') from exc
        return await call_service(service,request.method,path,token=token,body=body,key=key)

    @app.get('/health/live')
    def live():return {'status':'live','service':'web'}

    @app.get('/health/ready')
    async def ready():
        if not (STATIC/'index.html').is_file():
            raise DomainError(503,'UI_NOT_READY','الواجهة غير جاهزة.')
        responses=await asyncio.gather(*(call_service(name,'GET','/health/ready') for name in urls),return_exceptions=True)
        if any(isinstance(r,Exception) or r.status_code!=200 for r in responses):
            raise DomainError(503,'DEPENDENCY_NOT_READY','إحدى خدمات التطبيق غير جاهزة.')
        return {'status':'ready','service':'web','edition':'local-sqlite'}

    @app.post('/api/login')
    async def login(payload:LoginInput):
        data=await access.request('POST','/v1/login',body=payload.model_dump())
        token=data.pop('access_token',None)
        if not isinstance(token,str) or not 20<=len(token)<=512:
            raise DomainError(503,'ACCESS_PROTOCOL_ERROR','تعذر إنشاء الجلسة.')
        response=JSONResponse(data)
        response.set_cookie(cookie_name,token,httponly=True,secure=secure,samesite='strict',path='/',max_age=86400)
        return response

    @app.get('/api/session')
    async def read_session(request:Request):return await session(request)

    @app.post('/api/logout')
    async def logout(request:Request):
        await authorize_write(request)
        await access.request('POST','/v1/logout',token=cookie_token(request))
        response=Response(status_code=204)
        response.delete_cookie(cookie_name,path='/',secure=secure,httponly=True,samesite='strict')
        return response

    @app.get('/api/farms/{farm_id}/animals',operation_id='listAnimals')
    @app.post('/api/farms/{farm_id}/animals',operation_id='createAnimal')
    async def animals(farm_id:str,request:Request):
        return await forward(request,'herd',f'/v1/farms/{quote(farm_id,safe="")}/animals')

    @app.get('/api/farms/{farm_id}/animals/{animal_id}')
    async def animal(farm_id:str,animal_id:str,request:Request):
        return await forward(request,'herd',f'/v1/farms/{quote(farm_id,safe="")}/animals/{quote(animal_id,safe="")}')

    @app.get('/api/farms/{farm_id}/animals/{animal_id}/weights',operation_id='listWeights')
    @app.post('/api/farms/{farm_id}/animals/{animal_id}/weights',operation_id='recordWeight')
    async def weights(farm_id:str,animal_id:str,request:Request):
        return await forward(request,'herd',f'/v1/farms/{quote(farm_id,safe="")}/animals/{quote(animal_id,safe="")}/weights')

    @app.get('/api/farms/{farm_id}/feed-lots',operation_id='listFeedLots')
    @app.post('/api/farms/{farm_id}/feed-lots',operation_id='createFeedLot')
    async def lots(farm_id:str,request:Request):
        return await forward(request,'operations',f'/v1/farms/{quote(farm_id,safe="")}/feed-lots')

    @app.get('/api/farms/{farm_id}/feed-issues',operation_id='listFeedIssues')
    @app.post('/api/farms/{farm_id}/feed-issues',operation_id='createFeedIssue')
    async def issues(farm_id:str,request:Request):
        return await forward(request,'operations',f'/v1/farms/{quote(farm_id,safe="")}/feed-issues')

    @app.post('/api/farms/{farm_id}/feed-issues/{issue_id}/void')
    async def void_issue(farm_id:str,issue_id:str,request:Request):
        return await forward(request,'operations',f'/v1/farms/{quote(farm_id,safe="")}/feed-issues/{quote(issue_id,safe="")}/void')

    @app.get('/api/farms/{farm_id}/cost-summary')
    async def costs(farm_id:str,request:Request):
        return await forward(request,'operations',f'/v1/farms/{quote(farm_id,safe="")}/cost-summary')

    @app.get('/',include_in_schema=False)
    def index():return FileResponse(STATIC/'index.html')

    app.mount('/static',StaticFiles(directory=STATIC),name='static')
    return app
