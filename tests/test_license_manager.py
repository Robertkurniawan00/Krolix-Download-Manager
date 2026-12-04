import os
import unittest
import tempfile

from app.core.database import Database
from app.core.license_manager import LicenseManager, LicenseStatus


class TestLicenseManager(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_license.db")
        self.db = Database(self.db_path)
        # Reset singleton for clean isolated testing
        LicenseManager._instance = None
        self.mgr = LicenseManager(self.db)

    def tearDown(self):
        try:
            import shutil
            shutil.rmtree(self.temp_dir, ignore_errors=True)
        except Exception:
            pass

    def test_initial_full_version_state(self):
        status = self.mgr.get_status()
        self.assertEqual(status, LicenseStatus.FULL_VERSION)
        self.assertTrue(self.mgr.is_full_version())
        self.assertFalse(self.mgr.is_trial_active())
        self.assertFalse(self.mgr.is_master_mode())
        self.assertEqual(self.mgr.get_trial_days_remaining(), 0)

    def test_full_version_feature_allowance(self):
        self.assertTrue(self.mgr.is_feature_allowed("site_grabber"))
        self.assertTrue(self.mgr.is_feature_allowed("scheduler"))
        self.assertTrue(self.mgr.is_feature_allowed("batch_download"))
        self.assertTrue(self.mgr.is_feature_allowed("high_connections"))
        self.assertTrue(self.mgr.is_feature_allowed("unlimited_concurrent"))
        self.assertEqual(self.mgr.get_max_segments_allowed(), 32)
        self.assertEqual(self.mgr.get_max_concurrent_allowed(), 32)

    def test_blacklisted_serial_detection(self):
        """Tests that notoriously leaked serial keys from cracking forums are caught immediately."""
        email = "pirate@torrents.ru"
        leaked_key = "7HL92-9F4K2-109KD-84720"

        valid, code, msg = self.mgr.validate_serial_key("Pirate", "User", email, leaked_key)
        self.assertFalse(valid)
        self.assertEqual(code, "FAKE_SERIAL_BLACKLIST")
        self.assertIn("daftar hitam", msg)

    def test_invalid_serial_format(self):
        valid, code, msg = self.mgr.validate_serial_key("User", "Test", "user@test.com", "INVALID-SERIAL-FORMAT")
        self.assertFalse(valid)
        self.assertEqual(code, "INVALID_KEY")

    def test_database_tampering_cannot_escalate_master(self):
        """Attacker manually modifies SQLite database to pretend to be Master Mode."""
        self.db.set_setting("license_status", "master_mode")
        self.db.set_setting("license_serial_key", "ZMMST-FAKE1-22222-33333")
        self.db.set_setting("license_user_first_name", "Hacker")
        self.db.set_setting("license_user_last_name", "Crack")
        self.db.set_setting("license_user_email", "hacker@crack.com")

        status = self.mgr.get_status()
        self.assertEqual(status, LicenseStatus.FULL_VERSION)
        self.assertFalse(self.mgr.is_master_mode())

    def test_full_version_persists_after_trial_expiry_or_unregister(self):
        self.mgr.set_trial_expired_for_testing()
        self.mgr.unregister()
        self.assertEqual(self.mgr.get_status(), LicenseStatus.FULL_VERSION)
        self.assertTrue(self.mgr.is_full_version())
        self.assertFalse(self.mgr.is_trial_active())
        self.assertTrue(self.mgr.is_feature_allowed("site_grabber"))
        self.assertTrue(self.mgr.is_feature_allowed("scheduler"))
        self.assertEqual(self.mgr.get_max_segments_allowed(), 32)
        self.assertEqual(self.mgr.get_max_concurrent_allowed(), 32)


if __name__ == "__main__":
    unittest.main()
