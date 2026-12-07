"""Small shared protocol helpers; no business data or shared domain database."""
import logging
import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from common.body_guard import JsonBodyGuard
from common.correlation import CorrelationMiddleware


class DomainError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def install_errors(app: FastAPI) -> None:
    app.add_middleware(JsonBodyGuard,maximum=65536)
    app.add_middleware(CorrelationMiddleware)

    def trace(request):
        return getattr(request.state, 'correlation_id', None)
    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        headers = {'WWW-Authenticate': 'Bearer'} if exc.status == 401 else None
        return JSONResponse({'error': {'code': exc.code, 'message': exc.message,
                            'details': exc.details, 'correlation_id': trace(request)}}, status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Never echo passwords, bearer tokens or rejected personal data.
        fields = [{'path': list(e['loc']), 'type': e['type'], 'message': e['msg']}
                  for e in exc.errors()]
        return JSONResponse({'error': {'code': 'VALIDATION_ERROR',
                            'message': 'راجع الحقول المدخلة.', 'details': {'fields': fields}, 'correlation_id': trace(request)}},
                            status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse({'error': {'code': 'HTTP_ERROR',
                            'message': str(exc.detail), 'details': {}, 'correlation_id': trace(request)}}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        logging.getLogger('livestock').error('Unhandled %s in %s',type(exc).__name__,request.url.path)
        return JSONResponse({'error': {'code': 'INTERNAL_ERROR',
                            'message': 'تعذر إكمال العملية. احتفظ بمعرفها وأعد التحقق.',
                            'details': {}, 'correlation_id': trace(request)}}, status_code=500,
                            headers={'X-Correlation-ID':trace(request)} if trace(request) else {})


def require_key(request: Request) -> str:
    key = request.headers.get('idempotency-key', '')
    if not key:
        raise DomainError(400, 'IDEMPOTENCY_KEY_REQUIRED', 'يلزم معرف ثابت للعملية.')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{7,127}', key):
        raise DomainError(400, 'INVALID_IDEMPOTENCY_KEY', 'معرف العملية غير صالح.')
    return key


def bearer_token(request: Request) -> str:
    authorization = request.headers.get('authorization', '')
    match = re.fullmatch(r'Bearer ([A-Za-z0-9._~-]{20,512})', authorization, re.IGNORECASE)
    if not match:
        raise DomainError(401, 'UNAUTHENTICATED', 'سجل الدخول للمتابعة.')
    return match.group(1)
