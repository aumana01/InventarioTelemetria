import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.sql_repository import SqlMeterRepository, sql_driver_candidates


DRIVER_18 = "ODBC Driver 18 for SQL Server"
DRIVER_17 = "ODBC Driver 17 for SQL Server"
DRIVER_13 = "ODBC Driver 13 for SQL Server"


class FakeOdbcError(Exception):
    pass


def repository(driver):
    return SqlMeterRepository(SimpleNamespace(
        sql_configured=True, sql_driver=driver,
        sql_server="test", sql_database="test",
        sql_username="test", sql_password="test",
    ))


class SqlDriverTests(unittest.TestCase):
    def test_prefers_explicit_installed_driver(self):
        self.assertEqual(
            sql_driver_candidates(DRIVER_13, [DRIVER_18, DRIVER_13]),
            [DRIVER_13, DRIVER_18],
        )

    def test_missing_driver_13_falls_back_to_18_then_17(self):
        self.assertEqual(
            sql_driver_candidates(DRIVER_13, [DRIVER_17, DRIVER_18]),
            [DRIVER_18, DRIVER_17],
        )

    def test_auto_prefers_newest_supported_driver(self):
        self.assertEqual(
            sql_driver_candidates("auto", [DRIVER_13, DRIVER_17, "FreeTDS"]),
            [DRIVER_17, DRIVER_13],
        )

    def test_no_microsoft_driver_has_actionable_error_and_no_connection(self):
        fake = SimpleNamespace(drivers=lambda: ["FreeTDS"], connect=Mock(), Error=FakeOdbcError)
        with patch.dict(sys.modules, {"pyodbc": fake}):
            repo = repository(DRIVER_13)
            ready, message = repo.driver_status()
            self.assertFalse(ready)
            self.assertIn("Supabase".lower(), message.lower())
            with self.assertRaisesRegex(RuntimeError, "No hay un controlador ODBC"):
                repo.connect()
            fake.connect.assert_not_called()

    def test_connection_uses_available_driver_for_legacy_configuration(self):
        fake = SimpleNamespace(drivers=lambda: [DRIVER_18], connect=Mock(), Error=FakeOdbcError)
        with patch.dict(sys.modules, {"pyodbc": fake}):
            repo = repository(DRIVER_13)
            self.assertTrue(repo.driver_status()[0])
            fake.connect.assert_not_called()
            self.assertIs(repo.connect(), fake.connect.return_value)
            self.assertIn(f"DRIVER={{{DRIVER_18}}};", fake.connect.call_args.args[0])

    def test_registered_but_missing_library_falls_back(self):
        result = object()
        fake = SimpleNamespace(
            drivers=lambda: [DRIVER_13, DRIVER_17],
            connect=Mock(side_effect=[
                FakeOdbcError("01000", "Can't open lib 'ODBC Driver 13 for SQL Server'"),
                result,
            ]),
            Error=FakeOdbcError,
        )
        with patch.dict(sys.modules, {"pyodbc": fake}):
            self.assertIs(repository(DRIVER_13).connect(), result)
        self.assertEqual(fake.connect.call_count, 2)
        self.assertIn(DRIVER_17, fake.connect.call_args.args[0])

    def test_authentication_error_does_not_retry(self):
        fake = SimpleNamespace(
            drivers=lambda: [DRIVER_18, DRIVER_17],
            connect=Mock(side_effect=FakeOdbcError("28000", "Login failed")),
            Error=FakeOdbcError,
        )
        with patch.dict(sys.modules, {"pyodbc": fake}):
            with self.assertRaisesRegex(FakeOdbcError, "Login failed"):
                repository("auto").connect()
        self.assertEqual(fake.connect.call_count, 1)
