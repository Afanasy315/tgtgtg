"""Read the public profile embeds. No account cookies or developer keys."""

import html
import json
import re
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import aiohttp


@dataclass(frozen=True)
class Profile:
    platform: str
    username: str

    def __post_init__(self):
        if self.platform not in ("x", "instagram"):
            raise ValueError("Укажите x или instagram.")
        name = self.username.strip().lower()
        if "://" in name:
            url = urlsplit(name)
            hosts = ("x.com", "twitter.com") if self.platform == "x" else ("instagram.com",)
            if url.scheme not in ("http", "https") or url.netloc.removeprefix("www.") not in hosts:
                raise ValueError(f"Нужна ссылка на профиль {self.platform}.")
            name = url.path.strip("/")
        name = name.removeprefix("@")
        pattern = r"[a-z0-9_]{1,15}" if self.platform == "x" else r"[a-z0-9_.]{1,30}"
        if not re.fullmatch(pattern, name) or ".." in name or name.startswith(".") or name.endswith("."):
            raise ValueError(f"Неверное имя профиля {self.platform}.")
        object.__setattr__(self, "username", name)

    @property
    def url(self):
        if self.platform == "x":
            return f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{self.username}"
        return f"https://www.instagram.com/{self.username}/embed/"

    def __str__(self):
        return f"{self.platform}/@{self.username}"


@dataclass(frozen=True)
class Post:
    platform: str
    username: str
    id: str
    created_at: int
    text: str
    url: str
    images: list[str]
    seq: int = 0
    image_paths: list[str] = field(default_factory=list)
    photos_pending: bool = False

    @property
    def order(self):
        return self.created_at, int(self.id)


class SourceError(Exception):
    def __init__(self, message: str, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


def check_response(response):
    if response.status != 200:
        wait = response.headers.get("Retry-After", "")
        seconds = int(wait) if wait.isdecimal() else 0
        reset = response.headers.get("X-Rate-Limit-Reset", "")
        if response.status == 429 and reset.isdecimal():
            seconds = max(seconds, int(reset) - int(time.time()) + 1)
        raise SourceError(f"HTTP {response.status}", seconds)


def parse_x(profile: Profile, page: str) -> list[Post]:
    marker = re.search(r'<script\b[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>\s*', page)
    if not marker:
        raise SourceError("Виджет X недоступен или изменился.")
    data, _ = json.JSONDecoder().raw_decode(page, marker.end())
    entries = data["props"]["pageProps"]["timeline"]["entries"]
    posts = []
    for entry in entries:
        if entry["type"] != "tweet":
            continue
        tweet = entry["content"]["tweet"]
        if tweet["user"]["screen_name"].lower() != profile.username or tweet.get("retweeted_status"):
            continue
        post_id = tweet["id_str"]
        entities = tweet.get("entities", {})
        media = tweet.get("extended_entities", entities).get("media", [])
        text = tweet.get("full_text") or tweet.get("text", "")
        for item in media:
            if item.get("url"):
                text = text.replace(item["url"], "")
        for link in entities.get("urls", []):
            if link.get("expanded_url"):
                text = text.replace(link["url"], link["expanded_url"])
        posts.append(Post("x", profile.username, post_id,
                          int(parsedate_to_datetime(tweet["created_at"]).timestamp()),
                          html.unescape(text).strip(), f"https://x.com/{profile.username}/status/{post_id}",
                          [m["media_url_https"] for m in media
                           if m.get("type", "photo") == "photo" and m.get("media_url_https")]))
    if not entries:
        raise SourceError("X не вернул ленту. Проверьте, открыт ли профиль.")
    return posts


def instagram_data(page: str) -> dict:
    # The widget embeds a second JSON document inside a JS string. Never execute JS.
    marker = re.search(r'"contextJSON"\s*:\s*', page)
    if not marker:
        raise SourceError("Профиль Instagram не отдаёт публичный виджет.")
    raw, _ = json.JSONDecoder().raw_decode(page, marker.end())
    return json.loads(raw)


def instagram_photos(media: dict) -> tuple[list[str], bool]:
    children = media.get("edge_sidecar_to_children", {}).get("edges", [])
    if not children and media.get("__typename") == "GraphSidecar":
        # The profile can expose only the cover. Look up the post before numbering its photos.
        return [], True
    items = [edge["node"] for edge in children] if children else [media]
    photos = [item for item in items if not item.get("is_video") and item.get("__typename") != "GraphVideo"]
    urls = []
    for photo in photos:
        url = photo.get("display_url")
        if not url and photo.get("display_resources"):
            url = max(photo["display_resources"], key=lambda r: r["config_width"]).get("src")
        if not url:
            return [], True
        urls.append(url)
    return urls, False


def parse_instagram(profile: Profile, page: str) -> list[Post]:
    context = instagram_data(page)["context"]
    if context["username"].lower() != profile.username:
        raise SourceError("Instagram вернул другой профиль.")
    posts = []
    for entry in context["graphql_media"]:
        media = entry["shortcode_media"]
        captions = media.get("edge_media_to_caption", {}).get("edges", [])
        text = "\n".join(edge["node"]["text"] for edge in captions)
        images, pending = instagram_photos(media)
        posts.append(Post("instagram", profile.username, str(media["id"]),
                          int(media["taken_at_timestamp"]), text,
                          f"https://www.instagram.com/p/{media['shortcode']}/", images,
                          photos_pending=pending))
    if not posts and context.get("posts_count"):
        raise SourceError("Instagram скрыл публикации из виджета.")
    return posts


async def fetch(session: aiohttp.ClientSession, profile: Profile) -> list[Post]:
    async with session.get(profile.url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=25)) as r:
        check_response(r)
        page = await r.text()
    parser = parse_x if profile.platform == "x" else parse_instagram
    try:
        return sorted(parser(profile, page), key=lambda post: post.order)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, IndexError) as exc:
        raise SourceError("Не удалось прочитать формат публикаций.") from exc


async def latest(platform: str, username: str, *, media_dir=None) -> Post | None:
    """Save photos of the latest visible post without changing the subscription cursor."""
    from .photos import DEFAULT_MEDIA, save_photos

    profile = Profile(platform, username)
    async with aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar()) as session:
        posts = await fetch(session, profile)
        if not posts:
            return None
        post, _ = await save_photos(session, posts[-1], media_dir or DEFAULT_MEDIA)
        return post
