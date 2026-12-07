import httpx

from common.api import DomainError


class HerdClient:
    def __init__(self, base_url: str, *, transport=None, timeout: float=5):
        self.base_url=base_url.rstrip('/')
        self.transport=transport
        self.timeout=timeout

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
