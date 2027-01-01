import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from fastdl.progress import TerminalProgress, _line


class TTY(io.StringIO):
    def isatty(self):
        return True


class ProgressTests(unittest.TestCase):
    def test_hls_uses_completed_fragments_not_unstable_size_estimate(self):
        state = dict(status='downloading', downloaded_bytes=983448680, total_bytes_estimate=1100000000,
                     fragment_index=596, fragment_count=640, speed=8400000, eta=8.75)
        text = _line(state, 79)
        for detail in ('93%', '983 МБ / ~1,1 ГБ', '8,4 МБ/с', 'осталось 00:08', '596/640'):
            self.assertIn(detail, text)
        for width in range(20, 120):
            text = _line(state, width)
            self.assertLessEqual(len(text), width)
            if 'фр.' in text:
                self.assertTrue(text.endswith('596/640'))

    def test_http_exact_total_and_unknown_size(self):
        state = dict(status='downloading', downloaded_bytes=123000, total_bytes=None, speed=None, eta=None)
        self.assertIn('123 КБ', _line(state, 79))
        self.assertNotIn('%', _line(state, 79))
        state.update(total_bytes=246000, eta=3723)
        self.assertIn('50%', _line(state, 79))
        self.assertIn('осталось 1:02:03', _line(state, 79))
        state.update(downloaded_bytes=246000)
        self.assertNotIn('100%', _line(state, 79))

    def test_non_tty_and_explicit_disable_do_not_register_a_hook(self):
        for stream, enabled in [(io.StringIO(), True), (TTY(), False)]:
            with redirect_stderr(stream), TerminalProgress(enabled=enabled) as hook:
                self.assertIsNone(hook)
            self.assertEqual(stream.getvalue(), '')

    def test_throttle_and_finish_clear_one_line(self):
        stream = TTY()
        state = dict(status='downloading', downloaded_bytes=2048, total_bytes=4096, filename='private')
        with patch('fastdl.progress.monotonic', return_value=10), redirect_stderr(stream), TerminalProgress() as hook:
            hook(state)
            first = stream.getvalue()
            self.assertIn('50%', first)
            hook(state)
            self.assertEqual(stream.getvalue(), first)
            hook(dict(status='finished', total_bytes=4096))
            self.assertIn('100%', stream.getvalue())
            self.assertIn('Обработка', stream.getvalue())
        self.assertNotIn('private', stream.getvalue())
        self.assertNotIn('\n', stream.getvalue())
        self.assertTrue(stream.getvalue().endswith(' \r'))

    def test_interruption_removes_partial_line_and_propagates_exception(self):
        stream = TTY()
        with self.assertRaises(KeyboardInterrupt), redirect_stderr(stream), TerminalProgress() as hook:
            hook(dict(status='downloading', downloaded_bytes=1))
            raise KeyboardInterrupt
        self.assertTrue(stream.getvalue().endswith(' \r'))
        self.assertNotIn('100%', stream.getvalue())
