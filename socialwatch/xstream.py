"""Optional low-latency X Filtered Stream for the selected handles."""

import asyncio
import json
import logging
from datetime import datetime

import aiohttp

from .sources import Post, Profile, SourceError, check_response

STREAM = "https://api.x.com/2/tweets/search/stream"
RULES = STREAM + "/rules"
FIELDS = {
    "tweet.fields": "author_id,created_at,attachments,note_tweet,referenced_tweets",
    "expansions": "author_id,attachments.media_keys",
    "user.fields": "username",
    "media.fields": "media_key,type,url,preview_image_url",
}
log = logging.getLogger(__name__)


def parse_event(event: dict, names: set[str]) -> Post | None:
    if "data" not in event:
        raise SourceError("X прислал служебное сообщение вместо поста.")
    data = event["data"]
    includes = event.get("includes", {})
    users = {user["id"]: user["username"].lower() for user in includes.get("users", [])}
    name = users.get(data["author_id"])
    if name not in names or any(r["type"] == "retweeted" for r in data.get("referenced_tweets", [])):
        return None
    media = {m["media_key"]: m.get("url") or m.get("preview_image_url")
             for m in includes.get("media", []) if m.get("type", "photo") == "photo"}
    keys = data.get("attachments", {}).get("media_keys", [])
    created = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
    return Post("x", name, data["id"], int(created.timestamp()),
                data.get("note_tweet", {}).get("text") or data["text"],
                f"https://x.com/{name}/status/{data['id']}", [media[k] for k in keys if media.get(k)])


async def stream_x(session, names: set[str], token: str, archive):
    headers = {"Authorization": f"Bearer {token}"}
    created = []

    async def rules(payload=None):
        method = "GET" if payload is None else "POST"
        async with session.request(method, RULES, headers=headers, json=payload,
                                   allow_redirects=False, timeout=aiohttp.ClientTimeout(total=15)) as res:
            if res.status != 201:
                check_response(res)
            return await res.json()

    ready = False
    delay = 5
    try:
        while True:
            try:
                if not ready:
                    existing = {r["value"].lower() for r in (await rules()).get("data", [])}
                    missing = [f"from:{name} -is:retweet" for name in sorted(names)
                               if f"from:{name} -is:retweet" not in existing]
                    if missing:
                        result = await rules({"add": [{"value": v, "tag": "socialwatch"} for v in missing]})
                        created.extend(r["id"] for r in result.get("data", []))
                        if result.get("errors") or len(result.get("data", [])) != len(missing):
                            raise SourceError("X не принял часть правил.", 60)
                    ready = True
                timeout = aiohttp.ClientTimeout(total=None, connect=20, sock_read=40)
                async with session.get(STREAM, params=FIELDS, headers=headers, timeout=timeout,
                                       allow_redirects=False) as response:
                    check_response(response)
                    log.info("Поток X подключён")
                    async for line in response.content:
                        if not line.strip():
                            continue
                        post = parse_event(json.loads(line), names)
                        if post:
                            archive.record(Profile("x", post.username), [post], stream=True)
                        delay = 5
                raise SourceError("Поток X закрыл соединение.")
            except (aiohttp.ClientError, asyncio.TimeoutError, SourceError, KeyError, TypeError,
                    AttributeError, ValueError) as exc:
                wait = max(delay, getattr(exc, "retry_after", 0))
                log.warning("Поток X недоступен (%s), повтор через %d с. Опрос продолжается.",
                            exc if isinstance(exc, SourceError) else type(exc).__name__, wait)
                await asyncio.sleep(wait)
                delay = min(delay * 2, 900)
    finally:
        # Only remove IDs created in this run. The app may have other consumers.
        if created:
            try:
                result = await rules({"delete": {"ids": created}})
                if result.get("errors"):
                    raise SourceError("X не удалил правила")
            except (aiohttp.ClientError, asyncio.TimeoutError, SourceError, ValueError):
                log.warning("Не получилось убрать правила X с ID %s. Проверьте их вручную.", created)
