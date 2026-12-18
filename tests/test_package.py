"""Verify the public package imports and typing support."""

import unittest
from importlib.resources import files

import zte_sms
from zte_sms import Modem, ModemError, SmsMessage, SmsTag


class PackageTests(unittest.TestCase):
    def test_package_exports(self):
        self.assertEqual(
            set(zte_sms.__all__),
            {cls.__name__ for cls in (Modem, ModemError, SmsMessage, SmsTag)},
        )
        self.assertIsInstance(SmsMessage(id=1, tag=SmsTag.READ), dict)

    def test_typing_marker(self):
        self.assertTrue(files(zte_sms).joinpath("py.typed").is_file())
