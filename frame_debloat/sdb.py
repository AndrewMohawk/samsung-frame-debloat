"""Bounded Samsung Debug Bridge transport with endpoint identity binding."""

from __future__ import annotations

import base64
import re
import socket
import struct
import time


STAGING_PREFIX = "/home/owner/share/tmp/sdk_tools/"
MAX_PACKET = 4096
MAX_OUTPUT = 1024 * 1024


class SdbError(RuntimeError):
    pass


def banner_model(banner: bytes, expected_model: str) -> str:
    raw = banner.rstrip(b"\0")
    match = re.fullmatch(rb"device::([A-Za-z0-9._-]{1,64})::0", raw)
    if match is None:
        raise SdbError("unexpected SDB identity format")
    model = match.group(1).decode("ascii")
    if model != expected_model:
        raise SdbError(
            f"SDB model does not match the public TV identity: {model!r} != {expected_model!r}"
        )
    return model


def _packet(command: str, arg0: int = 0, arg1: int = 0, payload: bytes = b"") -> bytes:
    if len(command) != 4 or len(payload) > MAX_PACKET:
        raise ValueError("invalid SDB packet")
    number = int.from_bytes(command.encode("ascii"), "little")
    return struct.pack(
        "<6I", number, arg0, arg1, len(payload), sum(payload) & 0xFFFFFFFF, number ^ 0xFFFFFFFF
    ) + payload


def _read_exact(sock: socket.socket, count: int, deadline: float) -> bytes:
    result = bytearray()
    while len(result) < count:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("SDB request deadline exceeded")
        sock.settimeout(remaining)
        part = sock.recv(count - len(result))
        if not part:
            raise SdbError("SDB connection ended before a complete packet")
        result.extend(part)
    return bytes(result)


def _receive(sock: socket.socket, deadline: float) -> tuple[str, int, int, bytes]:
    command, arg0, arg1, length, checksum, magic = struct.unpack(
        "<6I", _read_exact(sock, 24, deadline)
    )
    if magic != command ^ 0xFFFFFFFF or length > MAX_PACKET:
        raise SdbError("invalid SDB packet header")
    data = _read_exact(sock, length, deadline)
    if sum(data) & 0xFFFFFFFF != checksum:
        raise SdbError("invalid SDB packet checksum")
    return command.to_bytes(4, "little").decode("ascii"), arg0, arg1, data


def request(
    host: str, service: str, *, expected_model: str, timeout: float = 12
) -> dict[str, object]:
    encoded = service.encode("utf-8")
    if b"\0" in encoded or len(encoded) >= MAX_PACKET:
        raise ValueError("SDB service must be under 4096 bytes and contain no NUL")
    deadline = time.monotonic() + timeout
    events: list[str] = []
    output = bytearray()
    opened = False
    remote: int | None = None
    with socket.create_connection((host, 26101), timeout=min(timeout, 5)) as sock:
        sock.sendall(_packet("CNXN", 0x01000000, MAX_PACKET, b"host::\0"))
        command, _, _, banner = _receive(sock, deadline)
        events.append(command)
        if command == "AUTH":
            raise SdbError("TV requested SDB authentication")
        if command != "CNXN":
            raise SdbError("unexpected SDB connection response")
        model = banner_model(banner, expected_model)
        sock.sendall(_packet("OPEN", 1, 0, encoded + b"\0"))
        while True:
            command, arg0, arg1, data = _receive(sock, deadline)
            events.append(command)
            if command == "AUTH":
                raise SdbError("TV requested SDB authentication")
            if command == "CLSE":
                if arg1 not in (0, 1) or (remote is not None and arg0 not in (0, remote)):
                    raise SdbError("unexpected SDB close stream")
                try:
                    sock.sendall(_packet("CLSE", 1, arg0))
                except OSError:
                    pass
                break
            if arg1 != 1:
                raise SdbError("unexpected SDB stream ID")
            if command == "OKAY" and not opened:
                opened, remote = True, arg0
            elif command == "WRTE" and opened and arg0 == remote:
                output.extend(data)
                if len(output) > MAX_OUTPUT:
                    raise SdbError("SDB output exceeded 1 MiB")
                sock.sendall(_packet("OKAY", 1, remote))
            else:
                raise SdbError(f"unexpected SDB event: {command}")
    return {
        "banner": banner.rstrip(b"\0").decode("utf-8", errors="replace"),
        "model": model,
        "stream_opened": opened,
        "events": events,
        "output": output.decode("utf-8", errors="replace"),
        "output_base64": base64.b64encode(output).decode("ascii"),
    }


