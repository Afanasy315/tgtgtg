import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from moviebot.media import MovieError, join_parts


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "video"

    async def test_slow_first_segment_keeps_workers_busy_and_order_intact(self):
        release = asyncio.Event()
        started = []
        progress = AsyncMock()
        active = 0

        async def fetch(http, index):
            nonlocal active
            active += 1
            self.assertLessEqual(active, 3)
            started.append(index)
            if index == 0:
                await release.wait()
            elif index == 5:
                release.set()
            await asyncio.sleep(0)
            active -= 1
            return bytes([index])

        with patch("moviebot.media.segment", fetch):
            size = await asyncio.wait_for(join_parts(None, range(17), self.path, 17, 3, progress), 2)
        self.assertEqual(size, 17)
        self.assertEqual(sorted(started), list(range(17)))
        self.assertEqual(self.path.read_bytes(), bytes(range(17)))
        self.assertEqual([c.args for c in progress.await_args_list],
                         [(n, 17) for n in (3, 6, 9, 12, 15, 17)])

    async def test_stalled_head_bounds_prefetch_and_cancel_stops_requests(self):
        window_full = asyncio.Event()
        started, active = [], set()

        async def fetch(http, index):
            started.append(index)
            active.add(index)
            try:
                if index == 0:
                    await asyncio.Event().wait()
                if index == 7:
                    window_full.set()
                return b"x"
            finally:
                active.remove(index)

        with patch("moviebot.media.segment", fetch):
            task = asyncio.create_task(join_parts(None, range(1000), self.path, 1000, 2, None))
            try:
                await asyncio.wait_for(window_full.wait(), 2)
                for _ in range(10):
                    await asyncio.sleep(0)
                self.assertEqual(started, list(range(8)))
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertFalse(active)
        self.assertEqual(self.path.read_bytes(), b"")

    async def test_large_segments_pause_prefetch_and_resume_after_write(self):
        second = asyncio.Event()
        started = []

        async def fetch(http, index):
            started.append(index)
            if index == 0:
                await second.wait()
                for _ in range(10):
                    await asyncio.sleep(0)
                self.assertEqual(started, [0, 1])
            elif index == 1:
                second.set()
            return bytes([index])*32

        with patch("moviebot.media.MIB", 1), patch("moviebot.media.segment", fetch):
            size = await asyncio.wait_for(join_parts(None, range(9), self.path, 288, 2, None), 2)
        self.assertEqual(size, 288)
        self.assertEqual(self.path.read_bytes(), b"".join(bytes([i])*32 for i in range(9)))

    async def test_failure_or_size_limit_cancels_slow_sibling(self):
        for error in (asyncio.TimeoutError, MovieError):
            cancelled = asyncio.Event()

            async def fetch(http, index):
                if index == 0:
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()
                if error == asyncio.TimeoutError:
                    raise error
                return b"oversize"

            dest = self.path.with_suffix("." + error.__name__)
            with self.subTest(error=error), patch("moviebot.media.segment", fetch):
                task = asyncio.create_task(join_parts(None, range(3), dest, 4, 2, None))
                with self.assertRaises(error):
                    await asyncio.wait_for(task, 2)
                self.assertFalse(task.cancelled())
                self.assertTrue(cancelled.is_set())
                self.assertEqual(dest.read_bytes(), b"")
