import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from curl_cffi.requests import Response

from fastdl import FastDL, FastDLError
from fastdl.__main__ import main

TRACK = '0123456789AbCdEfGhIjKl'
SPOTIFY = f'https://open.spotify.com/track/{TRACK}'
SONG = f'https://song.link/s/{TRACK}'
ARTIST = f'https://www.artist.tools/listen/{TRACK}'
AMAZON = 'https://music.amazon.com/albums/B0TEST?trackAsin=B0TRACK'
APPLE = 'https://music.apple.com/us/album/test/123?i=999'
YANDEX = 'https://music.yandex.ru/track/12345'


def page(*links, status=200):
    response = Response()
    response.status_code = status
    response.ok = status == 200
    response.content = ''.join(f'<a href="{url}">Listen</a>' for url in links).encode()
    return response


class ReleaseLinksTests(unittest.TestCase):
    def setUp(self):
        self.pages = {SONG: page(SPOTIFY, AMAZON), ARTIST: page(SPOTIFY, APPLE, YANDEX)}
        session = self.enterContext(patch('curl_cffi.requests.Session'))
        self.get = session.return_value.__enter__.return_value.get
        self.get.side_effect = lambda url, **kwargs: self.pages[url]
        self.client = FastDL(routes={})

    def test_localized_share_link_requests_only_the_two_catalog_pages(self):
        links = self.client.links(f'https://open.spotify.com/intl-ru/track/{TRACK}?si=private')
        self.assertCountEqual([call.args[0] for call in self.get.call_args_list], [SONG, ARTIST])
        self.assertEqual(links['Amazon Music'], AMAZON)
        self.assertEqual(links['Apple Music'], APPLE)
        self.assertEqual(links['Яндекс Музыка'], YANDEX)

    def test_uri_and_unavailable_catalog(self):
        self.pages[ARTIST] = page(SPOTIFY, APPLE, status=503)
        links = self.client.links(f'spotify:track:{TRACK}')
        self.assertEqual(links['Amazon Music'], AMAZON)
        self.assertNotIn(APPLE, links.values())

    def test_each_page_must_reference_the_same_spotify_track(self):
        self.pages[ARTIST] = page(SPOTIFY[:-1] + 'X', APPLE)
        links = self.client.links(SPOTIFY)
        self.assertEqual(links['Amazon Music'], AMAZON)
        self.assertNotIn(APPLE, links.values())
        self.pages[SONG] = page(AMAZON)
        with self.assertRaises(FastDLError):
            self.client.links(SPOTIFY)

    def test_fake_links_do_not_count_as_other_platforms(self):
        self.pages[SONG] = page(SPOTIFY, 'https://music.apple.com.example.org/us/album/test/123?i=999',
                                'https://music.apple.com/redirect?url=example.org',
                                'https://music.amazon.com@evil.example/albums/B0TEST?trackAsin=B0TRACK')
        self.pages[ARTIST] = page(SPOTIFY, 'https://example.org/?next=' + YANDEX)
        with self.assertRaises(FastDLError):
            self.client.links(SPOTIFY)

    def test_conflicting_results_keep_songlink_and_do_not_follow_links(self):
        self.pages[ARTIST] = page(SPOTIFY, AMAZON + '2', APPLE)
        links = self.client.links(SPOTIFY)
        self.assertEqual(links, {'Amazon Music': AMAZON, 'Apple Music': APPLE})
        self.assertTrue(all(not call.kwargs['allow_redirects'] for call in self.get.call_args_list))

    def test_invalid_links_fail_before_network(self):
        for url in ('https://open.spotify.com/track/short', f'spotify:album:{TRACK}',
                    f'https://open.spotify.com.example.org/track/{TRACK}', f'https://open.spotify.com/playlist/{TRACK}'):
            with self.subTest(url=url), self.assertRaises(FastDLError):
                self.client.links(url)
        self.get.assert_not_called()

    def test_cli_prints_platforms_and_urls(self):
        with patch.dict(os.environ, {}, clear=True), patch('fastdl.__main__.project_config', return_value=None), \
                patch('sys.argv', ['fastdl', 'links', SPOTIFY]), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(), 0)
        for value in ('Amazon Music', AMAZON, 'Apple Music', APPLE, 'Яндекс Музыка', YANDEX):
            self.assertIn(value, out.getvalue())

    def test_bare_spotify_link_finds_release_without_claiming_a_download(self):
        with patch.dict(os.environ, {}, clear=True), patch('fastdl.__main__.project_config', return_value=None), \
                patch('sys.argv', ['fastdl', SPOTIFY]), patch.object(FastDL, 'download') as save, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(), 0)
        self.assertIn(AMAZON, out.getvalue())
        self.assertIn('не выдаёт аудиофайл', err.getvalue())
        save.assert_not_called()
