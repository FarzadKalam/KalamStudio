from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

if "cgi" not in sys.modules:
    cgi_stub = types.ModuleType("cgi")
    cgi_stub.FieldStorage = object
    sys.modules["cgi"] = cgi_stub
spec = importlib.util.spec_from_file_location("studio_engagement_regressions", Path(__file__).resolve().parents[1] / "kalam-design-gateway.app.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class Form:
    def __init__(self, **values):
        self.values = values

    def getfirst(self, key, default=""):
        return self.values.get(key, default)


class EngagementInboxTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        patch = mock.patch.multiple(gateway,
            DATA_DIR=root, ENGAGEMENT_DIR=root / "engagement",
            ENGAGEMENT_INBOX_FILE=root / "engagement/inbox.json",
            ENGAGEMENT_CONFIG_FILE=root / "engagement/config.json",
            ENGAGEMENT_RULES_FILE=root / "engagement/rules.json",
            ENGAGEMENT_TAGS_FILE=root / "engagement/tags.json",
            ENGAGEMENT_POST_CACHE_FILE=root / "engagement/previews.json",
            ENGAGEMENT_MEDIA_DIR=root / "engagement/media", BOXAPI_WEBHOOK_SECRET="test-secret")
        patch.start()
        self.addCleanup(patch.stop)
        for name in ["managed_instagram_bridge", "queue_engagement_item_media", "engagement_queue_post_previews", "notify_browser", "request_engagement_profile_async"]:
            patch = mock.patch.object(gateway, name, return_value=None)
            patch.start()
            self.addCleanup(patch.stop)
        gateway.engagement_save(gateway.ENGAGEMENT_CONFIG_FILE, {"connections": [], "accounts": [
            {"id": "connection:remote", "remoteAccountId": "remote", "active": True},
            {"id": "connection:other", "remoteAccountId": "other", "active": True},
        ]})
        gateway.engagement_save(gateway.ENGAGEMENT_INBOX_FILE, [])

    def ingest(self, body, trusted=False):
        data = json.dumps(body).encode()
        status = []
        environment = {"CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data),
                       "QUERY_STRING": "secret=test-secret", "kalam.bridge_verified": trusted}
        response = gateway.ingest_box_webhook(environment, lambda code, headers: status.append(code))
        self.assertTrue(status[0].startswith("200"), response)
        return json.loads(b"".join(response))

    def test_control_callbacks_do_not_create_chats_or_run_reply_rules(self):
        with mock.patch.object(gateway, "engagement_apply_auto_rules") as apply:
            for kind in ["follow_status", "messaging_seen", "message_reactions", "send_message", "action.send_image", "conversation_conversations"]:
                self.ingest({"event_id": kind, "event_type": kind, "account_id": "remote", "data": {"success": True}})
            apply.assert_not_called()
        self.assertEqual(gateway.engagement_load(gateway.ENGAGEMENT_INBOX_FILE, []), [])

    def test_story_arrays_and_nested_request_account_are_cached_without_messages(self):
        for kind, data in [("list_stories", [{"id": "story", "media_url": "https://scontent.cdninstagram.com/story.jpg"}]),
                           ("action.list_stories", {"request": {"account_id": "remote"}, "result": {"stories": [{"id": "nested", "caption": "متن استوری"}]}})]:
            body = {"event_id": kind, "event_type": kind, "data": data}
            if isinstance(data, list):
                body["account_id"] = "remote"
            with mock.patch.object(gateway, "engagement_apply_auto_rules") as apply:
                self.ingest(body)
                apply.assert_not_called()
        cache = gateway.engagement_load(gateway.ENGAGEMENT_POST_CACHE_FILE, {})
        self.assertEqual(cache[gateway.engagement_post_cache_key("connection:remote", "story")]["mediaType"], "story")
        self.assertEqual(cache[gateway.engagement_post_cache_key("connection:remote", "nested")]["mediaCaption"], "متن استوری")
        self.assertEqual(gateway.engagement_load(gateway.ENGAGEMENT_INBOX_FILE, []), [])

    def test_historical_callbacks_enrich_story_without_rewriting_or_replaying_history(self):
        source = {"eventId": "message", "eventType": "messaging", "accountId": "connection:remote", "senderId": "person",
                  "mediaId": "story", "mediaType": "story_reply", "text": "پاسخ", "receivedAt": 200, "status": "auto_replied"}
        metadata = {"eventId": "metadata", "eventType": "list_stories", "receivedAt": 300, "raw": {
            "event_type": "list_stories", "data": {"request": {"account_id": "remote"}, "result": {"stories": [
                {"id": "story", "caption": "زمینهٔ درست استوری", "thumbnail_url": "https://scontent.cdninstagram.com/new.jpg"}]}}}}
        other = {**metadata, "eventId": "other-metadata", "receivedAt": 400, "raw": {
            "event_type": "list_stories", "account_id": "other", "data": {"stories": [{"id": "story", "caption": "حساب دیگر"}]}}}
        gateway.engagement_save(gateway.ENGAGEMENT_INBOX_FILE, [source, metadata, other])
        before = gateway.ENGAGEMENT_INBOX_FILE.read_bytes()
        with mock.patch.object(gateway, "engagement_apply_auto_rules") as apply:
            response = gateway.engagement_inbox(Form(), {})
            apply.assert_not_called()
        self.assertEqual([row["eventId"] for row in response["items"]], ["message"])
        self.assertEqual(response["items"][0]["mediaType"], "story_reply")
        self.assertEqual(response["items"][0]["mediaCaption"], "زمینهٔ درست استوری")
        self.assertEqual(gateway.ENGAGEMENT_INBOX_FILE.read_bytes(), before)

    def test_attachment_only_messages_remain_visible_and_controls_leave_no_paging_holes(self):
        rows = [{"eventId": str(i), "eventType": "send_message", "receivedAt": 1000 + i} for i in range(50)]
        rows.append({"eventId": "image", "eventType": "messaging", "senderId": "person", "accountId": "connection:remote", "mediaType": "image", "receivedAt": 1})
        gateway.engagement_save(gateway.ENGAGEMENT_INBOX_FILE, rows)
        response = gateway.engagement_inbox(Form(limit="20"), {})
        self.assertEqual([row["eventId"] for row in response["items"]], ["image"])
        self.assertFalse(response["hasMore"])
        thread = gateway.engagement_thread(Form(eventId="image"), {})
        self.assertEqual(thread["total"], 1)

    def test_central_echo_retains_auto_reply_identity_and_never_sends_again(self):
        original = {"eventId": "echo", "eventType": "messaging", "accountId": "connection:remote", "senderId": "person",
                    "direction": "outgoing", "text": "پاسخ", "receivedAt": 100, "status": "sent",
                    "autoReply": True, "aiAutoReply": True, "parentEventId": "source", "ruleId": "rule", "conversationMaxMessages": 5}
        gateway.engagement_save(gateway.ENGAGEMENT_INBOX_FILE, [original])
        echo = {"event_id": "echo", "event_type": "messaging", "account_id": "remote", "data": {
            "sender": {"id": "remote"}, "recipient": {"id": "person"}, "message": {"text": "پاسخ"}},
            "_taze": {"direction": "outgoing", "sourceApp": "studio", "text": "پاسخ", "recordId": "central"}}
        with mock.patch.object(gateway, "engagement_apply_auto_rules") as apply, mock.patch.object(gateway, "engagement_box_request") as send:
            self.ingest(echo, trusted=True)
            self.ingest(echo, trusted=True)
            apply.assert_not_called()
            send.assert_not_called()
        rows = gateway.engagement_load(gateway.ENGAGEMENT_INBOX_FILE, [])
        self.assertEqual(len(rows), 1)
        for field in ["autoReply", "aiAutoReply", "parentEventId", "ruleId", "conversationMaxMessages"]:
            self.assertEqual(rows[0][field], original[field])

    def test_completed_inbound_duplicate_does_not_reactivate_its_rule(self):
        original = {"eventId": "done", "eventType": "messaging", "accountId": "connection:remote", "senderId": "person",
                    "status": "auto_replied", "receivedAt": 100, "ruleId": "rule"}
        gateway.engagement_save(gateway.ENGAGEMENT_INBOX_FILE, [original])
        with mock.patch.object(gateway, "engagement_apply_auto_rules") as apply:
            self.ingest({"event_id": "done", "event_type": "messaging", "account_id": "remote", "data": {"sender": {"id": "person"}, "message": {"text": "پاسخ"}}})
            apply.assert_not_called()
        self.assertEqual(gateway.engagement_load(gateway.ENGAGEMENT_INBOX_FILE, [])[0]["status"], "auto_replied")

    def test_tag_assignment_syncs_only_this_account_and_sender_and_failure_is_visible(self):
        source = {"eventId": "tag-source", "eventType": "messaging", "accountId": "connection:remote", "senderId": "person"}
        gateway.engagement_save(gateway.ENGAGEMENT_INBOX_FILE, [source])
        bridge = mock.Mock()
        with mock.patch.object(gateway, "managed_instagram_bridge", return_value=bridge), mock.patch.object(gateway, "engagement_account_for_item", return_value=({"remoteAccountId": "remote"}, {})):
            gateway.engagement_tags(Form(action="assign", eventId="tag-source", tags="تبلیغاتی"), {})
            bridge.request.assert_called_once_with("bridge_tags", accountId="remote", senderId="person", tags=["تبلیغاتی"])
            bridge.request.side_effect = RuntimeError("unavailable")
            with self.assertRaises(RuntimeError):
                gateway.engagement_tags(Form(action="assign", eventId="tag-source", tags="جدید"), {})
        self.assertEqual(gateway.engagement_load(gateway.ENGAGEMENT_INBOX_FILE, [])[0]["tags"], ["تبلیغاتی"])

    def test_model_timeout_and_empty_output_have_distinct_safe_errors(self):
        connection = {"label": "تارس", "model": "test-model"}
        for failure, expected in [(TimeoutError("private upstream detail"), "زمان دریافت پاسخ پایان یافت"),
                                  (ValueError("private upstream detail"), "پاسخ خالی یا نامعتبر")]:
            with mock.patch.object(gateway, "text_model_connection", return_value=connection), \
                 mock.patch.object(gateway._AI_PROVIDERS, "open_text_request", side_effect=failure) as request, \
                 mock.patch.object(gateway.time, "sleep"):
                with self.assertRaises(gateway.ClientError) as error:
                    gateway.morning_ai_text("test", "پاسخ ناموفق")
                self.assertIn(expected, str(error.exception))
                self.assertNotIn("private upstream detail", str(error.exception))
                self.assertEqual(request.call_count, 2)

    def test_post_metadata_failure_does_not_prevent_story_refresh_or_send_a_message(self):
        with mock.patch.object(gateway, "engagement_box_request", side_effect=[RuntimeError("unavailable"), {}]) as request:
            gateway.engagement_request_post_previews_async({"remoteAccountId": "remote"}, {})
        self.assertEqual([call.args[0] for call in request.call_args_list], ["/service/actions/list_posts", "/service/actions/list_stories"])
        self.assertTrue(all(call.args[2]["account_id"] == "remote" for call in request.call_args_list))

    def test_later_empty_metadata_does_not_hide_an_older_usable_story(self):
        old = {"eventId": "old", "eventType": "list_stories", "receivedAt": 100, "raw": {
            "account_id": "remote", "data": {"stories": [{"id": "story", "caption": "متن محفوظ"}]}}}
        empty = {"eventId": "empty", "eventType": "list_stories", "receivedAt": 200, "raw": {
            "account_id": "remote", "data": {"success": False, "result": None}}}
        previews = gateway.engagement_historical_previews([old, empty], gateway.engagement_config())
        self.assertEqual(previews[gateway.engagement_post_cache_key("connection:remote", "story")]["mediaCaption"], "متن محفوظ")


if __name__ == "__main__":
    unittest.main()
