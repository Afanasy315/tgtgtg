"""Передача обычного HLS с ограниченной очередью и повторным использованием соединений."""

import json
import os
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile
from time import monotonic, sleep

from curl_cffi import CurlShare, requests
from yt_dlp.downloader.hls import HlsFD
from yt_dlp.utils import DownloadError

from .routing import Route


def _fetch(session, fragment, buffer, retries):
    # Синхронный curl сохраняет соединение для следующего запроса этого же потока.
    for attempt in range(retries + 1):
        buffer.seek(0)
        buffer.truncate()
        try:
            response = session.get(fragment['url'], content_callback=buffer.write, max_redirects=5,
                                   accept_encoding='identity')
            status = response.status_code
            if status == 200 and buffer.tell():
                return
            error = f'HTTP {status}' if status != 200 else 'пустой ответ'
            if status not in (200, 408, 500, 502, 503, 504):
                break
        except requests.RequestsError as exc:
            error = f'ошибка сети {exc.code}'
        if attempt < retries:
            sleep(0.25 * 2 ** attempt)
    raise DownloadError(f"Не удалось получить фрагмент {fragment['frag_index']} ({error})")


class PooledHlsFD(HlsFD):
    """Парсинг плейлиста, имена файлов и завершение загрузки остаются у yt-dlp."""

    def download_and_append_fragments(self, ctx, fragments, info_dict, **kwargs):
        if (kwargs or ctx.get('live') or ctx['tmpfilename'] == '-' or info_dict.get('request_data')
                or info_dict.get('format_index') is not None or info_dict.get('ext') == 'vtt'
                or any(f.get('byte_range') or f.get('decrypt_info', {}).get('METHOD', 'NONE') != 'NONE'
                       or not f['url'].startswith(('https://', 'http://')) for f in fragments)):
            return super().download_and_append_fragments(ctx, fragments, info_dict, **kwargs)

        route = Route(proxy=self.params.get('proxy'))
        try:
            with requests.Session(
                headers=info_dict['http_headers'], cookies=self.ydl.cookiejar, curl_share=CurlShare(),
                interface=self.params.get('source_address'), trust_env=False, curl_options=route.curl_options,
                timeout=(self.params['socket_timeout'], self.params['socket_timeout']),
            ) as session:
                self._transfer(ctx, fragments, info_dict, session)
        except BaseException:
            ctx['dest_stream'].close()
            raise
        return self._finish_frag_download(ctx, info_dict)

    def _transfer(self, ctx, fragments, info, session):
        stream = ctx['dest_stream']
        resume = ctx['complete_frags_downloaded_bytes']
        done = ctx['fragment_index']
        # После возобновления yt-dlp может повторно выдать EXT-X-MAP с индексом 1.
        if done:
            fragments = [f for f in fragments if f['frag_index'] > done]
        total = done + len(fragments)
        committed = ctx['extra_state'].get('fastdl_bytes', resume if done else 0)
        if (not isinstance(committed, int) or not 0 <= committed <= resume
                or total not in (ctx['total_frags'], ctx['total_frags'] + 1)
                or ctx['extra_state'].get('fastdl_count', total) != total):
            raise DownloadError('Размер частичного файла не совпадает с данными для продолжения')
        if committed < resume:
            # Запись могла оборваться между добавлением байтов и сохранением индекса.
            stream.truncate(committed)
            stream.seek(committed)
        start = monotonic()
        workers = min(self.params['concurrent_fragment_downloads'], len(fragments))
        if not workers:
            return
        pending = deque()
        remaining = iter(fragments)
        pool = ThreadPoolExecutor(workers)
        try:
            while done < total:
                # Ограничиваем и память, и число запросов в случае задержки первого фрагмента.
                while len(pending) < workers * 2:
                    fragment = next(remaining, None)
                    if fragment is None:
                        break
                    buf = SpooledTemporaryFile(max_size=2 * 1024**2, dir=Path(ctx['tmpfilename']).parent)
                    pending.append((pool.submit(_fetch, session, fragment, buf, self.params['fragment_retries']), buf))
                future, buf = pending[0]
                future.result()
                buf.seek(0)
                copyfileobj(buf, stream, 256 * 1024)
                stream.flush()
                buf.close()
                pending.popleft()
                done += 1
                size = stream.tell()
                ctx.update(fragment_index=done, complete_frags_downloaded_bytes=size)
                ctx['extra_state'].update(fastdl_bytes=size, fastdl_count=total)
                self._checkpoint(ctx)
                elapsed = monotonic() - start
                speed = (size - committed) / elapsed if elapsed > 0 else 0
                estimated = size * total / done
                self._hook_progress({
                    'status': 'downloading', 'filename': ctx['filename'], 'tmpfilename': ctx['tmpfilename'],
                    'downloaded_bytes': size, 'total_bytes_estimate': estimated,
                    'fragment_index': done, 'fragment_count': total, 'elapsed': elapsed,
                    'speed': speed, 'eta': (estimated - size) / speed if speed else None,
                }, info)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            for _, buf in pending:
                buf.close()

    def _checkpoint(self, ctx):
        # Совместимый с yt-dlp индекс публикуется только после записи целого фрагмента.
        path = Path(self.ytdl_filename(ctx['filename']))
        tmp = path.with_suffix('.ytdl.tmp')
        tmp.write_text(json.dumps({'downloader': {
            'current_fragment': {'index': ctx['fragment_index']}, 'extra_state': ctx['extra_state'],
        }}), encoding='utf-8')
        os.replace(tmp, path)
