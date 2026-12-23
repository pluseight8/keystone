"""Public synthetic identifiers only."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import connection_code


class Codes(unittest.TestCase):
    def test_operator_and_client_round_trip(self):
        for host in ("192.0.2.23", "2001:db8::23"):
            client = "ab" * 32
            settings = dict(pin="cd" * 32, host=host, port="443", v4="10.77.0.4",
                            v6="fd42:77::4", dns="2001:db8::5")
            text = connection_code.encode(client, **settings)
            self.assertEqual(settings, connection_code.parse(text, client))
            with self.assertRaises(connection_code.WrongDevice):
                connection_code.parse(text, "dd" * 32)
            for key, value in (("pin", client), ("dns", settings["v4"]), ("host", "host.test"),
                               ("host", "fe80::1"), ("v6", "::ffff:192.0.2.3"), ("port", "00080"),
                               ("host", settings["v4"]), ("host", "fd42:0077:0:0:0::4"),
                               ("host", "255.255.255.255"), ("v4", "255.255.255.255"),
                               ("dns", "255.255.255.255"),
                               ("dns", "192.0.2.3|extra")):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    connection_code.encode(client, **(settings | {key: value}))

    def test_operator_writes_one_private_code_without_overwriting_or_echoing(self):
        client, pin = "a" * 64, "b" * 64
        args = [sys.executable, "-IB", connection_code.__file__, "--client", client, "--exit", pin,
                "--host", "2001:db8::23", "--port", "443", "--v4", "10.77.0.4",
                "--v6", "fd42:77::4", "--dns", "192.0.2.53"]
        printed = subprocess.run(args, check=True, capture_output=True).stdout
        self.assertEqual(printed, f"KNP1|{client}|{pin}|2001:db8::23|443|10.77.0.4|fd42:77::4|192.0.2.53\n".encode())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "private code.txt"
            result = subprocess.run([*args, "--output", path], check=True, capture_output=True)
            self.assertEqual((result.stdout, result.stderr), (b"", b""))
            self.assertEqual(path.read_bytes(), printed)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(root.iterdir()), [path])
            link = root / "link.txt"
            link.symlink_to(path)
            for destination in (path, link):
                result = subprocess.run([*args[:-1], "192.0.2.54", "--output", destination], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(client.encode(), result.stdout + result.stderr)
                self.assertEqual(path.read_bytes(), printed)
                self.assertTrue(link.is_symlink())
            self.assertEqual(set(root.iterdir()), {link, path})

    def test_failed_or_invalid_document_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = (root / "device.txt", "c" * 64, "d" * 64, "192.0.2.1", 443, "10.0.0.2", "fd42::2")
            with self.assertRaises(ValueError):
                connection_code.write_document(*args, "255.255.255.255")
            for failure in ("fsync", "link"):
                with patch.object(connection_code.os, failure, side_effect=OSError()), self.assertRaises(OSError):
                    connection_code.write_document(*args, "192.0.2.53")
                self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
