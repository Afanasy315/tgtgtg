import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from curl_cffi import CurlOpt

from fastdl import Download, FastDL, FastDLError, Format
from fastdl import example
from fastdl.__main__ import main
from fastdl.client import PAGES
from fastdl.media import RoutedDL, downloader
from fastdl.routing import Route, select

SC = 'https://soundcloud.com/nasa/apollo-11-we-have-a-lift-off'
VK = 'https://vkvideo.ru/video-1_1'
YT = 'https://youtu.be/DTi8wZ1a1TA'
PROXY = 'socks5h://alice:secret@127.0.0.1:1080'
REDACTED = 'socks5h://127.0.0.1:1080'


class LibraryTests(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith('FASTDL_')}
        self.enterContext(patch.dict(os.environ, env, clear=True))

    def test_no_network_or_interface_needed_by_default(self):
        with patch('socket.if_nametoindex') as interface, patch('fastdl.client.requests.Session') as network:
            client = FastDL()
            self.assertEqual({client.route_for(url) for url in PAGES.values()}, {'system'})
            interface.assert_not_called()
            network.assert_not_called()

    def test_example_only_downloads_when_requested(self):
        with patch('fastdl.client.requests.Session') as network, redirect_stdout(io.StringIO()) as out, \
                patch.object(FastDL, 'download', return_value=Download(Path('sample.m4a'))) as save:
            with patch('sys.argv', ['example']):
                example.main()
            self.assertIn('VK Видео → system', out.getvalue())
            self.assertIn('SoundCloud → system', out.getvalue())
            save.assert_not_called()
            with patch('sys.argv', ['example', '--download']):
                example.main()
            save.assert_called_once_with(SC)
            network.assert_not_called()

    def test_clients_are_independent_and_priority_is_explicit(self):
        options = {'default': PROXY, 'ru': 'system', 'youtube': 'system', 'vk_music': PROXY}
        one = FastDL(routes=options)
        options['ru'] = PROXY
        two = FastDL(routes={'ru': PROXY})
        self.assertEqual(one.route_for(VK), 'system')
        self.assertEqual(two.route_for(VK), REDACTED)
        self.assertEqual(one.route_for(YT), 'system')
        self.assertEqual(one.route_for(PAGES['VK Музыка']), REDACTED)
        self.assertEqual(one.route_for(SC), REDACTED)
        self.assertEqual(two.route_for(SC), 'system')
        self.assertNotIn('secret', repr(one._routes))

    def test_cli_url_is_equivalent_to_get(self):
        with patch('fastdl.__main__.project_config', return_value=None), \
                patch.object(FastDL, 'download', return_value=Download(Path('sample.m4a'))) as save, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for args in (['get', SC], [SC]):
                with patch('sys.argv', ['fastdl', *args]):
                    self.assertEqual(main(), 0)
            self.assertEqual(save.call_count, 2)
            self.assertEqual(save.call_args.args, (SC,))
            self.assertEqual(save.call_args_list[0], save.call_args_list[1])

    def test_cli_short_form_accepts_options_before_and_after_url(self):
        with patch('fastdl.__main__.project_config', return_value=None), \
                patch.object(FastDL, 'download', autospec=True, return_value=Download(Path('sample.m4a'))) as save, \
                patch('sys.argv', ['fastdl', '-o', 'recordings', SC, '-N', '3', '-a']), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(), 0)
        save.assert_called_once()
        client, url = save.call_args.args
        self.assertEqual((client.output, client.fragments, url), (Path('recordings').absolute(), 3, SC))
        self.assertTrue(save.call_args.kwargs['audio'])

    def test_cli_info_and_misspelled_command_never_download(self):
        with patch('fastdl.__main__.project_config', return_value=None), patch.object(FastDL, 'download') as save, \
                patch.object(FastDL, 'info', return_value='NASA') as info, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with patch('sys.argv', ['fastdl', 'info', SC]):
                self.assertEqual(main(), 0)
            info.assert_called_once_with(SC)
            with patch('sys.argv', ['fastdl', 'egt', SC]), self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 2)
            save.assert_not_called()

    def test_cli_uses_its_project_profile_and_respects_overrides(self):
        with TemporaryDirectory() as tmp, patch('socket.if_nametoindex', return_value=2):
            root = Path(tmp)
            (root / 'fastdl').mkdir()
            (root / 'fastdl' / '__main__.py').touch()
            (root / 'routes.local.toml').write_text(
                '[routes]\nother = "interface:vpn"\nrutube = "interface:wifi"\n')
            custom = root / 'custom.toml'
            custom.write_text('[routes]\nrutube = "system"\n')

            def routes(*args):
                with patch('sys.argv', ['fastdl', 'routes', PAGES['RuTube'], YT, *args]), \
                        redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(), 0)
                    return output.getvalue().splitlines()

            with patch('sys.prefix', str(root / '.venv')):
                self.assertEqual(routes(), ['RuTube [interface:wifi]', 'YouTube [interface:vpn]'])
                self.assertEqual(FastDL().route_for(PAGES['RuTube']), 'system')
                with patch.dict(os.environ, FASTDL_CONFIG=str(custom)):
                    self.assertEqual(routes()[0], 'RuTube [system]')
                    self.assertEqual(routes('--config', str(root / 'routes.local.toml'))[0],
                                     'RuTube [interface:wifi]')
                with patch.dict(os.environ, FASTDL_RUTUBE='system'):
                    self.assertEqual(routes()[0], 'RuTube [system]')
            with patch('sys.prefix', str(root / 'another-environment')):
                self.assertEqual(routes(), ['RuTube [system]', 'YouTube [system]'])

    def test_rutube_error_does_not_assume_vpn_is_the_cause(self):
        error = 'ERROR: [rutube] 123: Видео недоступно по решению правообладателя или у вас включён VPN'
        with patch('fastdl.media.extract', side_effect=ValueError(error)), self.assertRaises(FastDLError) as exc:
            FastDL(routes={}).formats(PAGES['RuTube'])
        self.assertIn('две возможные причины', str(exc.exception))

    def test_config_and_environment(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.toml'
            path.write_text('[routes]\nru = "system"\nother = "http://localhost:3128"\n')
            with patch.dict(os.environ, FASTDL_CONFIG=str(path), FASTDL_RU=PROXY, FASTDL_YOUTUBE='system'):
                client = FastDL()
                self.assertEqual(client.route_for(VK), REDACTED)
                self.assertEqual(client.route_for(SC), 'http://localhost:3128')
                self.assertEqual(client.route_for(YT), 'system')
                self.assertEqual(FastDL(routes={}).route_for(VK), 'system')
            path.write_text('[invalid]\nkey = "password"')
            with self.assertRaises(FastDLError):
                FastDL(config=path)
            with self.assertRaises(FastDLError):
                FastDL(config=path, routes={})
            with self.assertRaises(FastDLError):
                FastDL(config=Path(tmp) / 'absent.toml')

    def test_invalid_settings_fail_closed(self):
        for routes in [{'other': 'not-a-vpn'}, {'other': ''}, {'youtub': 'system'},
                       {'default': 'http://alice:secret@localhost:99999'}, {'ru': True},
                       {'default': 'file:///tmp/x'}, {'other': 'https://example.org:443/path'}]:
            with self.subTest(routes=list(routes)), self.assertRaises(FastDLError) as error:
                FastDL(routes=routes)
            self.assertNotIn('secret', str(error.exception))
        with self.assertRaises(FastDLError):
            FastDL(fragments=0)
        with self.assertRaises(FastDLError):
            FastDL().download(SC, audio=True, format_id='all')
        with self.assertRaises(FastDLError):
            FastDL().formats(SC, rss='https://example.org/', cookies='a.txt')

    def test_same_route_for_metadata_and_native_transport(self):
        client = FastDL(routes={'other': PROXY, 'rss': 'system'})
        with patch('fastdl.client.requests.Session') as session:
            send = session.return_value.__enter__.return_value.get
            send.return_value.json.return_value = {'title': 'Example'}
            self.assertEqual(client.info(SC), 'Example')
            options = session.call_args.kwargs['curl_options']
        self.assertEqual(options[CurlOpt.PROXY], PROXY.encode())
        self.assertEqual(options[CurlOpt.NOPROXY], b'')
        self.assertEqual(select(client._routes, 'RSS'), Route())
        with downloader(select(client._routes, 'SoundCloud'), 4, 'downloads') as dl:
            handler = next(iter(dl._request_director.handlers.values()))
            with patch('fastdl.media.requests.Session') as session:
                handler._create_instance()
                self.assertEqual(session.call_args.kwargs['curl_options'], options)

    def test_route_cli_and_network_errors_keep_credentials_out_of_output(self):
        with patch.dict(os.environ, FASTDL_OTHER=PROXY), patch('sys.argv', ['fastdl', 'routes', SC]), \
                redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(main(), 0)
        self.assertIn(REDACTED, printed.getvalue())
        self.assertNotIn('secret', printed.getvalue())
        with patch('fastdl.client.quick_info', side_effect=OSError('failed ' + PROXY)), \
                self.assertRaises(FastDLError) as error:
            FastDL(routes={'other': PROXY}).info(SC)
        self.assertNotIn('secret', str(error.exception))

    def test_library_returns_data_without_printing(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, FASTDL_CACHE=tmp), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            path = Path(tmp) / 'file.m4a'
            client = FastDL(output=tmp)
            with patch.object(RoutedDL, 'extract_info', return_value={'title': 'Test', 'formats': [
                    {'format_id': 'a', 'vcodec': 'none'}]}):
                result = client.formats(SC)
                self.assertEqual(result.title, 'Test')
                self.assertEqual(result.formats, (Format('a', 'аудио'),))
            def save(dl, *args, **kwargs):
                path.write_bytes(b'Sample')
                dl.first_download = perf_counter()
                return {'title': 'Test', 'filepath': str(path)}
            with patch.object(RoutedDL, 'extract_info', autospec=True, side_effect=save) as extract:
                result = client.download(SC)
                self.assertIsInstance(result, Download)
                self.assertEqual(result.path, path)
                self.assertFalse(result.cached)
                self.assertTrue(client.download(SC).cached)
                self.assertEqual(extract.call_count, 1)
            self.assertEqual(out.getvalue() + err.getvalue(), '')
