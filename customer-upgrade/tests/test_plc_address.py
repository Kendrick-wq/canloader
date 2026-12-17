import socket
import unittest
from unittest.mock import patch

from plc_address import open_socket, parse_endpoint


class AddressTests(unittest.TestCase):
    def test_supported_addresses(self):
        for value, expected in [
            ("192.168.1.12", ("192.168.1.12", 22)),
            ("10.0.0.1:2222", ("10.0.0.1", 2222)),
            (" PLC-001 ", ("plc-001", 22)),
            ("PLC.Example.com:65535", ("plc.example.com", 65535)),
            ("站点.example:22", ("站点.example".encode("idna").decode(), 22)),
        ]:
            with self.subTest(value=value):
                self.assertEqual(parse_endpoint(value), expected)

    def test_invalid_addresses(self):
        for value in ["", None, "plc:", "plc:0", "plc:65536", "plc:abc", "plc:22:22",
                      "user@host", "http://plc", "plc/path", "a..b", "-host", "a b",
                      "127.0.0.1", "0.0.0.0", "169.254.1.2", "224.0.0.2", "999.1.2.3"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_endpoint(value)

    @patch("plc_address.socket.create_connection")
    @patch("plc_address.socket.getaddrinfo")
    def test_resolved_addresses_are_validated(self, resolve, connect):
        resolve.return_value = [(2, 1, 6, "", ("127.0.0.1", 2222))]
        with self.assertRaises(socket.gaierror):
            open_socket("plc.example", 2222)
        connect.assert_not_called()
        resolve.return_value.append((2, 1, 6, "", ("10.0.0.2", 2222)))
        open_socket("plc.example", 2222)
        self.assertEqual(connect.call_args.args[0], ("10.0.0.2", 2222))
