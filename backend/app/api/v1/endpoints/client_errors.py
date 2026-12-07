"""瀏覽器錯誤回報：在 FastAPI 解析 JSON 前限制串流本文。"""

from collections.abc import Callable, Coroutine

from fastapi import APIRouter, Request, Response, status
from fastapi.routing import APIRoute

from app.schemas.client_error import ClientErrorCreate
from app.services import client_errors


class _ClientErrorRequest(Request):
    async def body(self) -> bytes:
        if not hasattr(self, "_body"):
            try:
                self._body = await client_errors.read_report_body(self.stream())
            except client_errors.ClientErrorRejectedError:
                self.state.skip_access_log = True
                raise
        return self._body


class _ClientErrorRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[None, None, Response]]:
        handler = super().get_route_handler()

        async def limited_handler(request: Request) -> Response:
            limited_request = _ClientErrorRequest(request.scope, request.receive)
            # 在 FastAPI 的本文解析例外處理之外拒絕，保留 413／429 狀態碼。
            await limited_request.body()
            return await handler(limited_request)

        return limited_handler


router = APIRouter(prefix="/client-errors", tags=["瀏覽器錯誤"], route_class=_ClientErrorRoute)


@router.post(
    "",
    response_model=None,
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="回報瀏覽器錯誤",
    responses={
        413: {"description": "本文超過 4096 位元組"},
        429: {"description": "超過每分鐘額度"},
    },
)
async def report_client_error(payload: ClientErrorCreate) -> Response:
    client_errors.record_client_error(payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
