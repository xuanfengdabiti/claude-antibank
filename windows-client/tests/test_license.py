import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from client.config import ClientConfig
from client.licensing import LicenseManager, _dpapi_protect, _dpapi_unprotect
from server.license_core import generate_keypair, issue_license, load_public, sign_payload, verify_payload, load_private
from server.server import create_server


@unittest.skipUnless(os.name == "nt", "DPAPI integration requires Windows")
class LicenseIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private = self.root / "private.pem"
        self.public = self.root / "public.pem"
        generate_keypair(self.private, self.public)
        self.db = self.root / "licenses.db"
        self.issued = issue_license(self.db, "integration-test", 30, 1)
        self.httpd = create_server("127.0.0.1", 0, self.db, self.private)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.old_home = os.environ.get("CLAUDE_ENV_HOME")
        os.environ["CLAUDE_ENV_HOME"] = str(self.root / "client")
        self.config = ClientConfig(
            license_server=f"http://127.0.0.1:{self.httpd.server_port}",
            license_public_key_file=str(self.public),
            request_timeout_sec=5,
        )

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        if self.old_home is None:
            os.environ.pop("CLAUDE_ENV_HOME", None)
        else:
            os.environ["CLAUDE_ENV_HOME"] = self.old_home
        self.temp.cleanup()

    def test_dpapi_roundtrip(self):
        encrypted = _dpapi_protect(b"secret-license-material")
        self.assertNotIn(b"secret-license-material", encrypted)
        self.assertEqual(_dpapi_unprotect(encrypted), b"secret-license-material")

    def test_activate_refresh_deactivate(self):
        manager = LicenseManager(self.config)
        activated = manager.activate(self.issued["activationCode"])
        self.assertEqual(activated["state"], "active")
        self.assertEqual(activated["license"]["customerId"], "integration-test")
        status = manager.status(allow_network=True)
        self.assertEqual(status["state"], "active")
        record = manager._load()
        refreshed = manager._refresh(record)
        self.assertEqual(refreshed["state"], "active")
        manager.deactivate()
        self.assertEqual(manager.status()["state"], "unactivated")

    def test_tampered_license_is_rejected(self):
        payload = {"v": 1, "exp": "2099-01-01T00:00:00+00:00"}
        token = sign_payload(payload, load_private(self.private))
        encoded, signature = token.split(".")
        raw = json.loads(__import__("base64").urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        raw["exp"] = "2000-01-01T00:00:00+00:00"
        forged = __import__("base64").urlsafe_b64encode(json.dumps(raw).encode()).rstrip(b"=").decode() + "." + signature
        with self.assertRaises(Exception):
            verify_payload(forged, load_public(self.public))


if __name__ == "__main__":
    unittest.main()
