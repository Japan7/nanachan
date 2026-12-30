import asyncio
import base64
from functools import cache
from types import CoroutineType
from typing import Any, Callable, cast

import backoff
from aiohttp import ClientResponse

from nanachan.nanapi._client import ClientSession, get_session
from nanachan.nanapi._client import Error as Error  # noqa: F401
from nanachan.nanapi._client import Success as Success  # noqa: F401
from nanachan.nanapi._client import success as success
from nanachan.nanapi.model import Body_client_login
from nanachan.settings import NANAPI_CLIENT_PASSWORD, NANAPI_CLIENT_USERNAME, NANAPI_URL

bearer_token: str | None = None
bearer_ready = asyncio.Event()
load_lock = asyncio.Lock()


def check_invalid(r: ClientResponse):
    return r.status in (502, 520, 522) or (
        'text/plain' in r.headers.get('Content-Type', '') and r.status == 404
    )


async def load_bearer_token():
    global bearer_token
    if load_lock.locked():
        return
    async with load_lock:
        bearer_ready.clear()

        session = get_session(NANAPI_URL)
        session_backoff = backoff.on_predicate(backoff.expo, check_invalid)
        session._request = session_backoff(session._request)  # pyright: ignore[reportPrivateUsage]

        body = Body_client_login(
            grant_type='password', username=NANAPI_CLIENT_USERNAME, password=NANAPI_CLIENT_PASSWORD
        )
        resp = await session.client.client_login(body)
        resp = resp.raise_exc()

        bearer_token = resp.result.access_token
        bearer_ready.set()


@cache
def get_nanapi() -> ClientSession:
    session = get_session(NANAPI_URL)

    session_backoff = backoff.on_predicate(backoff.expo, check_invalid)

    async def auth_on_backoff(details):
        await load_bearer_token()
        await bearer_ready.wait()

    auth_backoff = backoff.on_predicate(
        backoff.expo, lambda r: r.status == 401, max_tries=2, on_backoff=auth_on_backoff
    )

    session._request = auth_backoff(session_backoff(wrap_request(session._request)))  # pyright: ignore[reportPrivateUsage]

    return session


@cache
def get_nanapi_basic_auth(username: str, password: str) -> ClientSession:
    session = get_session(NANAPI_URL)

    session._request = wrap_basic_auth(session._request, username, password)  # type: ignore[reportPrivateUsage]

    return session


def wrap_request[**P, T](
    _request: Callable[P, CoroutineType[Any, Any, T]],
) -> Callable[P, CoroutineType[Any, Any, T]]:
    """Adds bearer authorization token to requests"""

    async def _wrapped(*args: P.args, **kwargs: P.kwargs):
        if not bearer_ready.is_set():
            await load_bearer_token()
        await bearer_ready.wait()
        headers = {'Authorization': f'Bearer {bearer_token}'}
        cast(dict[str, Any], kwargs.setdefault('headers', {})).update(headers)
        return await _request(*args, **kwargs)

    return _wrapped


def wrap_basic_auth[**P, T](
    _request: Callable[P, CoroutineType[Any, Any, T]], username: str, password: str
) -> Callable[P, CoroutineType[Any, Any, T]]:
    """Adds basic authorization header to requests"""
    basic_hash = base64.b64encode(f'{username}:{password}'.encode()).decode()

    async def _wrapped(*args: P.args, **kwargs: P.kwargs):
        headers = {'Authorization': f'Basic {basic_hash}'}
        cast(dict[str, Any], kwargs.setdefault('headers', {})).update(headers)
        return await _request(*args, **kwargs)

    return _wrapped
