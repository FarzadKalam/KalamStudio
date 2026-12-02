import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("bridge", Path(__file__).with_name("kalam-instagram-bridge.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BridgeTests(unittest.TestCase):
    def fixture(self, root, ingest=lambda event: None):
        config = {"accounts": [{"id": "saved-id", "remoteAccountId": "remote", "connectionId": "saved-connection"}], "connections": []}
        bridge = module.Bridge("https://api.example.test/functions/v1/instagram-boxapi", "igb_test", root,
                               lambda: config, lambda updated: config.update(updated), ingest, lambda: [])
        return bridge, config

    def test_retains_rule_account_identity_and_restricts_to_granted_pages(self):
        with tempfile.TemporaryDirectory() as root:
            bridge, config = self.fixture(root)
            bridge.request = lambda *args, **kwargs: {"success": True, "data": [{"id": "remote", "username": "page", "is_active": True}]}
            bridge.accounts()
            self.assertEqual(config["accounts"][0]["id"], "saved-id")
            self.assertEqual(config["accounts"][0]["connectionId"], "saved-connection")
            self.assertTrue(config["connections"][0]["managed"])

    def test_cursor_advances_only_after_durable_ingestion(self):
        with tempfile.TemporaryDirectory() as root:
            def fail(event):
                raise RuntimeError("disk error")
            bridge, _ = self.fixture(root, fail)
            bridge.request = lambda *args, **kwargs: {"success": True, "events": [{"event_type": "bridge_message", "payload": {"record": {"id": "record", "direction": "inbound"}}}], "cursor": "12"}
            with self.assertRaises(RuntimeError):
                bridge.poll_once()
            self.assertFalse((Path(root) / "tazesystem-cursor.json").exists())
            bridge.ingest = lambda event: None
            bridge.poll_once()
            self.assertIn('"12"', (Path(root) / "tazesystem-cursor.json").read_text())

    def test_outgoing_echo_retains_its_source_and_is_never_an_incoming_message(self):
        with tempfile.TemporaryDirectory() as root:
            bridge, _ = self.fixture(root)
            result = bridge._envelope({"event_type": "bridge_message", "payload": {
                "remote_account_id": "remote", "contact": {"id": "customer"},
                "record": {"id": "message", "direction": "outbound", "source_app": "tazesystem", "content_text": "answer"}}})
            self.assertEqual(result["_taze"]["direction"], "outgoing")
            self.assertEqual(result["_taze"]["sourceApp"], "tazesystem")
            self.assertEqual(result["data"]["recipient"]["id"], "customer")


if __name__ == "__main__":
    unittest.main()
