"""Bound and validate actual JSON bytes before parsing or forwarding them."""
from collections import deque
import json
import math

from starlette.responses import JSONResponse


def _reject_constant(value):
    raise ValueError('Nonfinite JSON number')


def _unicode_and_numbers(value):
    if isinstance(value,str):
        value.encode('utf-8',errors='strict')
    elif isinstance(value,float) and not math.isfinite(value):
        raise ValueError('Nonfinite JSON number')
    elif isinstance(value,dict):
        for key,item in value.items():
            key.encode('utf-8',errors='strict');_unicode_and_numbers(item)
    elif isinstance(value,list):
        for item in value:_unicode_and_numbers(item)


class JsonBodyGuard:
    def __init__(self,app,maximum:int=65536):
        self.app=app;self.maximum=maximum

    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or scope['method'] in {'GET','HEAD','OPTIONS'}:
            return await self.app(scope,receive,send)
        messages=deque();chunks=[];size=0
        while True:
            message=await receive();messages.append(message)
            if message['type']=='http.disconnect':break
            body=message.get('body',b'');size+=len(body)
            if size>self.maximum:
                return await self.reject(scope,receive,send,413,'PAYLOAD_TOO_LARGE','الطلب أكبر من الحد المسموح.')
            chunks.append(body)
            if not message.get('more_body',False):break
        body=b''.join(chunks)
        if body:
            try:
                value=json.loads(body.decode('utf-8'),parse_constant=_reject_constant)
                _unicode_and_numbers(value)
            except (ValueError,UnicodeError,RecursionError):
                return await self.reject(scope,receive,send,400,'INVALID_JSON','تعذر قراءة الطلب. تحقق من صيغة البيانات.')
        async def replay():
            if messages:return messages.popleft()
            return await receive()
        return await self.app(scope,replay,send)

    @staticmethod
    async def reject(scope,receive,send,status,code,message):
        response=JSONResponse({'error':{'code':code,'message':message,'details':{}}},status_code=status,
                              headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
        return await response(scope,receive,send)
