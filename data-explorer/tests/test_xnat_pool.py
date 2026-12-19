"""Requests to XNAT share connections, but never a cookie XNAT set for another request."""

import asyncio

from data_explorer_app import xnat
from data_explorer_app.settings import Settings


async def _xnat(opened: list[int], cookies: list[str | None]) -> asyncio.Server:
    """An HTTP/1.1 server that keeps connections open and sets a session cookie on every reply."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        opened.append(1)
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode().split("\r\n")
                cookies.append(
                    next(
                        (
                            x.split(":", 1)[1].strip()
                            for x in lines
                            if x.lower().startswith("cookie:")
                        ),
                        None,
                    )
                )
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nSet-Cookie: JSESSIONID=first\r\n\r\nok"
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            writer.close()

    return await asyncio.start_server(serve, "127.0.0.1", 0)


def test_requests_share_one_connection_but_not_a_cookie():
    opened: list[int] = []
    cookies: list[str | None] = []

    async def run() -> list[str]:
        server = await _xnat(opened, cookies)
        settings = Settings(
            xnat_api_url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        )
        bodies = []
        for token in ("alice", "bob"):
            client = xnat._client(settings, token, 10)
            try:
                bodies.append((await client.get("/data/version")).text)
            finally:
                await client.aclose()
        server.close()
        return bodies

    assert asyncio.run(run()) == ["ok", "ok"]
    assert len(opened) == 1
    assert cookies == [None, None]
