"""Send ORU^R01 messages to the interface engine over MLLP and wait for each ACK.

This is how a real lab system feeds a hospital: one TCP connection, one message at a
time, and the next message only after the engine has acknowledged the last one. That
keeps messages in order and means nothing is lost silently, because a message only
counts as delivered when an AA comes back naming its MSH-10.

If no ACK arrives in time, the sender cannot know whether the engine got the message
and failed to answer, or never got it. So it reconnects and sends the same message
again. That is safe because the engine stages by MSH-10 with ON CONFLICT DO NOTHING:
a message that arrives twice is staged once.
"""

import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from labpipe.common.mllp import Ack, MLLPError, frame, parse_ack, read_frame


@dataclass
class SendCounts:
    """What happened to a batch: accepted, rejected (AE or AR), and resends after timeouts."""

    accepted: int = 0
    rejected: int = 0
    resent: int = 0


class DeliveryError(Exception):
    """A message got no usable ACK after every retry."""


def parse_address(address: str) -> tuple[str, int]:
    """Split "host:port" into its parts. The port is required."""
    host, sep, port = address.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise ValueError(f"expected host:port, got {address!r}")
    return host, int(port)


class MLLPSender:
    """One connection to the engine, reopened after a timeout or a dropped connection."""

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 10.0,
        retries: int = 3,
        connect: Callable[..., socket.socket] = socket.create_connection,
    ):
        self.host, self.port = host, port
        self.timeout, self.retries = timeout, retries
        self._connect = connect
        self._sock: socket.socket | None = None
        self._buffer = bytearray()

    def __enter__(self) -> "MLLPSender":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        self._buffer.clear()

    def _socket(self) -> socket.socket:
        if self._sock is None:
            self._sock = self._connect((self.host, self.port), timeout=self.timeout)
            self._sock.settimeout(self.timeout)
        return self._sock

    def send(self, message: str, control_id: str) -> tuple[Ack, int]:
        """Send one message until an ACK for it comes back. Return the ACK and the resends."""
        attempts = self.retries + 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                sock = self._socket()
                sock.sendall(frame(message))
                ack = parse_ack(read_frame(sock, self._buffer))
            except (TimeoutError, OSError, MLLPError) as err:
                # No answer, a dropped connection, or garbage: start over on a new connection
                # so a late ACK for this attempt can never be read as the answer to the next.
                last_error = err
                self.close()
                continue
            if ack.control_id != control_id:
                last_error = MLLPError(f"ACK names {ack.control_id!r}, expected {control_id!r}")
                self.close()
                continue
            return ack, attempt
        raise DeliveryError(f"{control_id}: no ACK after {attempts} attempts ({last_error})")


def send_messages(sender: MLLPSender, messages: Iterable[tuple[str, str]]) -> SendCounts:
    """Send (control_id, message) pairs in order, counting what the engine answered."""
    counts = SendCounts()
    for control_id, message in messages:
        ack, resends = sender.send(message, control_id)
        counts.resent += resends
        if ack.accepted:
            counts.accepted += 1
        else:
            counts.rejected += 1
            print(f"  {control_id}: {ack.code} {ack.text}")
    return counts
