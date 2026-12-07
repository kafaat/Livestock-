import httpx

from common.api import DomainError


class HerdClient:
    def __init__(self, base_url: str, *, transport=None, timeout: float=5):
        self.base_url=base_url.rstrip('/')
        self.transport=transport
        self.timeout=timeout

    async def get_boundary_at(self, token: str, farm_id: str, boundary_id: str, at: str) -> dict:
        """Read an authorized immutable Core boundary fact through its public API."""
        import asyncio
        import json
        from urllib.parse import quote
        from uuid import UUID
        from common.correlation import current_correlation
        from services.herd.boundaries import validate_ring
        from services.herd.models import offset_datetime
        from services.herd.responses import Boundary

        headers = {'Authorization': 'Bearer ' + token}
        if current_correlation.get():
            headers['X-Correlation-ID'] = current_correlation.get()
        path = f'/v1/farms/{quote(farm_id,safe="")}/boundaries/{quote(boundary_id,safe="")}/at'
        try:
            async with asyncio.timeout(self.timeout + 1), httpx.AsyncClient(
                    base_url=self.base_url, transport=self.transport, timeout=self.timeout,
                    trust_env=False, follow_redirects=False) as client:
                async with client.stream('GET', path, params={'at': at}, headers=headers) as response:
                    raw = bytearray()
                    async for part in response.aiter_bytes(chunk_size=4096):
                        raw.extend(part)
                        if len(raw) > 131072:
                            raise ValueError('Boundary response too large')
            if response.status_code in {401, 403}:
                raise DomainError(response.status_code, 'BOUNDARY_UNAVAILABLE', 'حدود المرعى غير متاحة للحساب الحالي.')
            data = json.loads(raw)
            if response.status_code == 404:
                error = data.get('error') if isinstance(data, dict) else None
                if not isinstance(error, dict):
                    raise ValueError('Malformed boundary error response')
                code = error.get('code')
                if code == 'boundary_not_effective':
                    raise DomainError(404, 'BOUNDARY_NOT_EFFECTIVE', 'لا توجد نسخة حدود نافذة في الوقت المحدد.')
                raise DomainError(404, 'BOUNDARY_UNAVAILABLE', 'حدود المرعى غير موجودة في المزرعة الحالية.')
            if response.status_code != 200:
                raise DomainError(503, 'BOUNDARY_UNAVAILABLE', 'تعذر التحقق من نسخة حدود المرعى الآن.')
            if (not isinstance(data, dict) or data.get('farm_id') != farm_id
                    or data.get('boundary_id') != boundary_id or type(data.get('version')) is not int):
                raise ValueError('Mismatched boundary identity or version')
            result = Boundary.model_validate(data).model_dump()
            try:
                # Schema checks cover coordinate syntax; the producer's pure
                # validator also enforces a closed, simple WGS84 polygon.
                validate_ring(result['ring'])
            except DomainError as error:
                raise ValueError('Invalid boundary geometry') from error
            UUID(result['id'])
            offset_datetime(result['recorded_at'])
            if result['version'] < 1 or offset_datetime(result['effective_at']) > offset_datetime(at):
                raise ValueError('Boundary is not effective at the requested time')
            return result
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError) as error:
            raise DomainError(503, 'BOUNDARY_UNAVAILABLE', 'تعذر التحقق من نسخة حدود المرعى؛ لم يُحفظ إسناد مفترض.') from error

    async def get_shared_animals(self, token: str, farm_id: str) -> dict:
        from urllib.parse import quote
        from common.correlation import current_correlation
        import asyncio
        headers={'Authorization':'Bearer '+token}
        if current_correlation.get():headers['X-Correlation-ID']=current_correlation.get()
        try:
            async with asyncio.timeout(self.timeout+1),httpx.AsyncClient(base_url=self.base_url,transport=self.transport,
                        timeout=self.timeout,trust_env=False,follow_redirects=False) as client:
                async with client.stream('GET',f'/v1/farms/{quote(farm_id,safe="")}/shared/animals?limit=100',headers=headers) as response:
                    if response.status_code in {401,403}:
                        raise DomainError(response.status_code,'SHARE_UNAVAILABLE','المشاركة غير متاحة للحساب الحالي.')
                    if response.status_code!=200:raise DomainError(503,'SHARE_UNAVAILABLE','تعذر التحقق من المشاركة الحالية.')
                    raw=bytearray()
                    async for part in response.aiter_bytes(chunk_size=4096):
                        raw.extend(part)
                        if len(raw)>131072:raise ValueError('Share response too large')
            import json
            data=json.loads(raw)
            if not isinstance(data,dict) or not isinstance(data.get('items'),list) or len(data['items'])>100:
                raise ValueError('Invalid share response')
            if any(not isinstance(item,dict) or not isinstance(item.get('id'),str) or item.get('farm_id')!=farm_id
                   or type(item.get('can_locate')) is not bool for item in data['items']):
                raise ValueError('Mismatched share scope')
            return data
        except (httpx.HTTPError,TimeoutError,ValueError,TypeError) as error:
            raise DomainError(503,'SHARE_UNAVAILABLE','تعذر التحقق من المشاركة الحالية؛ لم تُعرض مواقع محفوظة.') from error

    async def get_animal(self, token: str, farm_id: str, animal_id: str) -> dict:
        # IDs are path segments generated locally, never external URLs.
        from urllib.parse import quote
        path=f'/v1/farms/{quote(farm_id,safe="")}/animals/{quote(animal_id,safe="")}'
        try:
            async with httpx.AsyncClient(base_url=self.base_url,transport=self.transport,
                                        timeout=self.timeout,trust_env=False,follow_redirects=False) as client:
                response=await client.get(path,headers={'Authorization':'Bearer '+token})
        except httpx.HTTPError as exc:
            raise DomainError(503,'HERD_UNAVAILABLE','تعذر التحقق من الحيوان الآن.') from exc
        if response.status_code in {401,403,404}:
            raise DomainError(response.status_code,'ANIMAL_UNAVAILABLE','الحيوان غير متاح ضمن المزرعة الحالية.')
        if response.status_code!=200:
            raise DomainError(503,'HERD_UNAVAILABLE','تعذر التحقق من الحيوان الآن.')
        try:
            data=response.json()
        except (ValueError,UnicodeError) as exc:
            raise DomainError(503,'HERD_PROTOCOL_ERROR','تعذر قراءة سجل الحيوان.') from exc
        if not isinstance(data,dict) or data.get('id')!=animal_id or data.get('farm_id')!=farm_id:
            raise DomainError(503,'HERD_PROTOCOL_ERROR','تعذر مطابقة هوية الحيوان.')
        return data
