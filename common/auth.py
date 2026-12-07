from dataclasses import dataclass

import httpx

from common.api import DomainError
from common.correlation import current_correlation
from common.permissions import ROLE_PERMISSIONS


@dataclass(frozen=True)
class Principal:
    actor_id: str
    tenant_id: str
    farm_id: str
    role: str


class AccessClient:
    def __init__(self, base_url: str, *, transport=None, timeout: float = 5):
        self.base_url = base_url.rstrip('/')
        self.transport = transport
        self.timeout = timeout

    async def request(self, method: str, path: str, *, token=None, body=None):
        headers = {'Authorization': 'Bearer '+token} if token else {}
        if current_correlation.get():
            headers['X-Correlation-ID'] = current_correlation.get()
        try:
            async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport,
                                        timeout=self.timeout, trust_env=False, follow_redirects=False) as client:
                response = await client.request(method, path, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise DomainError(503, 'ACCESS_UNAVAILABLE', 'خدمة تسجيل الدخول والصلاحيات غير متاحة.') from exc
        if response.status_code == 204:
            return None
        try:
            data = response.json()
        except (ValueError, UnicodeError) as exc:
            raise DomainError(503, 'ACCESS_PROTOCOL_ERROR', 'تعذر التحقق من الصلاحيات.') from exc
        if response.is_error:
            error = data.get('error', {}) if isinstance(data, dict) else {}
            status = response.status_code if response.status_code in {400,401,403,404,409,422,429} else 503
            raise DomainError(status, error.get('code','ACCESS_UNAVAILABLE'),
                              error.get('message','تعذر التحقق من الصلاحيات.'),error.get('details'))
        if response.status_code != 200 or not isinstance(data, dict):
            raise DomainError(503, 'ACCESS_PROTOCOL_ERROR', 'تعذر التحقق من الصلاحيات.')
        return data

    async def authorize(self, token: str, farm_id: str, permission: str) -> Principal:
        data = await self.request('POST','/v1/authorize',token=token,
                                  body={'farm_id':farm_id,'permission':permission})
        fields = ('actor_id','tenant_id','farm_id','role')
        if any(not isinstance(data.get(k),str) or not data[k] for k in fields) or data['farm_id'] != farm_id:
            raise DomainError(503,'ACCESS_PROTOCOL_ERROR','تعذر مطابقة نطاق المزرعة.')
        if data['role'] not in ROLE_PERMISSIONS:
            raise DomainError(503,'ACCESS_PROTOCOL_ERROR','تعذر مطابقة الدور.')
        return Principal(*(data[k] for k in fields))
