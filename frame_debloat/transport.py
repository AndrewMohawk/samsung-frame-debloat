"""Pinned mutual-TLS command transport for the TV root service."""

from __future__ import annotations

import hashlib
import re
import select
import shlex
import socket
import ssl
import time
import uuid
from pathlib import Path


PIN = re.compile(r"[0-9a-fA-F]{64}")


class TransportError(RuntimeError):
    pass


class TlsRootTransport:
    def __init__(self, host: str, tls_directory: Path, timeout: float = 30, port: int = 26446):
        self.host = host
        self.directory = tls_directory
        self.timeout = timeout
        self.port = port

    def _connect(self) -> ssl.SSLSocket:
        raw_pin = (self.directory / "server-pin.sha256").read_text(encoding="ascii").strip()
        if not PIN.fullmatch(raw_pin):
            raise TransportError("invalid server certificate pin")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.load_cert_chain(
            certfile=str(self.directory / "client.crt"), keyfile=str(self.directory / "client.key")
        )
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                raw = socket.create_connection((self.host, self.port), timeout=max(0.1, deadline - time.monotonic()))
                break
            except (ConnectionRefusedError, ConnectionResetError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(min(0.25, max(0.01, deadline - time.monotonic())))
        try:
            stream = context.wrap_socket(raw, server_hostname=self.host)
            peer = stream.getpeercert(binary_form=True)
            if not peer or hashlib.sha256(peer).hexdigest() != raw_pin.lower():
                raise TransportError("TV server certificate does not match the local pin")
            return stream
        except BaseException:
            raw.close()
            raise

    @staticmethod
    def _recv(stream: ssl.SSLSocket, deadline: float) -> bytes:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("TV shell timed out")
            if stream.pending() or select.select([stream], [], [], remaining)[0]:
                return stream.recv(65536)

    def run(self, command: str) -> str:
        if "\0" in command:
            raise TransportError("remote command contains NUL")
        with self._connect() as stream:
            ready = ("FRAME_READY_" + uuid.uuid4().hex).encode("ascii")
            stream.sendall(b"printf '\\n%s\\n' '" + ready + b"'; exec /bin/sh -s\n")
            buffer = bytearray()
            deadline = time.monotonic() + self.timeout
            while True:
                chunk = self._recv(stream, deadline)
                if not chunk:
                    raise TransportError("TV shell closed before command mode")
                buffer.extend(chunk)
                if any(line.rstrip(b"\r") == ready for line in buffer.split(b"\n")[:-1]):
                    break
                if len(buffer) > 65536:
                    raise TransportError("TV shell did not enter command mode")

            marker = ("FRAME_EXIT_" + uuid.uuid4().hex + "=").encode("ascii")
            script = (
                "sh -c " + shlex.quote(command) + "; frame_rc=$?; "
                "printf '\\n%s%d\\n' " + shlex.quote(marker.decode("ascii")) + " \"$frame_rc\"; exit\n"
            )
            stream.sendall(script.encode("utf-8"))
            output = bytearray()
            buffer.clear()
            deadline = time.monotonic() + self.timeout
            while True:
                chunk = self._recv(stream, deadline)
                if not chunk:
                    raise TransportError("TV shell closed before reporting command status")
                buffer.extend(chunk)
                while b"\n" in buffer:
                    line, _, tail = buffer.partition(b"\n")
                    buffer = bytearray(tail)
                    candidate = line.rstrip(b"\r")
                    if candidate.startswith(marker) and candidate[len(marker) :].isdigit():
                        status = int(candidate[len(marker) :])
                        text = output.decode("utf-8", errors="replace")
                        if status:
                            raise TransportError(f"remote command failed ({status}): {text[-2000:].strip()}")
                        return text
                    output.extend(line + b"\n")
                    if len(output) > 16 * 1024 * 1024:
                        raise TransportError("remote output exceeded 16 MiB")
