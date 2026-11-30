"""Direct HTTPS with checked DNS answers and absolute I/O deadlines."""

import contextlib
import http.client
import io
import ipaddress
import queue
import socket
import ssl
import threading
import time


class TransportError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# A hung system lookup must not leave an unbounded number of resolver threads.
_RESOLVER = threading.BoundedSemaphore(1)
_IPV6_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
_SPECIAL_USE = (
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.88.99.0/24"),
    ipaddress.ip_network("2001::/32"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("3fff::/20"),
)


def _remaining(deadline, code="timeout"):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TransportError(code)
    return remaining


def _checked_address(family, sockaddr):
    if family not in (socket.AF_INET, socket.AF_INET6):
        raise TransportError("unsafe_address")
    try:
        address = ipaddress.ip_address(sockaddr[0])
        expected_version = 4 if family == socket.AF_INET else 6
        if address.version != expected_version or sockaddr[1] != 443:
            raise TransportError("unsafe_address")
        if family == socket.AF_INET6 and (
            sockaddr[2:] != (0, 0)
            or address.ipv4_mapped is not None
            or address not in _IPV6_GLOBAL_UNICAST
        ):
            raise TransportError("unsafe_address")
    except (ValueError, IndexError, TypeError):
        raise TransportError("unsafe_address") from None
    if (
        not address.is_global
        or address.is_multicast
        or address.is_reserved
        or any(address in network for network in _SPECIAL_USE)
    ):
        raise TransportError("unsafe_address")
    if family == socket.AF_INET:
        return str(address), 443
    return str(address), 443, 0, 0


def _resolve(host, deadline):
    if not _RESOLVER.acquire(timeout=_remaining(deadline, "dns_timeout")):
        raise TransportError("dns_timeout")
    result = queue.Queue(maxsize=1)

    def lookup():
        try:
            records = socket.getaddrinfo(
                host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP
            )
            result.put(records)
        except OSError:
            result.put(None)
        finally:
            _RESOLVER.release()

    try:
        threading.Thread(target=lookup, daemon=True, name="astra-dns").start()
    except RuntimeError:
        _RESOLVER.release()
        raise TransportError("dns_failure") from None
    try:
        records = result.get(timeout=_remaining(deadline, "dns_timeout"))
    except queue.Empty:
        raise TransportError("dns_timeout") from None
    if not records:
        raise TransportError("dns_failure")

    # Validate the entire answer set before connecting to any address.
    return list(dict.fromkeys(
        (family, _checked_address(family, sockaddr))
        for family, _, _, _, sockaddr in records
    ))


def _connect(host, addresses, deadline, connect_timeout):
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
    except (OSError, ValueError):
        raise TransportError("tls_failure") from None
    attempt_timeout = connect_timeout / min(len(addresses), 3)
    timed_out = False
    for family, address in addresses:
        with contextlib.ExitStack() as cleanup:
            try:
                raw = cleanup.enter_context(socket.socket(family, socket.SOCK_STREAM))
                raw.settimeout(min(attempt_timeout, _remaining(deadline)))
                raw.connect(address)
                if _checked_address(family, raw.getpeername()) != address:
                    raise TransportError("unsafe_address")
                raw.settimeout(_remaining(deadline))
                encrypted = context.wrap_socket(raw, server_hostname=host)
                cleanup.pop_all()
                return encrypted
            except ssl.SSLError:
                raise TransportError("tls_failure") from None
            except TimeoutError:
                timed_out = True
            except OSError:
                continue
    raise TransportError("timeout" if timed_out else "connection_failed")


class _DeadlineReader(io.RawIOBase):
    def __init__(self, sock, deadline, read_timeout, header_limit):
        self.sock = sock
        self.deadline = deadline
        self.read_timeout = read_timeout
        self.bytes_read = 0
        self.limit = header_limit
        self.limit_code = "headers_too_large"

    def readable(self):
        return True

    def readinto(self, buffer):
        budget = self.limit - self.bytes_read
        if budget <= 0:
            raise TransportError(self.limit_code)
        try:
            self.sock.settimeout(min(self.read_timeout, _remaining(self.deadline)))
            count = self.sock.recv_into(memoryview(buffer)[:budget])
        except TimeoutError:
            raise TransportError("timeout") from None
        except OSError:
            raise TransportError("read_failure") from None
        self.bytes_read += count
        return count


class _HTTPS:
    def __init__(self, sock, deadline, read_timeout, header_limit, wire_limit):
        self.sock = sock
        self.deadline = deadline
        self.read_timeout = read_timeout
        self.reader = _DeadlineReader(sock, deadline, read_timeout, header_limit)
        self.wire_limit = wire_limit

    def sendall(self, data):
        try:
            self.sock.settimeout(min(self.read_timeout, _remaining(self.deadline)))
            self.sock.sendall(data)
        except TimeoutError:
            raise TransportError("timeout") from None
        except OSError:
            raise TransportError("write_failure") from None

    def makefile(self, mode):
        if mode != "rb":
            raise ValueError("HTTP response stream must be read-only")
        return io.BufferedReader(self.reader)

    def response(self):
        response = http.client.HTTPResponse(self)
        try:
            response.begin()
        except BaseException:
            response.close()
            raise
        self.reader.limit = self.wire_limit
        self.reader.limit_code = "wire_too_large"
        return response


@contextlib.contextmanager
def open_https(host, *, dns_timeout, connect_timeout, read_timeout, total_timeout,
               header_limit, wire_limit):
    """Open a TLS socket directly to a checked peer and authenticate the hostname."""
    deadline = time.monotonic() + total_timeout
    addresses = _resolve(host, min(deadline, time.monotonic() + dns_timeout))
    connect_deadline = min(deadline, time.monotonic() + connect_timeout)
    with _connect(host, addresses, connect_deadline, connect_timeout) as sock:
        yield _HTTPS(sock, deadline, read_timeout, header_limit, wire_limit)
