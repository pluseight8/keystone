"""Public synthetic identifiers only."""
import unittest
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
                               ("dns", "192.0.2.3|extra")):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    connection_code.encode(client, **(settings | {key: value}))


if __name__ == "__main__":
    unittest.main()
