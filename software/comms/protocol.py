"""KIT2026 wire protocol between the Raspberry Pi (platform) and the Jetson (base).

One TCP connection, opened by the Pi to the Jetson (10.42.0.1:5600 on the Jetson's hotspot).
Every message is a fixed 24-byte header followed by a payload:

    offset size  field
    0      2     magic      b"K6"
    2      1     version    1
    3      1     type       MsgType
    4      1     flags      FLAG_* bits
    5      3     (padding, zero)
    8      4     seq        per-type sequence number of the sender (gaps = lost/dropped)
    12     8     timestamp  sender's CLOCK_MONOTONIC in ns (time.monotonic_ns())
    20     4     length     payload length in bytes
    (all big-endian)

Timestamps are always on the *sender's* monotonic clock. The Jetson pings the Pi every second;
ClockSync turns the PING/PONG pairs into an offset so Pi timestamps can be mapped onto the
Jetson's clock without chrony.

Standard library only; runs on Python 3.10 (Jetson) and 3.13 (Pi).
"""

import enum
import json
import socket
import struct
import threading
import time
from typing import NamedTuple, Optional

MAGIC = b"K6"
VERSION = 1
HEADER = struct.Struct("!2sBBB3xIQI")
assert HEADER.size == 24

MAX_PAYLOAD = 16 * 1024 * 1024
DEFAULT_PORT = 5600


class MsgType(enum.IntEnum):
    HELLO = 1       # JSON, first message from each side: role, stream parameters
    PING = 2        # Jetson -> Pi, empty; timestamp = Jetson send time
    PONG = 3        # Pi -> Jetson, JSON {"t1": <PING timestamp>}; timestamp = Pi reply time
    VIDEO_H264 = 4  # Pi -> Jetson, one H.264 access unit (Annex-B); timestamp = Pi capture time
    AUDIO = 5       # reserved: Feather mic blocks, Pi-stamped
    CONTROL = 6     # Jetson -> Pi, JSON command, e.g. {"cmd": "set", "bitrate": 4000000}
    STATUS = 7      # Pi -> Jetson, JSON stats


FLAG_KEYFRAME = 0x01


class ProtocolError(Exception):
    pass


class Message(NamedTuple):
    type: int
    flags: int
    seq: int
    timestamp_ns: int
    payload: bytes

    def json(self):
        return json.loads(self.payload.decode("utf-8")) if self.payload else {}

    @property
    def keyframe(self) -> bool:
        return bool(self.flags & FLAG_KEYFRAME)


def now_ns() -> int:
    return time.monotonic_ns()


def configure_socket(sock: socket.socket) -> None:
    """Low latency + dead-peer detection (keepalive after 3 s idle, 3 probes 1 s apart)."""
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for name, value in (("TCP_KEEPIDLE", 3), ("TCP_KEEPINTVL", 1), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, name):
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        r = sock.recv_into(view[got:], n - got)
        if r == 0:
            raise ConnectionError("peer closed the connection")
        got += r
    return bytes(buf)


class Connection:
    """A framed message connection. send() is thread-safe; call recv() from one thread only."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self._send_lock = threading.Lock()
        self._seq = {}
        self.bytes_sent = 0
        self.bytes_received = 0

    def send(self, msg_type: int, payload: bytes = b"", flags: int = 0,
             timestamp_ns: Optional[int] = None) -> int:
        if len(payload) > MAX_PAYLOAD:
            raise ValueError("payload too large: %d bytes" % len(payload))
        with self._send_lock:
            seq = self._seq.get(msg_type, 0)
            self._seq[msg_type] = (seq + 1) & 0xFFFFFFFF
            ts = now_ns() if timestamp_ns is None else timestamp_ns
            header = HEADER.pack(MAGIC, VERSION, int(msg_type), flags, seq, ts, len(payload))
            self.sock.sendall(header + payload if len(payload) < 65536 else header)
            if len(payload) >= 65536:
                self.sock.sendall(payload)
            self.bytes_sent += HEADER.size + len(payload)
        return seq

    def send_json(self, msg_type: int, obj, timestamp_ns: Optional[int] = None) -> int:
        return self.send(msg_type, json.dumps(obj, separators=(",", ":")).encode("utf-8"),
                         timestamp_ns=timestamp_ns)

    def recv(self) -> Message:
        magic, version, msg_type, flags, seq, ts, length = HEADER.unpack(
            _recv_exact(self.sock, HEADER.size))
        if magic != MAGIC:
            raise ProtocolError("bad magic %r" % magic)
        if version != VERSION:
            raise ProtocolError("unsupported protocol version %d" % version)
        if length > MAX_PAYLOAD:
            raise ProtocolError("payload too large: %d bytes" % length)
        payload = _recv_exact(self.sock, length) if length else b""
        self.bytes_received += HEADER.size + length
        return Message(msg_type, flags, seq, ts, payload)

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class ClockSync:
    """Offset between the peer's monotonic clock and ours, from ping round trips (NTP-style).

    t1 = our send time, t2 = peer's reply time, t3 = our receive time.
    offset = local - peer = (t1 + t3) / 2 - t2, taken from the lowest-RTT sample of the
    recent window (the least queueing, so the most symmetric path).
    """

    def __init__(self, window: int = 30):
        self._samples = []
        self._window = window
        self._lock = threading.Lock()

    def add(self, t1: int, t2: int, t3: int) -> None:
        rtt = t3 - t1
        if rtt < 0:
            return
        with self._lock:
            self._samples.append((rtt, (t1 + t3) // 2 - t2))
            del self._samples[:-self._window]

    @property
    def ready(self) -> bool:
        return bool(self._samples)

    def best(self):
        """(rtt_ns, offset_ns) of the best recent sample, or None."""
        with self._lock:
            return min(self._samples) if self._samples else None

    def last_rtt_ns(self) -> Optional[int]:
        with self._lock:
            return self._samples[-1][0] if self._samples else None

    def to_local(self, peer_ns: int) -> Optional[int]:
        b = self.best()
        return None if b is None else peer_ns + b[1]


class RateMeter:
    """Counts events and bytes over a sliding window; .fps / .mbps for display."""

    def __init__(self, window_s: float = 2.0):
        self._window = window_s
        self._events = []  # (t, nbytes)
        self._lock = threading.Lock()

    def add(self, nbytes: int = 0) -> None:
        t = time.monotonic()
        with self._lock:
            self._events.append((t, nbytes))
            self._trim(t)

    def _trim(self, t: float) -> None:
        cut = t - self._window
        i = 0
        while i < len(self._events) and self._events[i][0] < cut:
            i += 1
        if i:
            del self._events[:i]

    def rates(self):
        t = time.monotonic()
        with self._lock:
            self._trim(t)
            n = len(self._events)
            total = sum(b for _, b in self._events)
        return n / self._window, total * 8 / self._window / 1e6

    @property
    def fps(self) -> float:
        return self.rates()[0]

    @property
    def mbps(self) -> float:
        return self.rates()[1]
