"""Local, read-only JSON history and a live Server-Sent Events endpoint."""

import json
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict

from aiohttp import web

from .archive import Archive


def cursor(request, default=0):
    raw = request.headers.get("Last-Event-ID", request.query.get("after", str(default)))
    if not raw.isdecimal() or len(raw) > 19 or int(raw) > 2**63 - 1:
        raise web.HTTPBadRequest(text="after должен быть целым неотрицательным числом.")
    return int(raw)


def application(archive: Archive):
    async def history(request):
        return web.json_response([asdict(p) for p in archive.history(cursor(request))])

    async def events(request):
        after = cursor(request, archive.cursor)
        response = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-store",
        })
        await response.prepare(request)
        while True:
            posts = archive.history(after)
            if not posts and not await archive.wait_for_change(20):
                await response.write(b": keep-alive\n\n")
            for post in posts:
                data = json.dumps(asdict(post), ensure_ascii=False)
                await response.write(f"id: {post.seq}\ndata: {data}\n\n".encode())
                after = post.seq

    app = web.Application()
    app.router.add_get("/posts", history)
    app.router.add_get("/events", events, allow_head=False)
    return app


@asynccontextmanager
async def serve(archive, port):
    runner = web.AppRunner(application(archive), handler_cancellation=True, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        logging.info("Локальный API http://127.0.0.1:%d/posts и /events", port)
        yield
    finally:
        await runner.cleanup()
