import io
import os
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from yt_dlp.networking import Response

import compare
from fastdl import FastDL, FastDLError, client as fastdl, media, podcasts
from fastdl.__main__ import main
from fastdl.routing import Route, load_routes, select

ROOT = Path(__file__).resolve().parent


class FastDLTests(unittest.TestCase):
    def test_routes(self):
        with patch.dict(os.environ, FASTDL_DIRECT='wifi', FASTDL_VPN='vpn'), \
                patch('socket.if_nametoindex', return_value=2):
            for site, url in fastdl.PAGES.items():
                self.assertEqual(fastdl.service(url), site)
                direct = site in ('VK', 'VK Музыка', 'VK Видео', 'Яндекс Музыка')
                self.assertEqual(select(load_routes(), site).device, 'wifi' if direct else 'vpn')
        for url, site in [
            ('https://vk.ru/audio-1_2', 'VK Музыка'),
            ('https://music.vk.com/', 'VK Музыка'),
            ('https://vk.com/feed?z=video-1_2', 'VK Видео'),
            ('https://vk.com/clip-1_2', 'VK Видео'),
            ('https://youtu.be/DTi8wZ1a1TA', 'YouTube'),
            ('https://music.yandex.ru/album/1/track/2', 'Яндекс Музыка'),
            ('https://open.spotify.com/track/abc', 'Spotify'),
        ]:
            self.assertEqual(fastdl.service(url), site)

    def test_no_untrusted_hosts_or_credentials(self):
        for url in ('file:///tmp/x', 'https://vk.com.example.org/music', 'https://evil@vk.com/',
                    'https://vk.com@localhost/', 'https://youtube.com:8080/', 'https://fakevk.ru/'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                fastdl.service(url)

    def test_only_single_format_ids(self):
        for value in ('dash_sep-3', 'm3u8-722-1', 'hls_aac_96k', '140'):
            self.assertTrue(fastdl.valid_format_id(value))
        for value in ('all', 'mergeall', 'best', 'ba', 'bestaudio', '12+13', 'x/y'):
            self.assertFalse(fastdl.valid_format_id(value))

    def test_unavailable_vpn_stops_before_network(self):
        with patch('socket.if_nametoindex', side_effect=OSError), patch('fastdl.client.quick_info') as fetch, \
                patch.dict(os.environ, FASTDL_VPN='vpn'), patch('sys.argv', ['run', 'check', 'https://soundcloud.com/']), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(), 1)
            self.assertIn('Нет интерфейса vpn', err.getvalue())
            fetch.assert_not_called()

    def test_quick_metadata_only(self):
        url = 'https://open.spotify.com/episode/example'
        with patch('fastdl.client.requests.Session') as session:
            send = session.return_value.__enter__.return_value.get
            send.return_value.json.return_value = {'title': 'Example'}
            self.assertEqual(fastdl.quick_info('Spotify', url, Route(device='tun2')), 'Example')
            self.assertEqual(session.call_args.kwargs['interface'], 'if!tun2')
            self.assertEqual(send.call_args.args[0], 'https://open.spotify.com/oembed')
            self.assertEqual(send.call_args.kwargs['params']['url'], url)

    def test_login_is_not_a_track(self):
        r = SimpleNamespace(url='https://vk.com/', text='<title>ВКонтакте | Добро пожаловать</title>')
        self.assertEqual(fastdl.page_title(r, 'VK Музыка'), 'требуется вход')
        r = SimpleNamespace(url='https://music.vk.com/', text='<title>Подписка на VK Музыку</title>')
        self.assertEqual(fastdl.page_title(r, 'VK Музыка'), 'Подписка на VK Музыку')

    def test_native_download_routing(self):
        with media.downloader(Route(device='tun2'), 4, ROOT) as dl:
            handlers = list(dl._request_director.handlers.values())
            self.assertEqual(len(handlers), 1)
            self.assertIsInstance(handlers[0], media.BoundCurlRH)
            self.assertEqual(handlers[0].source_address, 'if!tun2')
            self.assertEqual(dl.params['concurrent_fragment_downloads'], 4)
            self.assertFalse(dl.params['skip_unavailable_fragments'])
            self.assertFalse(dl.params['overwrites'])
            with self.assertRaises(media.DownloadError):
                dl.dl('unused', {'protocol': 'm3u8', 'is_live': True})

    def test_get_once_then_reuse_only_existing_file(self):
        with TemporaryDirectory(dir=ROOT) as tmp:
            args = SimpleNamespace(command='get', output=Path(tmp), fragments=4, audio=False)
            target = args.output / 'test.mp4'
            url = 'https://youtu.be/DTi8wZ1a1TA'
            def save(*args, **kwargs):
                target.write_bytes(b'data')
                return {'title': 'test', 'filepath': str(target)}
            with patch('fastdl.media.RoutedDL.extract_info', side_effect=save) as extract, \
                    patch('yt_dlp.cache.Cache._get_root_dir', return_value=tmp):
                media.extract('Youtube', url, Route(), args)
                media.extract('Youtube', url, Route(), args)
                extract.assert_called_once_with(url, download=True)
                target.unlink()
                media.extract('Youtube', url, Route(), args)
                self.assertEqual(extract.call_count, 2)
                args.audio = True
                media.extract('Youtube', url, Route(), args)
                self.assertEqual(extract.call_count, 3)

    def test_batch_dedup_and_partial_failure(self):
        url = 'https://youtu.be/DTi8wZ1a1TA'
        with patch('sys.argv', ['run', 'info', url, url, 'https://example.org/']), \
                patch.dict(os.environ, FASTDL_YOUTUBE='system'), \
                patch('fastdl.client.quick_info', return_value='test') as info, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(), 1)
            info.assert_called_once_with('YouTube', url, Route(), check=False)


    def test_cookies_are_read_only_and_scoped(self):
        with TemporaryDirectory(dir=ROOT) as tmp:
            cookies = Path(tmp) / 'session.txt'
            data = ('# Netscape HTTP Cookie File\n'
                    '.youtube.com\tTRUE\t/\tTRUE\t0\tTEST\tvalue\n'
                    '.notyoutube.com\tTRUE\t/\tTRUE\t0\tOTHER\tsecret\n')
            cookies.write_text(data)
            with media.downloader(Route(), 4, Path(tmp)) as dl:
                media.load_session(dl, cookies, 'Youtube')
                self.assertEqual([c.name for c in dl.cookiejar], ['TEST'])
            self.assertEqual(cookies.read_text(), data)

    def test_vk_post_only_follows_one_native_video(self):
        args = SimpleNamespace(command='formats', output=ROOT, fragments=4, audio=False)
        url = 'https://vk.com/wall-123_45'
        self.assertEqual(fastdl.service(url), 'Пост VK')
        video = 'https://vk.com/video-123_7'
        response = {'entries': [{'ie_key': 'VK', 'url': video}, {'url': 'https://example.org/song.mp3'}]}
        with patch('fastdl.media.RoutedDL.extract_info', side_effect=[response, {'title': 'A', 'formats': []}]) as fetch:
            media.extract('VKWallPost', url, Route(), args)
            fetch.assert_called_with(video, download=False)
        response['entries'].append({'ie_key': 'VK', 'url': 'https://vk.com/video-123_8'})
        with patch('fastdl.media.RoutedDL.extract_info', return_value=response) as fetch, self.assertRaises(ValueError):
            media.extract('VKWallPost', url, Route(), args)
        self.assertEqual(fetch.call_count, 1)

    def test_targeted_extractors(self):
        with media.downloader(Route(), 4, ROOT, format_id='url720') as dl:
            self.assertEqual(dl.params['format'], 'url720')
            self.assertEqual(media.VKIE(dl)._extract_m3u8_formats_and_subtitles(), ([], {}))
            self.assertEqual(media.VKIE(dl)._extract_mpd_formats_and_subtitles(), ([], {}))
            self.assertEqual(media.SoundcloudIE(dl)._extract_thumbnails({}), [])
        ie = media.RutubeIE()
        with patch.object(ie, '_download_and_extract_info', return_value={'title': 'T'}) as metadata, \
                patch.object(ie, '_download_and_extract_formats_and_subtitles', return_value=([1], {})) as formats:
            data = ie._real_extract('https://rutube.ru/video/' + 'a' * 32 + '/?test=1')
        self.assertEqual(data, {'title': 'T', 'formats': [1], 'subtitles': {}})
        self.assertIsNot(metadata.call_args.args[1], formats.call_args.args[1])

    def test_soundcloud_only_resolves_selected_stream(self):
        track = {'id': 1, 'title': 'Test', 'downloadable': True, 'has_downloads_left': True,
                 'media': {'transcodings': [
                     {'url': 'https://example.org/aac', 'preset': 'aac_96k', 'format': {'protocol': 'hls'}},
                     {'url': 'https://example.org/mp3', 'preset': 'mp3_128k', 'format': {'protocol': 'hls'}},
                 ]}}
        with media.downloader(Route(), 4, ROOT, format_id='hls_aac_96k') as dl:
            ie = media.SoundcloudIE(dl)
            ie._CLIENT_ID = 'test'
            with patch.object(ie, '_download_json') as original, \
                    patch.object(ie, '_call_api', return_value={'url': 'https://example.org/a.m3u8'}) as api:
                result = ie._extract_info_dict(track)
            original.assert_not_called()
            self.assertTrue(track['downloadable'])
            self.assertEqual(api.call_count, 1)
            self.assertEqual(api.call_args.args[0], 'https://example.org/aac')
            self.assertEqual([f['format_id'] for f in result['formats']], ['hls_aac_96k'])

    def test_podcast_rejects_song_and_ambiguous_match(self):
        with self.assertRaises(ValueError):
            podcasts.episode_name('Spotify', 'https://open.spotify.com/track/' + 'a' * 22, 'Song')
        with self.assertRaises(ValueError):
            podcasts.episode_name('Яндекс Музыка', 'https://music.yandex.ru/album/1/track/2', 'Song')
        xml = b'<rss><channel><item><title>Hi</title></item><item><title>Hi</title></item></channel></rss>'
        with self.assertRaises(ValueError):
            podcasts.enclosure(xml, 'Hi')

    def test_podcast_catalog_titles_and_urls(self):
        for site, url, title in [
            ('Spotify', 'https://open.spotify.com/episode/' + 'a' * 22, 'Аполлон'),
            ('Яндекс Музыка', 'https://music.yandex.ru/album/1/track/2', 'Аполлон слушать онлайн подкаст'),
            ('VK Музыка', 'https://vk.com/podcast-1_2', 'Аполлон | ВКонтакте'),
        ]:
            self.assertEqual(fastdl.service(url), site)
            self.assertEqual(podcasts.episode_name(site, url, title), 'Аполлон')
        for url in ('http://host.example/feed', 'https://login@host.example/feed',
                    'https://127.0.0.1/feed', 'https://host.example/with spaces'):
            with self.assertRaises(ValueError):
                podcasts.public_url(url)

    def test_podcast_end_to_end_with_silent_fixture(self):
        with io.BytesIO() as buf:
            with wave.open(buf, 'wb') as wav:
                wav.setparams((1, 2, 8000, 0, 'NONE', 'uncompressed'))
                wav.writeframes(bytes(16000))
            audio = buf.getvalue()
        feed = 'https://publisher.example/feed.xml'
        recording = 'https://publisher.example/episode.wav'
        xml = (f'<rss><channel><item><title>Episode 1</title><enclosure type="audio/wav" '
               f'url="{recording}" /></item></channel></rss>').encode()
        def response(request):
            url = request if isinstance(request, str) else request.url
            data = {feed: xml, recording: audio}[url]
            return Response(fp=io.BytesIO(data), headers={'Content-Length': str(len(data))}, url=url)
        with TemporaryDirectory(dir=ROOT) as tmp, patch('fastdl.media.RoutedDL.urlopen', side_effect=response):
            args = SimpleNamespace(command='get', output=Path(tmp), fragments=4, rss=feed)
            podcasts.fetch_episode('Episode 1', args, Route())
            self.assertEqual(next(Path(tmp).glob('*.wav')).read_bytes(), audio)

    def test_comparison_alternates_and_excludes_mismatch(self):
        samples = [(1, 10, 'abc'), (2, 10, 'abc'), (3, 10, 'abc'), (4, 10, 'different')]
        with patch('compare.trial', side_effect=samples) as trial, patch('compare.select', return_value=Route()), \
                redirect_stdout(io.StringIO()) as output:
            ok = compare.compare('https://soundcloud.com/nasa/example', 'a', 2, 5, ROOT)
        self.assertFalse(ok)
        self.assertEqual([call.args[0] for call in trial.call_args_list], ['yt-dlp', 'FastDL', 'FastDL', 'yt-dlp'])
        self.assertIn('1/2', output.getvalue())
        self.assertIn('быстрее в 0/1', output.getvalue())


if __name__ == '__main__':
    unittest.main()
