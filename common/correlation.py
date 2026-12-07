"""Bounded per-request correlation propagated across the owned HTTP services."""
from contextvars import ContextVar
from uuid import UUID, uuid4

current_correlation: ContextVar[str | None] = ContextVar('livestock_correlation', default=None)


class CorrelationMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        supplied = next((v for k, v in scope.get('headers', []) if k.lower() == b'x-correlation-id'), b'')
        try:
            value = str(UUID(supplied.decode('ascii'))) if len(supplied) == 36 else str(uuid4())
        except (ValueError, UnicodeError):
            value = str(uuid4())
        scope.setdefault('state', {})['correlation_id'] = value
        marker = current_correlation.set(value)

        async def traced_send(message):
            if message['type'] == 'http.response.start':
                message = dict(message)
                message['headers'] = [(k, v) for k, v in message.get('headers', []) if k.lower() != b'x-correlation-id']
                message['headers'].append((b'x-correlation-id', value.encode('ascii')))
            await send(message)
        try:
            await self.app(scope, receive, traced_send)
        finally:
            current_correlation.reset(marker)

