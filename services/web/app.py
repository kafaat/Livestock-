"""Same-origin web boundary. Domain services remain separate applications."""
import asyncio
import hashlib
import hmac
import json
import re
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx
from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles

from common.api import DomainError, install_errors, require_key
from common.correlation import current_correlation
from services.web.contracts import ROUTES, public_signature

STATIC=Path(__file__).with_name('static')


class LoginInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    username:StrictStr=Field(min_length=1,max_length=128)
    password:StrictStr=Field(min_length=1,max_length=128)


class EmptyBody(BaseModel):
    model_config=ConfigDict(extra="forbid")


def origin(value):
    parsed=urlsplit(value)
    if (parsed.scheme not in {"http","https"} or not parsed.hostname or parsed.path not in {"","/"}
            or "?" in value or "#" in value or chr(92) in value
            or parsed.username is not None or parsed.password is not None
            or any(ord(char)<=32 or ord(char)==127 for char in value)
            or (parsed.port is not None and not 1<=parsed.port<=65535)):
        raise ValueError("Configure an explicit HTTP(S) origin without path or credentials.")
    return value.rstrip("/")


def create_app(*,access_url:str,herd_url:str,operations_url:str,public_origin:str,
               allow_insecure_local:bool=False,transports:dict|None=None,tracking_url:str|None=None,
               economics_url:str|None=None,adapter_url:str|None=None) -> FastAPI:
    public_origin=origin(public_origin)
    parsed=urlsplit(public_origin)
    secure=parsed.scheme=="https"
    if not secure and not (allow_insecure_local and parsed.hostname in {"127.0.0.1","localhost","::1"}):
        raise ValueError("HTTP cookies allowed only in explicitly selected loopback local mode")
    transports=transports or {}
    urls={name:origin(value) for name,value in {"access":access_url,"herd":herd_url,
          "operations":operations_url,"tracking":tracking_url,"economics":economics_url,"adapter":adapter_url}.items()
          if value is not None}
    cookie_name="__Host-livestock_session" if secure else "livestock_local_session"
    binding_cookie="__Host-livestock_oidc" if secure else "livestock_local_oidc"
    app=FastAPI(title="Livestock web",version="8.0.0",docs_url=None,redoc_url=None)
    app.state.cookie_name=cookie_name

    @app.middleware('http')
    async def browser_boundary(request:Request,call_next):
        def reject(status,code,message):
            return JSONResponse({"error":{"code":code,"message":message,"details":{},
                                 "correlation_id":current_correlation.get()}},status_code=status,
                                headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
                                         "Referrer-Policy":"no-referrer"})
        # Host is not used to construct the trusted origin or upstream URLs.
        try:
            actual_host=urlsplit('//'+request.headers.get('host','')).hostname
        except ValueError:
            actual_host=None
        if actual_host is None or actual_host.lower()!=parsed.hostname.lower():
            return reject(400,'INVALID_HOST','عنوان التطبيق غير صالح.')
        if request.method not in {'GET','HEAD','OPTIONS'}:
            if request.headers.get('origin')!=public_origin:
                return reject(403,'ORIGIN_REJECTED','افتح النموذج من عنوان التطبيق نفسه.')
            if request.headers.get('content-type','').split(';',1)[0].strip().lower()!='application/json':
                return reject(415,'JSON_REQUIRED','صيغة الطلب غير صالحة.')
            length=request.headers.get('content-length')
            attachment=(request.url.path=="/v1/livestock/attachments" or
                        re.fullmatch(r"/api/farms/[A-Za-z0-9._-]{1,128}/attachments",request.url.path))
            maximum=3*1024*1024 if attachment else 65536
            if length and (not length.isdecimal() or len(length)>10 or int(length)>maximum):
                return reject(413,'PAYLOAD_TOO_LARGE','الطلب أكبر من الحد المسموح.')
        response=await call_next(request)
        response.headers.setdefault('Cache-Control','no-store')
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        if secure:
            response.headers['Strict-Transport-Security']='max-age=31536000'
        return response

    def cookie_token(request):
        token=request.cookies.get(cookie_name)
        if not token or not re.fullmatch(r'[A-Za-z0-9._~-]{20,512}',token):
            raise DomainError(401,'UNAUTHENTICATED','سجل الدخول للمتابعة.')
        return token

    async def session(request):
        return await access_data('GET','/v1/session',token=cookie_token(request))

    async def authorize_write(request):
        current=await session(request)
        supplied=request.headers.get('x-csrf-token','')
        expected=current.get('csrf_token')
        if not isinstance(expected,str) or not supplied or len(supplied)>128 or not hmac.compare_digest(supplied.encode(),expected.encode()):
            raise DomainError(403,'CSRF_REJECTED','انتهت صلاحية النموذج. حدّث الجلسة ثم أعد المحاولة.')
        guard_names=("x-operation-actor","x-operation-tenant")
        if any(name in request.headers for name in guard_names):
            user=current.get("user",{})
            if (not isinstance(user,dict) or not all(isinstance(user.get(k),str) and user[k] for k in ("id","tenant_id"))
                    or any(len(request.headers.getlist(name))!=1 for name in guard_names)
                    or request.headers.get(guard_names[0])!=user["id"]
                    or request.headers.get(guard_names[1])!=user["tenant_id"]):
                raise DomainError(403,"OPERATION_SCOPE_CHANGED","تغيرت جلسة المستخدم أو المؤسسة منذ حفظ العملية.")

    def bad_upstream():
        return DomainError(503,"SERVICE_PROTOCOL_ERROR","تعذر قراءة استجابة الخدمة.")

    async def upstream(service,method,path,*,token=None,body=None,key=None,params=None,binary=False):
        if service not in urls:
            raise DomainError(503,"SERVICE_NOT_CONFIGURED","هذه الخدمة غير مهيأة.")
        headers={"Accept-Encoding":"identity"}
        if token:
            headers["Authorization"]="Bearer "+token
        if key:
            headers["Idempotency-Key"]=key
        if current_correlation.get():
            headers["X-Correlation-ID"]=current_correlation.get()
        try:
            async with asyncio.timeout(12),httpx.AsyncClient(base_url=urls[service],transport=transports.get(service),
                    timeout=8,trust_env=False,follow_redirects=False) as client:
                async with client.stream(method,path,headers=headers,json=body,params=params) as response:
                    status=response.status_code
                    if status==204:
                        return status,{},None
                    if status not in {200,201,400,401,403,404,409,412,413,415,422,429,500,502,503,504}:
                        raise bad_upstream()
                    is_file=binary and status==200
                    media=response.headers.get("content-type","").split(";",1)[0].strip().lower()
                    if not is_file and media!="application/json":
                        raise bad_upstream()
                    if is_file and media not in {"text/plain","image/png","image/jpeg","audio/wav"}:
                        raise bad_upstream()
                    if response.headers.get("content-encoding","identity").lower()!="identity":
                        raise bad_upstream()
                    maximum=2*1024*1024 if is_file else 2_000_000
                    length=response.headers.get("content-length")
                    if length and (not length.isdecimal() or len(length)>10 or int(length)>maximum):
                        raise bad_upstream()
                    content=bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if len(content)+len(chunk)>maximum:
                            raise bad_upstream()
                        content.extend(chunk)
                    if is_file:
                        digest=hashlib.sha256(content).hexdigest()
                        if digest!=response.headers.get("x-content-sha256"):
                            raise bad_upstream()
                        return status,{"Content-Type":media,"Content-Disposition":"attachment; filename=livestock-evidence",
                                       "Cache-Control":"private, no-store","X-Content-SHA256":digest},bytes(content)
                    def nonfinite(_value):
                        raise ValueError("Nonfinite JSON from upstream")
                    result=json.loads(content,parse_constant=nonfinite)
                    if not isinstance(result,dict):
                        raise bad_upstream()
                    return status,{k:v for k,v in response.headers.items() if k.lower() in
                                   {"idempotent-replay","idempotency-replayed"}},result
        except (httpx.HTTPError,TimeoutError) as exc:
            raise DomainError(503,"SERVICE_UNAVAILABLE","تعذر تأكيد نتيجة العملية. احتفظ بها وتحقق قبل تكرارها.") from exc
        except (ValueError,UnicodeError,RecursionError) as exc:
            raise bad_upstream() from exc

    async def access_data(method,path,**options):
        status,_,data=await upstream("access",method,path,**options)
        if status>=400:
            error=data.get("error",{})
            if not isinstance(error,dict):
                raise bad_upstream()
            raise DomainError(status,error.get("code","ACCESS_UNAVAILABLE"),
                              error.get("message","تعذر التحقق من الجلسة."),error.get("details"))
        return data

    def establish(response,token):
        if not isinstance(token,str) or not re.fullmatch(r"[a-zA-Z0-9._~-]{20,512}",token):
            raise bad_upstream()
        response.set_cookie(cookie_name,token,httponly=True,secure=secure,samesite="strict",path="/",max_age=86400)
        return response

    def query_values(request,allowed):
        query=request.query_params
        if (len(query.multi_items())!=len(query) or any(k not in allowed or len(v)>1024 for k,v in query.items())):
            raise DomainError(422,"INVALID_QUERY","حقول الاستعلام غير صالحة.")
        return dict(query)

    async def forward(request,route,canonical,farm_id):
        token=cookie_token(request)
        posting=request.method=="POST"
        allowed=set() if posting else set(route.query)
        if canonical:
            allowed.add("farm_id")
        query=query_values(request,allowed)
        query.pop("farm_id",None)
        query={name:str(UUID(value)) if name.endswith('_id') else value for name,value in query.items()}
        if route.service=="web":
            from services.web.assistant import explain
            return await explain(route.suffix.removeprefix("assistant/"),farm_id,query,token,access_data,upstream)
        body=key=None
        if posting:
            await authorize_write(request)
            body=await request.json()
            if "operation_id" in body:
                operation=body.pop("operation_id")
                if not isinstance(operation,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}",operation):
                    raise DomainError(400,"INVALID_IDEMPOTENCY_KEY","معرف العملية غير صالح.")
                if "idempotency-key" in request.headers and require_key(request)!=operation:
                    raise DomainError(409,"OPERATION_ID_CONFLICT","معرف العملية لا يطابق رأس الإعادة.")
                key=operation
            else:
                key=require_key(request)
        suffix=(route.upstream or route.suffix).format_map(request.path_params)
        path=f"/v1/farms/{quote(farm_id,safe='')}/{suffix}"
        status,headers,data=await upstream(route.service,request.method,path,token=token,body=body,key=key,
                                           params=query,binary=route.binary)
        if data is None or isinstance(data,bytes):
            return Response(data,status_code=status,headers=headers)
        return JSONResponse(data,status_code=status,headers=headers)

    @app.get('/health/live')
    def live():return {'status':'live','service':'web'}

    @app.get('/health/ready')
    async def ready():
        if not (STATIC/'index.html').is_file():
            raise DomainError(503,'UI_NOT_READY','الواجهة غير جاهزة.')
        responses=await asyncio.gather(*(upstream(name,'GET','/health/ready') for name in urls if name!='adapter'),
                                       return_exceptions=True)
        if any(isinstance(r,Exception) or r[0]!=200 for r in responses):
            raise DomainError(503,'DEPENDENCY_NOT_READY','إحدى خدمات التطبيق غير جاهزة.')
        return {'status':'ready','service':'web','edition':'standalone'}

    @app.post('/api/login')
    async def login(payload:LoginInput):
        data=await access_data("POST","/v1/login",body=payload.model_dump())
        token=data.pop("access_token",None)
        return establish(JSONResponse(data),token)

    @app.get("/api/oidc/config")
    async def oidc_config():
        data=await access_data("GET","/v1/oidc/config")
        if type(data.get("enabled")) is not bool:
            raise bad_upstream()
        return {"enabled":data["enabled"]}

    @app.post("/api/oidc/start")
    async def oidc_start(payload:EmptyBody):
        data=await access_data("POST","/v1/oidc/start",body={})
        target=data.get("authorization_url")
        parsed_target=urlsplit(target) if isinstance(target,str) else None
        binding=data.get("browser_binding")
        if (not parsed_target or not parsed_target.hostname or len(target)>4096 or parsed_target.fragment
                or parsed_target.username is not None or parsed_target.password is not None
                or (parsed_target.scheme!="https" and not (allow_insecure_local and parsed_target.scheme=="http"
                                                           and parsed_target.hostname in {"127.0.0.1","localhost","::1"}))
                or data.get("expires_in")!=300 or not isinstance(binding,str)
                or not re.fullmatch(r"[A-Za-z0-9_~-]{16,128}",binding)):
            raise bad_upstream()
        response=JSONResponse({"authorization_url":target,"expires_in":300})
        response.set_cookie(binding_cookie,binding,httponly=True,secure=secure,samesite="lax",path="/",max_age=300)
        return response

    @app.get("/api/oidc/callback")
    async def oidc_callback(request:Request):
        try:
            query=query_values(request,{"code","state"})
            binding=request.cookies.get(binding_cookie,"")
            if not re.fullmatch(r"[A-Za-z0-9_~-]{16,128}",binding):
                raise DomainError(401,"BINDING_REQUIRED","تعذر ربط عملية الدخول بهذا المتصفح.")
            if not 1<=len(query.get("code",""))<=1024 or not 20<=len(query.get("state",""))<=128:
                raise DomainError(400,"INVALID_CALLBACK","بيانات عودة تسجيل الدخول غير صالحة.")
            data=await access_data("POST","/v1/oidc/callback",body=dict(query,browser_binding=binding))
            response=establish(RedirectResponse("/",status_code=303),data.get("access_token"))
        except DomainError as exc:
            response=JSONResponse({"error":{"code":"OIDC_CALLBACK_FAILED","message":"تعذر إكمال تسجيل الدخول.",
                                  "details":{},"correlation_id":current_correlation.get()}},status_code=exc.status)
        response.delete_cookie(binding_cookie,path="/",secure=secure,httponly=True,samesite="lax")
        return response

    @app.get('/api/session')
    async def read_session(request:Request):return await session(request)

    @app.post('/api/logout')
    async def logout(request:Request):
        await authorize_write(request)
        await access_data('POST','/v1/logout',token=cookie_token(request))
        response=Response(status_code=204)
        response.delete_cookie(cookie_name,path='/',secure=secure,httponly=True,samesite='strict')
        return response

    legacy_ids={
        ("animals","GET"):"listAnimals",("animals","POST"):"createAnimal",
        ("animals/{animal_id}/weights","GET"):"listWeights",("animals/{animal_id}/weights","POST"):"recordWeight",
        ("feed-lots","GET"):"listFeedLots",("feed-lots","POST"):"createFeedLot",
        ("feed-issues","GET"):"listFeedIssues",("feed-issues","POST"):"createFeedIssue",
    }

    def register(route,method,canonical):
        prefix="/v1/livestock/" if canonical else "/api/farms/{farm_id}/"
        async def handler(request,farm_id,**_):
            return await forward(request,route,canonical,farm_id)
        handler.__signature__=public_signature(route,method)
        identifier=re.sub(r"[^a-zA-Z0-9-]+","_",prefix+route.suffix).strip("_")
        app.add_api_route(prefix+route.suffix,handler,methods=[method],operation_id=legacy_ids.get((route.suffix,method),method.lower()+"_"+identifier) if not canonical else method.lower()+"_"+identifier)

    for route in ROUTES:
        for canonical in (False,True):
            if route.read:
                register(route,"GET",canonical)
            if route.command:
                register(route,"POST",canonical)

    @app.get("/sw.js",include_in_schema=False)
    def service_worker():
        worker=STATIC/"sw.js"
        if not worker.is_file():
            raise DomainError(503,"WORKER_NOT_READY","ملف تشغيل الواجهة غير متاح.")
        return FileResponse(worker,media_type="application/javascript",headers={"Service-Worker-Allowed":"/"})

    @app.get('/',include_in_schema=False)
    def index():return FileResponse(STATIC/'index.html')

    app.mount('/static',StaticFiles(directory=STATIC),name='static')
    install_errors(app)
    return app
