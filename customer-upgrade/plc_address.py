"""PLC SSH endpoints. Keep the SSH host identity separate from DNS results."""

import ipaddress
import re
import socket
import time


def allowed_ipv4(value):
    ip = ipaddress.IPv4Address(value)
    return not (ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_link_local
                or ip == ipaddress.IPv4Address("255.255.255.255"))


def parse_endpoint(value):
    if not isinstance(value, str):
        raise ValueError("Invalid PLC address")
    host, sep, port_text = value.strip().partition(":")
    if sep and not re.fullmatch(r"[0-9]{1,5}", port_text):
        raise ValueError("Invalid SSH port")
    port = int(port_text) if sep else 22
    if not 1 <= port <= 65535 or not host:
        raise ValueError("Invalid PLC address or port")
    if re.fullmatch(r"[0-9.]+", host):
        if not allowed_ipv4(host):
            raise ValueError("Unsupported PLC IPv4 address")
    else:
        host = host.encode("idna").decode("ascii").lower()
        labels = host.removesuffix(".").split(".")
        if (len(host.removesuffix(".")) > 253 or labels[-1].isdigit()
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)):
            raise ValueError("Invalid PLC hostname")
    return host, port


def open_socket(host, port, timeout=8):
    # Resolve once per connection. Only pass validated IPv4 addresses to TCP.
    answers = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    deadline = time.monotonic() + timeout
    last_error = None
    for ip in dict.fromkeys(answer[4][0] for answer in answers):
        if not allowed_ipv4(ip):
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            return socket.create_connection((ip, port), timeout=remaining)
        except OSError as exc:
            last_error = exc
    if last_error:
        raise last_error
    raise socket.gaierror("No supported PLC IPv4 address")
