import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

import panel
from resilience import supervise


class RecoveryTests(IsolatedAsyncioTestCase):
    async def test_failure_retry_and_cancel(self):
        ready = asyncio.Event()
        failures = {}

        async def job():
            if not failures:
                raise TimeoutError
            ready.set()
            await asyncio.Future()

        with self.assertLogs('verify', 'ERROR'):
            task = asyncio.create_task(supervise("test", job, failures, delay=0))
            await asyncio.wait_for(ready.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(failures, {"test": 1})

    def test_stop_signal(self):
        child = Mock()
        child.poll.return_value = None
        with patch.object(panel, 'process', child), patch.object(panel, 'reader', None):
            panel.stop()
        child.stdin.write.assert_called_once_with("stop\n")
        child.kill.assert_not_called()
