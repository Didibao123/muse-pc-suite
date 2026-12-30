"""Update check tests. Run: python3 test_update.py"""
import os,sys,unittest
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
from core import update
class TestUpdate(unittest.TestCase):
    def test_version_compare(self):
        self.assertTrue(update.is_newer("v1.0","0.9"))
        self.assertTrue(update.is_newer("v0.10.0","0.9"))
        self.assertFalse(update.is_newer("v0.9","0.9"))
        self.assertFalse(update.is_newer("v0.8","0.9"))
    def test_not_configured_honest(self):
        r=update.check_update("")
        self.assertEqual(r["status"],"not_configured")
    def test_available_and_up_to_date(self):
        r=update.check_update("o/r",fetcher=lambda u:{"tag_name":"v1.0","html_url":"https://example.invalid/r"})
        self.assertEqual(r["status"],"update_available")
        r=update.check_update("o/r",fetcher=lambda u:{"tag_name":"v0.9"})
        self.assertEqual(r["status"],"up_to_date")
    def test_failure_never_raises(self):
        def boom(u): raise OSError("offline")
        r=update.check_update("o/r",fetcher=boom)
        self.assertEqual(r["status"],"check_failed")
if __name__=="__main__": unittest.main(verbosity=2)
