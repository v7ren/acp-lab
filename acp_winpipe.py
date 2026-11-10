"""acp_winpipe.py: start any Python ACP agent on Windows when stdio is an ordinary pipe.

An asyncio-based ACP agent calls loop.connect_write_pipe on its stdout. On Windows that fails with WinError 87 when the
pipe is not overlapped (what subprocess.PIPE makes). This launcher replaces only that call with a
transport that writes from a thread, then runs the agent's unchanged entry function. Lab only.
Usage: <the agent's own python> acp_winpipe.py <module> <function>   e.g.  gptme.acp.__main__ main
"""
import asyncio
import queue
import sys
import threading


class ThreadWriteTransport(asyncio.WriteTransport):
    def __init__(self, loop, f, protocol):
        super().__init__()
        self._loop, self._f, self._protocol = loop, f, protocol
        self._q = queue.Queue()
        self._closing = False
        threading.Thread(target=self._run, daemon=True).start()
        loop.call_soon(protocol.connection_made, self)

    def _run(self):
        while True:
            data = self._q.get()
            if data is None:
                return
            try:
                self._f.write(data)
                self._f.flush()
            except (OSError, ValueError):
                return

    def write(self, data):
        if not self._closing:
            self._q.put(bytes(data))

    def close(self):
        if not self._closing:
            self._closing = True
            self._q.put(None)
            self._loop.call_soon(self._protocol.connection_lost, None)

    abort = close

    def is_closing(self):
        return self._closing

    def get_write_buffer_size(self):
        return self._q.qsize()

    def can_write_eof(self):
        return False

    def set_write_buffer_limits(self, high=None, low=None):
        pass

    def get_write_buffer_limits(self):
        return (0, 0)


class ThreadReadTransport(asyncio.ReadTransport):
    def __init__(self, loop, f, protocol):
        super().__init__()
        self._loop, self._f, self._protocol = loop, f, protocol
        self._closing = False
        loop.call_soon(protocol.connection_made, self)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        import os
        fd = self._f.fileno()
        while not self._closing:
            try:
                data = os.read(fd, 65536)
            except OSError:
                data = b""
            if not data:
                self._loop.call_soon_threadsafe(self._eof)
                return
            self._loop.call_soon_threadsafe(self._protocol.data_received, data)

    def _eof(self):
        self._protocol.eof_received()
        self.close()

    def close(self):
        if not self._closing:
            self._closing = True
            self._loop.call_soon(self._protocol.connection_lost, None)

    def is_closing(self):
        return self._closing

    def pause_reading(self):
        pass

    def resume_reading(self):
        pass

    def is_reading(self):
        return not self._closing


async def _connect_read_pipe(self, protocol_factory, pipe):
    protocol = protocol_factory()
    return ThreadReadTransport(self, pipe, protocol), protocol


async def _connect_write_pipe(self, protocol_factory, pipe):
    protocol = protocol_factory()
    return ThreadWriteTransport(self, pipe, protocol), protocol


if sys.platform == "win32":
    asyncio.ProactorEventLoop.connect_write_pipe = _connect_write_pipe
    asyncio.ProactorEventLoop.connect_read_pipe = _connect_read_pipe

import importlib  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: acp_winpipe.py <module> <function>")
    entry = getattr(importlib.import_module(sys.argv[1]), sys.argv[2])
    sys.argv = [sys.argv[2]]
    sys.exit(entry())