class Sync:
    """Upload only to the owner SDK staging tree."""

    def __init__(self, host: str, *, expected_model: str, timeout: float = 60):
        self.deadline = time.monotonic() + timeout
        self.sock = socket.create_connection((host, 26101), timeout=5)
        self.buffer = bytearray()
        self.sock.sendall(_packet("CNXN", 0x01000000, MAX_PACKET, b"host::\0"))
        command, _, _, banner = _receive(self.sock, self.deadline)
        if command != "CNXN":
            self.sock.close()
            raise SdbError("unexpected SDB connection response")
        try:
            self.model = banner_model(banner, expected_model)
        except SdbError:
            self.sock.close()
            raise
        self.sock.sendall(_packet("OPEN", 1, 0, b"sync:\0"))
        command, self.peer, local, _ = _receive(self.sock, self.deadline)
        if command != "OKAY" or local != 1:
            self.sock.close()
            raise SdbError("SDB sync was refused")

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> "Sync":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _event(self) -> str:
        command, peer, local, data = _receive(self.sock, self.deadline)
        if peer != self.peer or local != 1:
            raise SdbError("wrong SDB sync stream")
        if command == "WRTE":
            self.buffer.extend(data)
            if len(self.buffer) > 262144:
                raise SdbError("oversized SDB sync buffer")
            self.sock.sendall(_packet("OKAY", 1, self.peer))
        elif command != "OKAY":
            raise SdbError(f"unexpected SDB sync event: {command}")
        return command

    def _send(self, data: bytes) -> None:
        for offset in range(0, len(data), MAX_PACKET):
            self.sock.sendall(_packet("WRTE", 1, self.peer, data[offset : offset + MAX_PACKET]))
            while self._event() != "OKAY":
                pass

    def _read(self, count: int) -> bytes:
        while len(self.buffer) < count:
            self._event()
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    @staticmethod
    def _path(path: str) -> bytes:
        if not path.startswith(STAGING_PREFIX) or ".." in path or "\0" in path:
            raise ValueError("path is outside the SDK staging directory")
        return path.encode("utf-8")

    def put(self, path: str, data: bytes, mode: int = 0o644) -> None:
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("upload exceeds 8 MiB")
        if mode not in (0o600, 0o644):
            raise ValueError("unsupported SDB upload mode")
        target = self._path(path) + f",{0o100000 | mode}".encode("ascii")
        self._send(b"SEND" + struct.pack("<I", len(target)) + target)
        for offset in range(0, len(data), 4088):
            block = data[offset : offset + 4088]
            self._send(b"DATA" + struct.pack("<I", len(block)) + block)
        self._send(b"DONE" + struct.pack("<I", int(time.time())))
        tag, length = struct.unpack("<4sI", self._read(8))
        if tag != b"OKAY" or length != 0:
            detail = self._read(length).decode(errors="replace") if length < 4096 else "oversized error"
            raise SdbError(f"SDB upload failed: {detail}")

    def get(self, path: str, limit: int = 1024 * 1024) -> bytes:
        encoded = self._path(path)
        self._send(b"RECV" + struct.pack("<I", len(encoded)) + encoded)
        result = bytearray()
        while True:
            tag, length = struct.unpack("<4sI", self._read(8))
            if tag == b"DONE":
                return bytes(result)
            if tag != b"DATA" or length > 65536 or len(result) + length > limit:
                raise SdbError("SDB read failed or exceeded its bound")
            result.extend(self._read(length))
