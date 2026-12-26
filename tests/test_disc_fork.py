"""Disc handles and locks inherited by a worker. No ISO needed."""
import os
import threading
import unittest

from ntg1.core import Disc
from ntg1.xac_relayout import overlay


class DiscForkTests(unittest.TestCase):
    def bare(self, cls=Disc):
        disc = Disc.__new__(cls)
        disc.path, disc.size, disc.members = __file__, os.path.getsize(__file__), []
        self.addCleanup(disc.close)
        return disc

    def test_lazy_handle_and_failed_reopen(self):
        disc = self.bare()
        self.assertEqual(disc.read(0, 3), b'"""')
        old, lock = disc.file, disc.lock
        disc.pid = -1
        disc.path = __file__ + ".absent"
        with self.assertRaises(FileNotFoundError):
            disc.read(0, 3)
        self.assertIs(disc.file, old)
        self.assertIs(disc.lock, lock)
        self.assertEqual(disc.pid, -1)
        self.assertFalse(old.closed)
        disc.path = __file__
        self.assertEqual(disc.read(0, 3), b'"""')
        self.assertTrue(old.closed)
        self.assertIsNot(disc.lock, lock)
        self.assertEqual(disc.pid, os.getpid())

    def test_inherited_view_avoids_buffer_lock_even_on_close(self):
        from unittest.mock import Mock
        disc = self.bare()
        disc.file, disc.pid = Mock(), -1
        old = disc.file
        old.close.side_effect = AssertionError("inherited buffered lock")
        view = overlay(disc, {})
        self.assertEqual(view.read(0, 3), b'"""')
        old.raw.close.assert_called_once_with()
        view.close()
        self.assertEqual(old.raw.close.call_count, 2)
        self.assertFalse(disc.file.closed)

    def test_two_threads_first_read_reopens_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        first = threading.local()
        ready = threading.Barrier(2)

        class Concurrent(Disc):
            def __getattribute__(self, name):
                value = super().__getattribute__(name)
                if name == "pid" and getattr(first, "reading", False):
                    # Let both readers see the old PID, not necessarily both open.
                    first.reading = False
                    ready.wait(timeout=5)
                return value

        disc = self.bare(Concurrent)
        disc.read(0, 3)
        old, disc.pid = disc.file, -1

        def read(offset):
            first.reading = True
            return disc.read(offset, 3)

        with patch("ntg1.core.open", wraps=open, create=True) as opened:
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(read, (0, 3))), [b'"""', b'Dis'])
        self.assertEqual(opened.call_count, 1)
        self.assertTrue(old.closed)

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_child_reopens_without_moving_parent_or_taking_old_lock(self):
        import signal
        from ntg1 import core
        disc = self.bare()
        disc.read(0, 5)
        view = overlay(disc, {})
        old = disc.file
        with disc.lock, getattr(core, "_disc_reopen_lock", threading.Lock()):
            pid = os.fork()
            if pid == 0:
                signal.alarm(5)
                try:
                    valid = view.read(0, 3) == b'"""' and old.closed and disc.pid == os.getpid()
                    view.close()
                    disc.close()
                except BaseException:
                    os._exit(2)
                os._exit(0 if valid else 1)
            _, status = os.waitpid(pid, 0)
        self.assertEqual(status, 0)
        self.assertFalse(old.closed)
        self.assertEqual(old.tell(), 5)
        self.assertEqual(view.read(0, 3), b'"""')

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_child_closes_view_while_parent_is_inside_buffered_read(self):
        import io
        import signal
        import warnings
        from concurrent.futures import ThreadPoolExecutor

        entered, resume = threading.Event(), threading.Event()

        class PausedFile(io.FileIO):
            def readinto(self, data):
                entered.set()  # BufferedReader holds its internal lock here.
                if not resume.wait(15):
                    raise TimeoutError("parent reader was not released")
                return super().readinto(data)

        disc = self.bare()
        disc.file = io.BufferedReader(PausedFile(disc.path, "rb"))
        disc.lock, disc.pid = threading.Lock(), os.getpid()
        view = overlay(disc, {})
        with ThreadPoolExecutor(max_workers=1) as pool:
            reading = pool.submit(disc.file.read, 3)  # Leave Disc.lock free.
            try:
                self.assertTrue(entered.wait(5))
                with warnings.catch_warnings():
                    # The multithreaded fork is precisely the case under test.
                    warnings.filterwarnings("ignore", ".*multi-threaded.*fork", DeprecationWarning)
                    pid = os.fork()
                if pid == 0:
                    signal.signal(signal.SIGALRM, signal.SIG_DFL)
                    signal.alarm(5)
                    try:
                        data = view.read(3, 3)
                        view.close()  # Still references the inherited buffer.
                        disc.close()
                    except BaseException:
                        os._exit(2)
                    os._exit(0 if data == b'Dis' else 1)
            finally:
                resume.set()
            self.assertEqual(os.waitpid(pid, 0)[1], 0)
            self.assertEqual(reading.result(timeout=5), b'"""')
        self.assertEqual(disc.file.tell(), 3)
