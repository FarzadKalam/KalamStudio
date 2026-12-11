from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock


GATEWAY_PATH = Path(__file__).resolve().parents[1] / "kalam-design-gateway.app.py"
if "cgi" not in sys.modules:
    cgi_stub = types.ModuleType("cgi")
    cgi_stub.FieldStorage = object
    sys.modules["cgi"] = cgi_stub
SPEC = importlib.util.spec_from_file_location("kalam_gateway_regression_test", GATEWAY_PATH)
assert SPEC and SPEC.loader
gateway = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gateway)


class FakeForm:
    def __init__(self, values: dict[str, str], items: list[object] | None = None):
        self.values = values
        self.list = items or []

    def getfirst(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)


class UploadWhoseTruthValueIsInvalid:
    name = "image"
    filename = "tara-front.jpg"

    def __init__(self) -> None:
        self.file = io.BytesIO(b"valid-test-image")

    def __bool__(self) -> bool:
        raise TypeError("Cannot be converted to bool.")


class GatewayRegressionTests(unittest.TestCase):
    def test_serial_non_studio_cannot_reuse_hidden_presenter_or_scene(self) -> None:
        for mode in ("generate", "preserve", "reference", "none"):
            request = {
                "format": {"slideMode": "carousel", "family": "studio", "baseFamily": "news", "template": "news_post", "studio": {"presenterIds": ["tara"]}},
                "image": {"mode": mode, "presenterIds": ["tara"], "referenceSelection": {"presenters": {"tara": {"mode": "auto"}}}},
            }
            gateway.normalize_series_visual_contract(request)
            self.assertEqual(request["format"]["family"], "news")
            self.assertNotIn("studio", request["format"])
            self.assertEqual(request["image"]["presenterIds"], [])
            self.assertEqual(request["image"]["referenceSelection"], {"presenters": {}})

    def test_serial_studio_keeps_its_explicit_contract(self) -> None:
        request = {"format": {"slideMode": "carousel", "family": "studio", "studio": {"presenterIds": []}}, "image": {"mode": "studio"}}
        gateway.normalize_series_visual_contract(request)
        self.assertEqual(request["format"]["studio"]["presenterIds"], [])

    def test_studio_without_presenter_has_no_portrait_or_character_direction(self) -> None:
        prompt = "\n".join(gateway.studio_image_prompt_sections({"presenterIds": [], "locationId": "newsroom", "monitor": {"mode": "blank"}}))
        self.assertIn("بدون مجری", prompt)
        self.assertNotIn("۱۶ تا ۲۴", prompt)
        self.assertNotIn("تک‌مجری", prompt)

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temporary.name)
        gateway.DATA_DIR = self.data_dir
        gateway.IMAGE_BASE_PROMPT_FILE = self.data_dir / "prompts" / "image-base.txt"
        gateway.IMAGE_NON_NEWS_PROMPT_FILE = self.data_dir / "prompts" / "image-non-news-base.txt"
        gateway.IMAGE_STYLE_PROMPT_FILE = self.data_dir / "prompts" / "image-style.txt"
        gateway.IMAGE_TEMPLATE_PROMPT_DIR = self.data_dir / "prompts" / "templates"
        gateway.TEXT_PROMPT_DIR = self.data_dir / "prompts" / "editorial"
        gateway.TEXT_MASTER_PROMPT_FILE = gateway.TEXT_PROMPT_DIR / "master.txt"
        gateway.TEXT_EXTRACT_PROMPT_FILE = gateway.TEXT_PROMPT_DIR / "extract.txt"
        gateway.VIDEO_ASSET_DIR = self.data_dir / "video-assets"
        gateway.VIDEO_ASSET_REGISTRY_FILE = gateway.VIDEO_ASSET_DIR / "registry.json"
        gateway.NEWS_SEEKER_DIR = self.data_dir / "news-seeker"
        gateway.NEWS_SEEKER_SNAPSHOTS_FILE = gateway.NEWS_SEEKER_DIR / "snapshots.json"
        gateway.NEWSROOM_QUEUE_FILE = gateway.NEWS_SEEKER_DIR / "publication-queue.json"
        gateway.ENGAGEMENT_DIR = self.data_dir / "engagement"
        gateway.ENGAGEMENT_MEDIA_DIR = gateway.ENGAGEMENT_DIR / "media"
        gateway.ENGAGEMENT_TAGS_FILE = gateway.ENGAGEMENT_DIR / "tags.json"
        gateway.ENGAGEMENT_CONFIG_FILE = gateway.ENGAGEMENT_DIR / "config.json"
        gateway.ENGAGEMENT_INBOX_FILE = gateway.ENGAGEMENT_DIR / "inbox.json"
        gateway.ENGAGEMENT_RULES_FILE = gateway.ENGAGEMENT_DIR / "rules.json"
        gateway.ENGAGEMENT_FOLLOW_STATUS_FILE = gateway.ENGAGEMENT_DIR / "follow-status.json"
        gateway.ENGAGEMENT_FOLLOW_GATES_FILE = gateway.ENGAGEMENT_DIR / "follow-gates.json"
        gateway.ACCESS_FILE = self.data_dir / "access.json"
        gateway.WEB_SESSIONS_FILE = self.data_dir / "web-sessions.json"
        gateway.WEB_LOGIN_ATTEMPTS_FILE = self.data_dir / "web-login-attempts.json"
        gateway.WEB_LOGIN_OTP_FILE = self.data_dir / "web-login-otp.json"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def studio_request(self, studio: dict) -> dict:
        return {
            "requestId": "00000000-0000-4000-8000-000000000001",
            "platform": "telegram",
            "brand": "kalametaze",
            "format": {"family": "studio", "template": "studio", "canvas": "story_1080x1920", "studio": studio},
            "content": {"titleOnly": False, "title": ""},
            "image": {"mode": "generate", "engine": "gpt_image_2"},
            "production": {"kind": "image"},
        }

    def test_video_asset_upload_never_evaluates_field_storage_truthiness(self) -> None:
        upload = UploadWhoseTruthValueIsInvalid()
        form = FakeForm(
            {"action": "add", "scope": "studio", "kind": "presenter", "entityId": "tara"},
            [upload],
        )
        with (
            mock.patch.object(gateway, "access_status", return_value="owner"),
            mock.patch.object(gateway, "require_owner"),
            mock.patch.object(gateway, "sync_media_to_s3", return_value=""),
        ):
            result = gateway.manage_video_assets(form, {"id": gateway.OWNER_ID})
        self.assertEqual(len(result["assets"]), 1)
        self.assertEqual(result["assets"][0]["entityId"], "tara")
        registry = json.loads(gateway.VIDEO_ASSET_REGISTRY_FILE.read_text(encoding="utf-8"))
        stored = registry["assets"][0]["storedFilename"]
        self.assertTrue((gateway.VIDEO_ASSET_DIR / "presenter" / "tara" / stored).is_file())

    def test_newsroom_item_scores_and_deduplicates_sources(self) -> None:
        published_at = (gateway.dt.datetime.now(gateway.dt.timezone.utc) - gateway.dt.timedelta(minutes=30)).strftime("%a, %d %b %Y %H:%M:%S +0000")
        first = gateway.news_seeker_snapshot({
            "category": "national", "sourceId": "irna", "scope": "national",
            "items": [{"title": "خبر فوری آزمایشی دربارهٔ حمل‌ونقل", "summary": "جزئیات تأییدشده", "url": "https://www.irna.ir/a", "publishedAt": published_at}],
        })
        second = gateway.news_seeker_snapshot({
            "category": "national", "sourceId": "isna", "scope": "national",
            "items": [{"title": "خبر فوری آزمایشی دربارهٔ حمل‌ونقل", "summary": "منبع دوم", "url": "https://www.isna.ir/b", "publishedAt": published_at}],
        })
        gateway.news_seeker_save([second, first])
        workspace = gateway.list_news_seeker_snapshots()
        self.assertEqual(len(workspace["items"]), 1)
        item = workspace["items"][0]
        self.assertEqual(item["source"], "ایسنا")
        self.assertGreaterEqual(item["priorityScore"], 1)
        self.assertEqual(len(item["related"]), 1)
        self.assertTrue(any(source["id"] == "irna" for source in workspace["sources"]))

    def test_newsroom_rejects_archive_and_stale_source_results(self) -> None:
        fresh = (gateway.dt.datetime.now(gateway.dt.timezone.utc) - gateway.dt.timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")
        self.assertFalse(gateway.newsroom_valid_source_item({"sourceId": "fararu", "title": "آرشیو - فرارو", "publishedAt": fresh}))
        self.assertFalse(gateway.newsroom_valid_source_item({"sourceId": "ham_mihan", "title": "- هم\u200cمیهن", "publishedAt": fresh}))
        self.assertFalse(gateway.newsroom_valid_source_item({"sourceId": "irna", "title": "Iran news landing page", "publishedAt": fresh}))
        self.assertTrue(gateway.newsroom_valid_source_item({"sourceId": "irna", "title": "تصویب طرح تازه برای توسعه حمل‌ونقل عمومی", "publishedAt": fresh}))

    def test_instagram_dm_limit_is_enforced_in_utf8_bytes(self) -> None:
        self.assertEqual(gateway.engagement_instagram_text_bytes("سلام"), len("سلام".encode("utf-8")))
        with self.assertRaises(gateway.ClientError):
            gateway.engagement_require_instagram_text_limit("س" * 501)

    def test_shared_tag_catalog_migrates_legacy_threads_once(self) -> None:
        records = [{"tags": ["مشتری ویژه", "نیازمند پیگیری"]}, {"tags": ["مشتری ویژه"]}]
        self.assertEqual(gateway.engagement_tag_catalog(records), ["مشتری ویژه", "نیازمند پیگیری"])
        gateway.engagement_save_tag_catalog(["لید", "مشتری ویژه"])
        self.assertEqual(gateway.engagement_tag_catalog(records), ["لید", "مشتری ویژه"])

    def test_postback_matches_a_direct_message_rule(self) -> None:
        rule = {"enabled": True, "accountIds": ["connection:account"], "eventTypes": ["messaging"], "match": {"mode": "equals", "terms": ["قیمت"]}}
        item = {"accountId": "other-connection:account", "eventType": "messaging_postbacks", "text": "قیمت"}
        self.assertTrue(gateway.engagement_rule_matches(rule, item))

    def test_comment_action_keeps_matching_comments_when_event_type_was_legacy_dm(self) -> None:
        rule = {
            "enabled": True,
            "accountIds": ["connection:account"],
            "eventTypes": ["messaging"],
            "match": {"mode": "contains", "terms": ["چناران"]},
            "actions": [{"mode": "comment_reply", "text": "پاسخ عمومی", "dmText": "پیام خصوصی"}],
        }
        item = {"accountId": "other-connection:account", "eventType": "comment", "text": "خبر چناران"}
        self.assertTrue(gateway.engagement_rule_matches(rule, item))

    def test_showcase_payload_keeps_every_card_and_ignores_an_unfinished_link(self) -> None:
        cards = [
            {
                "cardId": "first", "title": "کارت اول", "subtitle": "توضیح اول",
                "image": {"attachmentId": "rule-00000000-0000-4000-8000-000000000001", "storedFilename": "media-0000000000000001.jpg", "mimeType": "image/jpeg"},
                "buttons": [{"type": "web_url", "title": "لینک ناتمام", "url": ""}],
            },
            {
                "cardId": "second", "title": "کارت دوم", "subtitle": "توضیح دوم",
                "image": {"attachmentId": "rule-00000000-0000-4000-8000-000000000002", "storedFilename": "media-0000000000000002.png", "mimeType": "image/png"},
                "buttons": [{"type": "postback", "title": "انتخاب", "payload": "SECOND"}],
            },
        ]
        for card in cards:
            image = card["image"]
            target = gateway.engagement_media_cache_path(image["attachmentId"], image["storedFilename"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"image")
        with mock.patch.object(gateway, "signed_engagement_media_url", side_effect=lambda event, filename, ttl: f"https://media.example/{event}/{filename}"):
            elements = gateway.engagement_showcase_elements(cards)
        self.assertEqual([element["title"] for element in elements], ["کارت اول", "کارت دوم"])
        self.assertEqual(elements[0]["buttons"], [])
        self.assertNotIn("default_action", elements[0])
        self.assertEqual(elements[1]["buttons"][0]["payload"], "SECOND")

    def test_web_session_keeps_three_newest_devices_for_one_user(self) -> None:
        tokens = [gateway.create_web_session("42")[0] for _ in range(4)]

        sessions = gateway._load_json_list(gateway.WEB_SESSIONS_FILE)

        self.assertEqual(len(sessions), 3)
        hashes = {item["tokenHash"] for item in sessions}
        self.assertNotIn(gateway.hashlib.sha256(tokens[0].encode()).hexdigest(), hashes)
        self.assertTrue(all(gateway.hashlib.sha256(token.encode()).hexdigest() in hashes for token in tokens[1:]))

    def test_phone_otp_login_accepts_registered_work_phone(self) -> None:
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "version": 1,
            "users": {"42": {"status": "active", "username": "editor", "workPhone": "09121234567"}},
        })
        environ = {"REMOTE_ADDR": "127.0.0.1"}
        with (
            mock.patch.object(gateway, "club_internal_admin_request", return_value={"sent": True}),
            mock.patch.object(gateway.secrets, "randbelow", return_value=123456),
        ):
            result = gateway.web_request_otp(FakeForm({"phone": "۰۹۱۲۱۲۳۴۵۶۷"}), environ)
        self.assertTrue(result["sent"])

        user, _cookie = gateway.web_login_otp(FakeForm({"phone": "+989121234567", "code": "123456"}), environ)

        self.assertEqual(user["id"], "42")
        self.assertEqual(user["auth"], "sms")

    def test_active_admin_can_list_users_without_receiving_access_management_rights(self) -> None:
        previous_access_file = gateway.ACCESS_FILE
        gateway.ACCESS_FILE = self.data_dir / "access.json"
        self.addCleanup(setattr, gateway, "ACCESS_FILE", previous_access_file)
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "version": 1,
            "users": {
                gateway.OWNER_ID: {"status": "active"},
                "987654321": {"status": "active"},
            },
        })
        active_admin = {"id": "987654321"}

        view = gateway.update_access(FakeForm({"action": "list"}), active_admin)

        self.assertEqual({item["chatId"] for item in view["users"]}, {gateway.OWNER_ID, "987654321"})
        with self.assertRaises(gateway.ClientError):
            gateway.update_access(FakeForm({"action": "add", "chatId": "123456789"}), active_admin)

    def test_sticker_is_rejected_before_queueing_when_global_engine_cannot_return_alpha(self) -> None:
        request = self.studio_request({})
        request["format"] = {"family": "non_news", "template": "sticker", "canvas": "sticker_1024x1024"}
        request["content"] = {"stickerKind": "news", "stickerText": "خبر فوری", "stickerSubtext": ""}
        with mock.patch.object(gateway, "image_model_settings", return_value={"defaultModel": "gemini-3.1-flash-image"}):
            with self.assertRaisesRegex(gateway.ClientError, "GPT Image 2"):
                gateway.validate_request(request)

    def test_sticker_captures_gpt_image_2_and_its_square_canvas(self) -> None:
        request = self.studio_request({})
        request["format"] = {"family": "non_news", "template": "sticker", "canvas": "sticker_1024x1024"}
        request["content"] = {"stickerKind": "promotion", "stickerText": "پیشنهاد ویژه", "stickerSubtext": ""}
        with mock.patch.object(gateway, "image_model_settings", return_value={"defaultModel": "gpt-image-2"}):
            accepted = gateway.validate_request(request)
        self.assertEqual(accepted["image"]["engine"], "gpt-image-2")
        self.assertEqual(accepted["format"]["canvas"], "sticker_1024x1024")

    def test_video_title_sticker_mode_is_accepted(self) -> None:
        request = self.studio_request({})
        request["format"] = {"family": "non_news", "template": "sticker", "canvas": "sticker_1024x1024"}
        request["content"] = {"stickerKind": "video_title", "stickerText": "مهم‌ترین خبر امروز", "stickerSubtext": "کلام تازه"}
        with mock.patch.object(gateway, "image_model_settings", return_value={"defaultModel": "gpt-image-2.5-flare"}):
            accepted = gateway.validate_request(request)
        self.assertEqual(accepted["content"]["stickerKind"], "video_title")

    def test_market_caption_preview_uses_the_exact_form_values(self) -> None:
        request = self.studio_request({})
        request["format"] = {
            "family": "fixed",
            "template": "market",
            "canvas": "story_1080x1920",
        }
        request["content"] = {
            "marketWeekday": "دوشنبه",
            "marketPersianDate": "۱ مهر ۱۴۰۵",
            "marketTime": "۱۰:۴۵",
            "marketUsdPrice": "۱۰۱٬۲۵۰",
            "marketEurPrice": "۱۱۸٬۹۰۰",
            "marketCoinPrice": "۱۱۲٬۰۰۰٬۰۰۰",
            "marketGold18Price": "۱۰٬۷۵۰٬۰۰۰",
            "marketBitcoinPrice": "۱۱۴٬۵۰۰",
            "marketSource": "API بازار",
            "publicationCaption": "کپشن قدیمی",
        }
        with mock.patch.object(gateway, "image_model_settings", return_value={"defaultModel": "gemini-3.1-flash-image"}):
            result = gateway.design_caption_preview(
                FakeForm({"request": json.dumps(request, ensure_ascii=False)}),
                {"id": gateway.OWNER_ID},
            )
        self.assertIn("۱۰۱٬۲۵۰", result["caption"])
        self.assertIn("API بازار", result["caption"])
        self.assertNotIn("کپشن قدیمی", result["caption"])

    def test_saved_caption_is_kept_for_fast_publish_after_editing(self) -> None:
        package = gateway.design_publication_package({
            "request": {
                "brand": "kalametaze",
                "format": {"template": "sport"},
                "content": {
                    "title": "ورزش امروز",
                    "publicationCaption": "کپشن ویرایش‌شدهٔ مدیر",
                },
            },
        })
        self.assertEqual(package["caption"], "کپشن ویرایش‌شدهٔ مدیر")
        self.assertEqual(package["article"]["body"], "کپشن ویرایش‌شدهٔ مدیر")

    def test_request_keeps_one_off_image_engine_and_economical_quality(self) -> None:
        request = self.studio_request({})
        request["format"] = {"family": "news", "template": "news_story", "canvas": "story_1080x1920"}
        request["content"] = {"title": "تیتر آزمایشی"}
        request["image"].update({"engine": "gpt-image-2", "quality": "medium"})
        with mock.patch.object(gateway, "image_model_settings", return_value={"defaultModel": "gemini-3.1-flash-image"}):
            accepted = gateway.validate_request(request)
        self.assertEqual(accepted["image"]["engine"], "gpt-image-2")
        self.assertEqual(accepted["image"]["quality"], "medium")

    def test_sport_tool_returns_persian_curated_event_choices(self) -> None:
        league = {"leagues": [{"strCurrentSeason": "2026-2027", "strBadge": "league.png"}]}
        events = {"events": [{
            "idEvent": "1", "strHomeTeam": "Esteghlal", "strAwayTeam": "Persepolis",
            "dateEvent": "2026-09-21", "strTime": "16:00:00", "intRound": "8",
            "intHomeScore": "2", "intAwayScore": "1", "strHomeTeamBadge": "home.png", "strAwayTeamBadge": "away.png",
        }]}
        with mock.patch.object(gateway, "fetch_json", side_effect=[league, events]):
            result = gateway.sport_data_tool(FakeForm({"action": "events", "competitionId": "iran_pro", "mode": "result"}))
        self.assertEqual(result["events"][0]["home"], "استقلال")
        self.assertEqual(result["events"][0]["away"], "پرسپولیس")
        self.assertEqual(result["events"][0]["score"], "2 - 1")

    def test_visual_riddle_uses_validated_city_id(self) -> None:
        with mock.patch.object(gateway, "ai_delimited_suggestions", return_value=["ایدهٔ تصویری", "پاسخ"]):
            result = gateway.morning_visual_riddle_value("golbahar")
        self.assertEqual(result["values"]["morningVisualRiddleAnswer"], "پاسخ")

    def test_ai_suggestions_retry_once_when_model_breaks_the_delimiter_contract(self) -> None:
        with mock.patch.object(gateway, "morning_ai_text", side_effect=["خروجی بدون جداکننده", "پرسش|||پاسخ"]) as model:
            result = gateway.ai_delimited_suggestions("یک معما بساز.", "پیشنهاد معما", 2)
        self.assertEqual(result, ["پرسش", "پاسخ"])
        self.assertEqual(model.call_count, 2)

    def test_ai_suggestions_accept_first_complete_set_when_model_adds_an_alternative(self) -> None:
        with mock.patch.object(gateway, "morning_ai_text", return_value="عنوان اول|||متن اول|||عنوان دوم|||متن دوم") as model:
            result = gateway.ai_delimited_suggestions("عنوان و متن بساز.", "پیشنهاد مناسبت", 2)
        self.assertEqual(result, ["عنوان اول", "متن اول"])
        self.assertEqual(model.call_count, 1)

    def test_ai_provider_retries_one_transient_gateway_timeout(self) -> None:
        timeout = urllib.error.HTTPError("https://api.avalai.ir", 504, "timeout", {}, io.BytesIO(b"{}"))
        self.addCleanup(timeout.close)
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": "پیشنهاد سالم"}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        with (
            mock.patch.object(gateway, "AVALAI_API_KEY", "test-key"),
            mock.patch.object(gateway.urllib.request, "urlopen", side_effect=[timeout, response]) as provider,
            mock.patch.object(gateway.time, "sleep"),
        ):
            result = gateway.morning_ai_text("prompt", "پیشنهاد آزمایشی")
        self.assertEqual(result, "پیشنهاد سالم")
        self.assertEqual(provider.call_count, 2)

    def test_story_rule_instruction_is_sent_as_system_message_before_contact_data(self) -> None:
        instruction = gateway.engagement_ai_rule_instruction(
            {'scope': {'kind': 'story'}}, {'text': 'برای نام خیابان بدون نقطه تشکر کن.'})
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {'choices': [{'message': {'content': 'ممنون از مشارکت شما'}}]}, ensure_ascii=False).encode('utf-8')
        with mock.patch.object(gateway, 'text_model_connection', return_value={'model': 'gpt-6.1-terra', 'label': 'تارس'}), mock.patch.object(gateway._AI_PROVIDERS, 'open_text_request', return_value=response) as provider:
            gateway.morning_ai_text('پیام مخاطب: صدر', 'test', 'tars::gpt-6.1-terra', system_instruction=instruction)
        messages = provider.call_args.args[1]['messages']
        self.assertEqual([message['role'] for message in messages], ['system', 'user'])
        self.assertIn('برای نام خیابان بدون نقطه تشکر کن.', messages[0]['content'])
        self.assertIn('استوری مشخصی', messages[0]['content'])
        self.assertEqual(messages[1]['content'], 'پیام مخاطب: صدر')

    def test_non_story_rule_does_not_invent_story_context(self) -> None:
        instruction = gateway.engagement_ai_rule_instruction({'scope': {}}, {'text': 'پاسخ عادی بده.'})
        self.assertNotIn('استوری مشخصی', instruction)
        self.assertIn('پاسخ عادی بده.', instruction)

    def test_disabled_organization_context_never_loads_or_sends_organization_data(self) -> None:
        source = {'text': 'صدر', 'storyContext': 'نام خیابان بدون نقطه', 'senderName': 'PRIVATE_CONTACT', 'tags': ['PRIVATE_TAG']}
        rule = {'useOrganizationContext': False, 'scope': {'kind': 'story'}}
        with (
            mock.patch.object(gateway, 'text_model_connection'),
            mock.patch.object(gateway, 'text_model_settings', return_value={'replyModel': 'tars::gpt-6.1-terra'}),
            mock.patch.object(gateway, 'engagement_config', side_effect=AssertionError('organization config must not load')),
            mock.patch.object(gateway, 'engagement_ai_context', side_effect=AssertionError('knowledge must not load')),
            mock.patch.object(gateway, 'engagement_relevant_references', side_effect=AssertionError('references must not load')),
            mock.patch.object(gateway, 'engagement_tag_inventory', side_effect=AssertionError('tags must not load')),
            mock.patch.object(gateway, 'engagement_active_conversation_items', side_effect=AssertionError('history must not load')),
            mock.patch.object(gateway, 'engagement_apply_ai_tags', side_effect=AssertionError('model tags must not execute')),
            mock.patch.object(gateway, 'morning_ai_text', return_value='ممنون از شما.\n[[TAGS:["PRIVATE_TAG"]]]') as model,
        ):
            reply = gateway.engagement_ai_reply({}, source, rule, {'text': 'تشکر کن.', 'character': 'tara'})
        self.assertNotIn('TAGS', reply)
        self.assertIn('نام خیابان بدون نقطه', model.call_args.args[0])
        self.assertIn('صدر', model.call_args.args[0])
        self.assertIn('تشکر کن.', model.call_args.kwargs['system_instruction'])
        self.assertNotIn('PRIVATE_CONTACT', str(model.call_args))
        self.assertNotIn('PRIVATE_TAG', str(model.call_args))

    def test_rule_context_default_and_editing_active_rule_do_not_replay_messages(self) -> None:
        old = {'ruleId': 'existing', 'name': 'قانون', 'enabled': True, 'accountIds': [], 'eventTypes': ['messaging'],
               'match': {'mode': 'contains', 'text': ''}, 'action': {'mode': 'ai_auto_reply', 'text': 'تشکر کن.'}, 'cooldownSeconds': 0}
        def load(path, default):
            return [old] if path == gateway.ENGAGEMENT_RULES_FILE else []
        with mock.patch.object(gateway, 'engagement_load', side_effect=load), mock.patch.object(gateway, 'engagement_save') as save, mock.patch.object(gateway, 'engagement_tag_catalog', return_value=[]), mock.patch.object(gateway, 'engagement_apply_auto_rules', side_effect=AssertionError('existing messages must not replay')):
            listing = gateway.engagement_rules(FakeForm({'action': 'list'}), {'id': gateway.OWNER_ID})
            self.assertTrue(listing['rules'][0]['useOrganizationContext'])
            save.assert_not_called()
            for setting in (False, True):
                updated = {**old, 'useOrganizationContext': setting}
                result = gateway.engagement_rules(FakeForm({'action': 'save', 'rule': json.dumps(updated)}), {'id': gateway.OWNER_ID})
                self.assertIs(result['rules'][0]['useOrganizationContext'], setting)
            invalid = {**old, 'useOrganizationContext': 'false'}
            with self.assertRaises(gateway.ClientError):
                gateway.engagement_rules(FakeForm({'action': 'save', 'rule': json.dumps(invalid)}), {'id': gateway.OWNER_ID})

    def test_story_ai_reply_passes_the_selected_action_instruction_to_the_model(self) -> None:
        source = {'eventId': 'current', 'accountId': 'page', 'senderId': 'person', 'text': 'صدر'}
        action = {'text': 'برای نام معبر بدون نقطه تشکر کن.', 'character': 'none'}
        with (
            mock.patch.object(gateway, 'text_model_connection'),
            mock.patch.object(gateway, 'text_model_settings', return_value={'replyModel': 'tars::gpt-6.1-terra'}),
            mock.patch.object(gateway, 'engagement_config', return_value={'accounts': []}),
            mock.patch.object(gateway, 'engagement_active_conversation_items', return_value=[]),
            mock.patch.object(gateway, 'engagement_unanswered_message_batch', return_value=[source]),
            mock.patch.object(gateway, 'engagement_relevant_references', return_value=''),
            mock.patch.object(gateway, 'engagement_tag_inventory', return_value=[]),
            mock.patch.object(gateway, 'engagement_ai_context', return_value='دانش عمومی نامرتبط'),
            mock.patch.object(gateway, 'morning_ai_text', return_value='از همراهی شما ممنونیم.') as model,
        ):
            gateway.engagement_ai_reply({}, source, {'scope': {'kind': 'story'}}, action)
        self.assertIn(action['text'], model.call_args.kwargs['system_instruction'])
        self.assertIn('استوری مشخصی', model.call_args.kwargs['system_instruction'])

    def test_concurrent_json_writes_remain_valid_and_leave_no_shared_temp_file(self) -> None:
        target = self.data_dir / "state.json"
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda index: gateway.write_json_atomic(target, {"index": index, "text": "فارسی"}), range(40)))
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertIn(payload["index"], range(40))
        self.assertEqual(payload["text"], "فارسی")
        self.assertEqual(list(self.data_dir.glob(".state.json.*.tmp")), [])

    def test_corrupt_news_snapshot_is_contained_instead_of_becoming_http_503(self) -> None:
        gateway.NEWS_SEEKER_DIR.mkdir(parents=True)
        gateway.NEWS_SEEKER_SNAPSHOTS_FILE.write_bytes(b"[\xff]")
        self.assertEqual(gateway.news_seeker_load(), [])

    def test_studio_blank_space_uses_only_text_dimensions_not_raw_copy(self) -> None:
        secret_copy = "این عنوان هنوز نباید روی تصویر نوشته شود"
        request = gateway.validate_request(self.studio_request({
            "presenterIds": ["tara"],
            "locationId": "studio_main",
            "textMode": "blank",
            "text": secret_copy,
            "copySpacePlacement": "left",
            "expressions": {"tara": "مطمئن"},
        }))
        prompt = "\n".join(gateway.studio_image_prompt_sections(request["format"]["studio"]))
        self.assertNotIn(secret_copy, prompt)
        self.assertIn("سمت چپ تصویر", prompt)
        self.assertIn("۸ واژه", prompt)
        self.assertIn("هیچ متن", prompt)

    def test_studio_designed_text_and_character_direction_are_explicit(self) -> None:
        request = gateway.validate_request(self.studio_request({
            "presenterIds": ["kamran", "tara"],
            "locationId": "newsroom",
            "textMode": "designed",
            "text": "روایت تازه از شهر",
            "expressions": {"tara": "لبخند ملایم"},
            "characterInstructions": {"tara": "با دست چپ به عنوان اشاره کند"},
        }))
        prompt = "\n".join(gateway.studio_image_prompt_sections(request["format"]["studio"]))
        self.assertIn("«روایت تازه از شهر»", prompt)
        self.assertIn("قهرمان تایپوگرافیک", prompt)
        self.assertIn("کارگردانی اختصاصی این کاراکتر: با دست چپ به عنوان اشاره کند", prompt)

    def test_studio_prompt_uses_tighter_environmental_framing_and_forbids_cutout(self) -> None:
        request = gateway.validate_request(self.studio_request({
            "presenterIds": ["tara"],
            "locationId": "studio_2",
            "textMode": "monitor",
            "monitorText": "",
            "expressions": {},
        }))
        prompt = "\n".join(gateway.studio_image_prompt_sections(request["format"]["studio"]))
        self.assertIn("از کمر یا حداکثر میانهٔ ران به بالا", prompt)
        self.assertIn("۱۶ تا ۲۴ درصد", prompt)
        self.assertIn("cutout", prompt)
        self.assertIn("هم‌پوشانی طبیعی با مبلمان", prompt)

    def test_location_profile_guides_mise_en_scene_without_forcing_a_desk_or_reference_camera(self) -> None:
        location = {
            "assetId": "00000000-0000-4000-8000-000000000031",
            "kind": "location",
            "entityId": "studio_2",
            "profile": {"role": "single_presenter", "framing": "medium", "placement": "behind_desk", "foregroundOccluder": "desk"},
        }
        presenter = {
            "assetId": "00000000-0000-4000-8000-000000000032",
            "kind": "presenter",
            "entityId": "tara",
            "profile": {"role": "portrait", "framing": "close"},
        }
        profile = gateway.video_asset_profile(location)
        self.assertEqual(profile["placement"], "behind_desk")
        self.assertEqual(profile["foregroundOccluder"], "desk")
        request = self.studio_request({"presenterIds": ["tara"], "locationId": "studio_2"})
        with mock.patch.object(gateway, "selected_studio_image_reference_assets", return_value=[presenter, location]):
            contract = gateway.studio_image_reference_contract(request)
        self.assertIn("مرجع اصلیِ هویت محیط", contract)
        self.assertIn("فقط هویت چهره", contract)
        self.assertIn("میز فقط یک امکانِ محیطی است", contract)
        self.assertIn("دوربین، زاویه، میزانس یا ترکیب‌بندی اجباری", contract)
        self.assertNotIn("میز عنصر جلویی قطعی", contract)
        self.assertNotIn("استقرار: پشت میز", contract)

    def test_studio_prompt_uses_environment_as_evidence_and_requires_natural_full_frame_bokeh(self) -> None:
        request = self.studio_request({
            "presenterIds": ["tara"],
            "locationId": "newsroom",
            "location": {"mode": "exact_reference", "id": "newsroom"},
            "textMode": "monitor",
            "monitorText": "",
        })
        prompt = "\n".join(gateway.studio_image_prompt_sections(request["format"]["studio"]))
        self.assertIn("خودِ عکس، پلان یا قاب نهایی نیست", prompt)
        self.assertIn("مجری را خودکار پشت میز حبس نکن", prompt)
        self.assertIn("دوربین فول‌فریم", prompt)
        self.assertIn("f/1.8 تا f/2.8", prompt)
        self.assertIn("bokeh واقعی", prompt)

    def test_news_templates_delegate_geometry_to_active_render_module(self) -> None:
        story = gateway.DEFAULT_TEMPLATE_PROMPTS["news_story"]
        post = gateway.DEFAULT_TEMPLATE_PROMPTS["news_post"]
        for brief in (story, post):
            self.assertNotIn("y_min", brief)
            self.assertIn("ماژول هندسی", brief)
            self.assertIn("شیشه", brief)
        self.assertIn("همهٔ اسلایدهای کاروسل", post)

    def test_channel_caption_keeps_one_intentional_blank_line_without_tripling_it(self) -> None:
        rich_text = "<p>خط اول</p><p><br></p><p>خط دوم</p>"
        self.assertEqual(gateway.channel_rich_text(rich_text), "خط اول\n\nخط دوم")

    def test_ambiguous_album_gateway_error_never_triggers_per_file_fallback(self) -> None:
        error = urllib.error.HTTPError("https://n8n.example/album", 500, "upstream", {}, io.BytesIO(b""))
        self.addCleanup(error.close)
        self.assertTrue(gateway.publication_delivery_is_ambiguous(error))
        self.assertTrue(gateway.publication_delivery_is_ambiguous(TimeoutError("timed out")))
        definite = urllib.error.HTTPError("https://n8n.example/album", 400, "bad request", {}, io.BytesIO(b""))
        self.addCleanup(definite.close)
        self.assertFalse(gateway.publication_delivery_is_ambiguous(definite))

    def test_studio_monitor_images_and_title_space_are_independent(self) -> None:
        request = gateway.validate_request(self.studio_request({
            "presenterIds": ["tara"],
            "locationId": "newsroom",
            "textMode": "designed",
            "text": "روایت امروز",
            "monitor": {"mode": "images", "imageMode": "preserve", "imageCount": 2, "brief": "گزارش افتتاح پروژه"},
            "titleSpace": {"enabled": True, "placement": "right", "textHint": "عنوان دو خطی"},
        }))
        studio = request["format"]["studio"]
        prompt = "\n".join(gateway.studio_image_prompt_sections(studio))
        self.assertEqual(studio["monitor"]["imageMode"], "preserve")
        self.assertTrue(studio["titleSpace"]["enabled"])
        self.assertIn("محتوای پیکسلی کاملاً وفادار", prompt)
        self.assertIn("گزارش افتتاح پروژه", prompt)
        self.assertIn("سمت راست تصویر", prompt)
        self.assertIn("قهرمان تایپوگرافیک", prompt)
        self.assertIn("هیچ نمایشگر، تلویزیون، مانیتور", prompt)
        self.assertIn("به باکس، کارت، مستطیل، پنل", prompt)

    def test_monitor_upload_is_stored_with_distinct_role(self) -> None:
        upload = UploadWhoseTruthValueIsInvalid()
        upload.name = "monitorImages"
        upload.filename = "خبر-مانیتور.png"
        form = FakeForm({}, [upload])
        with mock.patch.object(gateway, "sync_media_to_s3", return_value=""):
            result = gateway.save_uploads(form, "00000000-0000-4000-8000-000000000099")
        self.assertEqual(result[0]["role"], "monitor_reference")
        self.assertEqual(result[0]["originalFilename"], "خبر-مانیتور.png")

    def test_legacy_studio_monitor_text_is_normalised(self) -> None:
        request = gateway.validate_request(self.studio_request({
            "presenterIds": ["kamran"],
            "locationId": "newsroom",
            "monitorText": "کلام تازه",
            "expressions": {},
        }))
        studio = request["format"]["studio"]
        self.assertEqual(studio["textMode"], "monitor")
        self.assertEqual(studio["text"], "کلام تازه")
        self.assertEqual(studio["monitorText"], "کلام تازه")

    def test_studio_rejects_unknown_presenters(self) -> None:
        with self.assertRaises(gateway.ClientError):
            gateway.validate_request(self.studio_request({
                "presenterIds": ["unknown-person"],
                "locationId": "newsroom",
            }))

    def _seed_engagement_account(self) -> dict:
        config = {
            "version": 2,
            "connections": [{"connectionId": "conn-1", "name": "Box", "baseUrl": "https://api.sendbox.chat/api/v1", "apiKey": "secret-key-123456", "active": True}],
            "accounts": [{"id": "conn-1:acc-1", "remoteAccountId": "acc-1", "connectionId": "conn-1", "username": "kalametaze", "active": True}],
            "club": {"enabled": False, "mode": "approval"},
            "showcases": [],
        }
        gateway.engagement_save(gateway.ENGAGEMENT_CONFIG_FILE, config)
        return config

    def test_post_scoped_comment_reply_follow_gate_recheck_and_delivery(self) -> None:
        config = self._seed_engagement_account()
        img_id = "rule-00000000-0000-4000-8000-000000000010"
        img_file = "media-0000000000000010.jpg"
        target = gateway.engagement_media_cache_path(img_id, img_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"img")
        card_img_id = "rule-00000000-0000-4000-8000-000000000011"
        card_img_file = "media-0000000000000011.png"
        card_target = gateway.engagement_media_cache_path(card_img_id, card_img_file)
        card_target.parent.mkdir(parents=True, exist_ok=True)
        card_target.write_bytes(b"card")

        rule_payload = {
            "ruleId": "rule-comment-funnel",
            "name": "قانون کامنت پست با شرط فالو",
            "enabled": True,
            "accountIds": ["conn-1:acc-1"],
            "eventTypes": ["comment"],
            "scope": {"kind": "post", "accountId": "conn-1:acc-1", "mediaId": "post-99"},
            "match": {"mode": "contains", "terms": ["ارسال"]},
            "actions": [
                {"mode": "comment_reply", "text": "دایرکت رو چک کنید 🌹", "dmText": "", "likeComment": True},
                {"mode": "follow_gate", "text": ""},
                {"mode": "auto_reply", "text": "این هم فایل اصلی شما", "attachments": [{"attachmentId": img_id, "filename": "guide.jpg", "storedFilename": img_file, "mimeType": "image/jpeg"}]},
                {"mode": "showcase", "text": "", "showcaseCards": [{"cardId": "c1", "title": "محصول یک", "subtitle": "توضیح", "image": {"attachmentId": card_img_id, "filename": "c.png", "storedFilename": card_img_file, "mimeType": "image/png"}, "buttons": []}]},
            ],
            "priority": 10,
            "cooldownSeconds": 0,
        }
        saved = gateway.engagement_rules(FakeForm({"action": "save", "rule": json.dumps(rule_payload)}), {"id": gateway.OWNER_ID})
        rule = saved["rules"][0]
        self.assertEqual(rule["scope"], {"kind": "post", "accountId": "conn-1:acc-1", "mediaId": "post-99"})
        self.assertEqual(rule["actions"][1]["text"], gateway.DEFAULT_FOLLOW_GATE_PROMPT)
        self.assertEqual(rule["actions"][1]["followButtonTitle"], gateway.DEFAULT_FOLLOW_GATE_BUTTON)

        other_post_comment = {"eventType": "comment", "accountId": "conn-1:acc-1", "mediaId": "post-other", "text": "ارسال"}
        self.assertFalse(gateway.engagement_rule_matches(rule, other_post_comment))

        comment_source = {
            "eventId": "ev-comment-1",
            "accountId": "conn-1:acc-1",
            "eventType": "comment",
            "senderId": "user-1",
            "senderUsername": "ali",
            "mediaId": "post-99",
            "text": "لطفاً ارسال کنید",
            "receivedAt": int(gateway.time.time()),
            "status": "new",
            "raw": {"data": {"id": "cm-777", "media": {"id": "post-99"}, "from": {"id": "user-1"}}},
        }
        records = {"ev-comment-1": comment_source}
        calls: list[tuple[str, dict]] = []

        def fake_box(path: str, method: str = "GET", payload: dict | None = None, connection: dict | None = None) -> dict:
            calls.append((path, dict(payload or {})))
            return {"success": True}

        with (
            mock.patch.object(gateway, "engagement_box_request", side_effect=fake_box),
            mock.patch.object(gateway, "engagement_schedule_follow_gate_timeout"),
            mock.patch.object(gateway, "signed_engagement_media_url", side_effect=lambda eid, fn, ttl: f"https://media.example/{eid}/{fn}"),
        ):
            gateway.engagement_apply_auto_rules(records, comment_source, config)
            self.assertEqual([c[0] for c in calls], ["/service/actions/reply_comment", "/service/actions/follow_status"])
            self.assertEqual(calls[0][1]["message"], "دایرکت رو چک کنید 🌹")
            self.assertEqual(calls[1][1]["customer_id"], "user-1")

            # Follow status returns not_following -> sends private_reply with Follow button.
            calls.clear()
            gateway.engagement_set_follow_status("conn-1:acc-1", "user-1", "not_following")
            gateway.engagement_resolve_follow_gates_on_status("conn-1:acc-1", "user-1", "not_following", config, records=records)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "/service/actions/private_reply")
            self.assertEqual(calls[0][1]["comment_id"], "cm-777")
            self.assertEqual(calls[0][1]["message"], gateway.DEFAULT_FOLLOW_GATE_PROMPT)
            follow_btn = calls[0][1]["buttons"][0]
            self.assertEqual(follow_btn["title"], gateway.DEFAULT_FOLLOW_GATE_BUTTON)
            self.assertTrue(follow_btn["payload"].startswith(gateway.ENGAGEMENT_FOLLOW_CHECK_PREFIX))

            # User taps "فالو دارم ✅", but still not following -> fail text + recheck button via send_message.
            calls.clear()
            postback_1 = {
                "eventId": "ev-pb-1",
                "accountId": "conn-1:acc-1",
                "eventType": "messaging_postbacks",
                "senderId": "user-1",
                "buttonPayload": follow_btn["payload"],
                "receivedAt": int(gateway.time.time()),
                "status": "new",
            }
            self.assertTrue(gateway.engagement_handle_gate_postback(records, postback_1, config))
            self.assertEqual([c[0] for c in calls], ["/service/actions/follow_status"])
            calls.clear()
            gateway.engagement_resolve_follow_gates_on_status("conn-1:acc-1", "user-1", "not_following", config, records=records)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "/service/actions/send_message")
            self.assertEqual(calls[0][1]["message"], gateway.DEFAULT_FOLLOW_GATE_FAIL_TEXT)
            recheck_btn = calls[0][1]["buttons"][0]
            self.assertEqual(recheck_btn["title"], gateway.DEFAULT_FOLLOW_GATE_RECHECK_BUTTON)

            # User taps "بررسی مجدد 🔄" after following -> remaining DM + image + showcase are sent.
            calls.clear()
            postback_2 = {
                "eventId": "ev-pb-2",
                "accountId": "conn-1:acc-1",
                "eventType": "messaging_postbacks",
                "senderId": "user-1",
                "buttonPayload": recheck_btn["payload"],
                "receivedAt": int(gateway.time.time()),
                "status": "new",
            }
            self.assertTrue(gateway.engagement_handle_gate_postback(records, postback_2, config))
            calls.clear()
            gateway.engagement_resolve_follow_gates_on_status("conn-1:acc-1", "user-1", "following", config, records=records)
            self.assertEqual([c[0] for c in calls], [
                "/service/actions/send_message",
                "/service/actions/send_image",
                "/service/actions/send_generic_template",
            ])
            self.assertEqual(calls[0][1]["message"], "این هم فایل اصلی شما")
            self.assertEqual(len(calls[1][1]["images"]), 1)
            self.assertEqual(calls[2][1]["elements"][0]["title"], "محصول یک")
            self.assertEqual(gateway.engagement_load_follow_gates(), [])

    def test_follow_gate_skips_prompt_when_user_already_follows(self) -> None:
        config = self._seed_engagement_account()
        gateway.engagement_set_follow_status("conn-1:acc-1", "user-2", "following")
        rule = {
            "ruleId": "rule-skip-follow",
            "name": "شرط فالو هوشمند",
            "enabled": True,
            "accountIds": ["conn-1:acc-1"],
            "eventTypes": ["comment"],
            "match": {"mode": "contains", "terms": []},
            "actions": [
                {"mode": "comment_reply", "text": "ارسال شد", "dmText": "", "likeComment": False},
                {"mode": "follow_gate", "text": gateway.DEFAULT_FOLLOW_GATE_PROMPT, "followButtonTitle": gateway.DEFAULT_FOLLOW_GATE_BUTTON},
                {"mode": "auto_reply", "text": "سلام! این محتوای کامل است."},
            ],
            "priority": 10,
            "cooldownSeconds": 0,
        }
        gateway.engagement_save(gateway.ENGAGEMENT_RULES_FILE, [rule])
        comment_source = {
            "eventId": "ev-comment-2",
            "accountId": "conn-1:acc-1",
            "eventType": "comment",
            "senderId": "user-2",
            "mediaId": "post-1",
            "text": "لینک",
            "receivedAt": int(gateway.time.time()),
            "status": "new",
            "raw": {"data": {"id": "cm-888", "media": {"id": "post-1"}, "from": {"id": "user-2"}}},
        }
        records = {"ev-comment-2": comment_source}
        calls: list[tuple[str, dict]] = []
        with mock.patch.object(gateway, "engagement_box_request", side_effect=lambda p, m="GET", payload=None, c=None: calls.append((p, dict(payload or {}))) or {"success": True}):
            gateway.engagement_apply_auto_rules(records, comment_source, config)
        self.assertEqual([c[0] for c in calls], ["/service/actions/reply_comment", "/service/actions/private_reply"])
        self.assertEqual(calls[0][1]["message"], "ارسال شد")
        self.assertEqual(calls[1][1]["message"], "سلام! این محتوای کامل است.")
        self.assertEqual(gateway.engagement_load_follow_gates(), [])

    def test_owner_can_grant_and_revoke_delegated_admin_role(self) -> None:
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "users": {
                "111222333": {"status": "active"},
                "444555666": {"status": "pending"},
            }
        })
        member_req = {"id": "111222333"}
        owner_req = {"id": gateway.OWNER_ID}

        self.assertEqual(gateway.access_role("111222333"), "member")
        with self.assertRaises(gateway.ClientError):
            gateway.manage_prompts(FakeForm({"action": "list"}), member_req)
        with self.assertRaises(gateway.ClientError):
            gateway.manage_image_model_settings(FakeForm({"action": "get"}), member_req)
        with self.assertRaises(gateway.ClientError):
            gateway.update_access(FakeForm({"action": "set_role", "chatId": "111222333", "role": "admin"}), member_req)
        with self.assertRaises(gateway.ClientError):
            gateway.update_access(FakeForm({"action": "set_role", "chatId": "444555666", "role": "admin"}), owner_req)

        with mock.patch.object(gateway, "send_bot_message"):
            promoted = gateway.update_access(
                FakeForm({"action": "set_role", "chatId": "111222333", "role": "admin"}),
                owner_req,
            )
        self.assertEqual(gateway.access_role("111222333"), "admin")
        user_row = next(u for u in promoted["users"] if u["chatId"] == "111222333")
        self.assertEqual(user_row["role"], "admin")

        with mock.patch.object(gateway, "send_bot_message"):
            gateway.update_access(
                FakeForm({"action": "set_role", "chatId": "111222333", "role": "member"}),
                owner_req,
            )
        self.assertEqual(gateway.access_role("111222333"), "member")

    def test_delegated_admin_permissions_and_owner_boundaries(self) -> None:
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "users": {
                "111222333": {"status": "active", "role": "admin"},
                "222333444": {"status": "active", "role": "admin"},
                "333444555": {"status": "pending"},
            }
        })
        admin_req = {"id": "111222333"}
        owner_req = {"id": gateway.OWNER_ID}

        # Delegated admin can inspect image models and prompts, and approve a regular user.
        models = gateway.manage_image_model_settings(FakeForm({"action": "get"}), admin_req)
        self.assertIn("defaultModel", models)
        prompts = gateway.manage_prompts(FakeForm({"action": "list"}), admin_req)
        self.assertIn("prompts", prompts)
        with mock.patch.object(gateway, "send_bot_message"):
            approved = gateway.update_access(
                FakeForm({"action": "approve", "chatId": "333444555"}),
                admin_req,
            )
        self.assertEqual(
            next(u for u in approved["users"] if u["chatId"] == "333444555")["status"],
            "active",
        )

        # Delegated admin cannot modify owner/admin roles, web accounts for admins/owner, AI provider keys, or BoxAPI credentials.
        for form in (
            FakeForm({"action": "set_role", "chatId": "333444555", "role": "admin"}),
            FakeForm({"action": "revoke", "chatId": "222333444"}),
            FakeForm({"action": "set_contact", "chatId": gateway.OWNER_ID, "workPhone": "09123456789"}),
        ):
            with self.assertRaises(gateway.ClientError):
                gateway.update_access(form, admin_req)

        with self.assertRaises(gateway.ClientError):
            gateway.update_web_account(
                FakeForm({"action": "provision", "chatId": "222333444", "username": "sec.admin", "password": "password123"}),
                admin_req,
            )
        with self.assertRaises(gateway.ClientError):
            gateway.manage_ai_provider_keys(FakeForm({"action": "provider_keys_list", "provider": "avalai"}), admin_req)
        with self.assertRaises(gateway.ClientError):
            gateway.engagement_accounts(FakeForm({"action": "save-connection", "name": "test", "apiKey": "1234567890123456"}), admin_req)

        # Revoking a delegated admin clears their admin role safely.
        with mock.patch.object(gateway, "send_bot_message"):
            gateway.update_access(FakeForm({"action": "revoke", "chatId": "222333444"}), owner_req)
        self.assertEqual(gateway.access_role("222333444"), "member")

    def test_newsroom_messenger_send_reply_reactions_filters_and_unread_cursors(self) -> None:
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "users": {
                gateway.OWNER_ID: {"status": "owner", "displayName": "سردبیر"},
                "111222333": {"status": "active", "displayName": "نگار", "username": "negar"},
                "222333444": {"status": "active", "displayName": "رامین", "username": "ramin"},
            }
        })
        owner_req = {"id": gateway.OWNER_ID}
        negar_req = {"id": "111222333"}
        ramin_req = {"id": "222333444"}

        class _MediaItem:
            name = "media"
            filename = "photo.jpg"
            type = "image/jpeg"

            def __init__(self, data: bytes) -> None:
                self.file = io.BytesIO(data)

        gateway._NEWSROOM_STORE = None
        gateway._NEWSROOM_STORE_DATA_DIR = None
        with (
            mock.patch.object(gateway, "DATA_DIR", self.data_dir),
            mock.patch.object(gateway, "CONTENT_PROJECT_DIR", self.data_dir / "content-projects"),
            mock.patch.object(gateway, "N8N_SHARED_SECRET", "test-secret-newsroom"),
            mock.patch.object(gateway, "sync_media_to_s3", return_value=""),
            mock.patch.object(gateway, "notify_browser"),
        ):
            sent = gateway.manage_newsroom_messages(
                FakeForm({"action": "send", "title": "خبر فوری", "body": "متن تست تحریریه"}, [_MediaItem(b"jpeg-bytes")]),
                owner_req,
            )
            msg = sent["message"]
            self.assertEqual(msg["senderName"], "سردبیر")
            self.assertEqual(msg["sourceKey"], "manual")
            self.assertEqual(len(msg["attachments"]), 1)
            self.assertIn("/newsroom/media?", msg["attachments"][0]["url"])

            # Sender has 0 unread for own message; Negar has 1 unread.
            self.assertEqual(gateway.manage_newsroom_messages(FakeForm({"action": "unread"}), owner_req)["unreadCount"], 0)
            self.assertEqual(gateway.manage_newsroom_messages(FakeForm({"action": "unread"}), negar_req)["unreadCount"], 1)

            # Negar lists with markRead=true, replies, and reacts.
            listed = gateway.manage_newsroom_messages(FakeForm({"action": "list", "markRead": "true"}), negar_req)
            self.assertEqual(listed["unreadCount"], 0)
            self.assertEqual(len(listed["messages"]), 1)

            reply_res = gateway.manage_newsroom_messages(
                FakeForm({"action": "send", "body": "در حال پیگیری هستم", "replyToId": msg["id"]}),
                negar_req,
            )
            self.assertEqual(reply_res["message"]["replyTo"]["id"], msg["id"])
            self.assertEqual(gateway.manage_newsroom_messages(FakeForm({"action": "unread"}), owner_req)["unreadCount"], 1)

            rx1 = gateway.manage_newsroom_messages(FakeForm({"action": "react", "messageId": msg["id"], "reaction": "urgent"}), negar_req)
            self.assertEqual(rx1["message"]["reactions"]["urgent"]["count"], 1)
            self.assertTrue(rx1["message"]["reactions"]["urgent"]["reactedByMe"])
            rx2 = gateway.manage_newsroom_messages(FakeForm({"action": "react", "messageId": msg["id"], "reaction": "urgent"}), negar_req)
            self.assertEqual(rx2["message"]["reactions"]["urgent"]["count"], 0)

            # Filtering by senderId keeps only Negar's reply.
            filtered = gateway.manage_newsroom_messages(FakeForm({"action": "list", "senderId": "111222333"}), owner_req)
            self.assertEqual(len(filtered["messages"]), 1)
            self.assertEqual(filtered["messages"][0]["id"], reply_res["message"]["id"])

            # Non-author member cannot delete owner's message; owner can delete.
            with self.assertRaises(gateway.ClientError):
                gateway.manage_newsroom_messages(FakeForm({"action": "delete", "messageId": msg["id"]}), ramin_req)
            deleted = gateway.manage_newsroom_messages(FakeForm({"action": "delete", "messageId": msg["id"]}), owner_req)
            self.assertEqual(deleted["deleted"], msg["id"])

    def test_newsroom_bots_owner_only_and_telegram_rubika_ingestion(self) -> None:
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "users": {
                gateway.OWNER_ID: {"status": "owner"},
                "111222333": {"status": "active", "role": "admin"},
            }
        })
        owner_req = {"id": gateway.OWNER_ID}
        admin_req = {"id": "111222333"}
        gateway._NEWSROOM_STORE = None
        gateway._NEWSROOM_STORE_DATA_DIR = None
        with (
            mock.patch.object(gateway, "DATA_DIR", self.data_dir),
            mock.patch.object(gateway, "N8N_SHARED_SECRET", "test-secret-bots"),
            mock.patch.object(gateway, "notify_browser"),
        ):
            with self.assertRaises(gateway.ClientError):
                gateway.manage_newsroom_bots(FakeForm({"action": "list"}), admin_req)
            with self.assertRaises(gateway.ClientError):
                gateway.manage_newsroom_bots(FakeForm({"action": "save", "channel": "telegram", "token": "123456:ABCDEF_SECRET_TOKEN"}), admin_req)

            store = gateway.newsroom_messenger()
            with (
                mock.patch.object(store, "_verify_bot_token", side_effect=[
                    {"username": "kalam_newsroom_bot", "name": "ربات تحریریه"},
                    {"username": "kalam_rubika_bot", "name": "ربات روبیکا"},
                ]),
                mock.patch.object(store, "poll_channel_once", return_value={"ingested": 0, "error": ""}),
            ):
                tg_saved = gateway.manage_newsroom_bots(
                    FakeForm({"action": "save", "channel": "telegram", "token": "123456:ABCDEF_SECRET_TOKEN", "enabled": "true", "allowedChats": "-100999888"}),
                    owner_req,
                )
                self.assertTrue(tg_saved["bot"]["configured"])
                self.assertNotIn("ABCDEF_SECRET_TOKEN", json.dumps(tg_saved))

                rk_saved = gateway.manage_newsroom_bots(
                    FakeForm({"action": "save", "channel": "rubika", "token": "RUBIKA_SECRET_TOKEN_XYZ", "enabled": "true", "allowedChats": "rk-chat-1"}),
                    owner_req,
                )
                self.assertTrue(rk_saved["bot"]["configured"])
                self.assertNotIn("RUBIKA_SECRET_TOKEN_XYZ", json.dumps(rk_saved))

            # Ingest allowed Telegram group message with forward origin, plus reply & duplicate filtering.
            first_tg = store.ingest_telegram_update({
                "update_id": 100,
                "message": {
                    "message_id": 501,
                    "date": 1700000100,
                    "from": {"id": 8801, "is_bot": False, "first_name": "مهدی", "username": "mahdi"},
                    "chat": {"id": -100999888, "type": "supergroup", "title": "تحریریه هوشمند کلام تازه"},
                    "forward_origin": {"type": "channel", "chat": {"title": "کانال استانداری"}},
                    "text": "خبر رسمی افتتاح پروژه",
                },
            }, token="", allowed_chats=["-100999888"])
            self.assertFalse(first_tg["duplicate"])
            self.assertEqual(first_tg["message"]["sourceKey"], "telegram")
            self.assertEqual(first_tg["message"]["forwardOrigin"], "کانال استانداری")

            dup_tg = store.ingest_telegram_update({
                "update_id": 100,
                "message": {
                    "message_id": 501,
                    "date": 1700000100,
                    "from": {"id": 8801, "is_bot": False, "first_name": "مهدی"},
                    "chat": {"id": -100999888, "type": "supergroup", "title": "تحریریه هوشمند کلام تازه"},
                    "text": "خبر رسمی افتتاح پروژه",
                },
            }, token="", allowed_chats=["-100999888"])
            self.assertTrue(dup_tg["duplicate"])

            # Unauthorized Telegram chat ignored.
            self.assertIsNone(store.ingest_telegram_update({
                "message": {
                    "message_id": 502,
                    "from": {"id": 8801, "is_bot": False, "first_name": "غریبه"},
                    "chat": {"id": -100111222, "type": "group", "title": "ناشناس"},
                    "text": "اسپم",
                }
            }, token="", allowed_chats=["-100999888"]))

            # Rubika message ingestion.
            rk_msg = store.ingest_rubika_update({
                "type": "ReceiveMessage",
                "chat_id": "rk-chat-1",
                "chat_title": "گروه خبری روبیکا",
                "new_message": {
                    "message_id": "rk-m-1",
                    "sender_id": "u-900",
                    "sender_name": "حسین از روبیکا",
                    "text": "گزارش مردمی از روبیکا",
                },
            }, token="", allowed_chats=["rk-chat-1"])
            self.assertIsNotNone(rk_msg)
            self.assertEqual(rk_msg["message"]["sourceKey"], "rubika")
            self.assertEqual(rk_msg["message"]["sourceLabel"], "روبیکا · گروه خبری روبیکا")

    def test_user_profile_avatar_and_internal_subject_hooks(self) -> None:
        gateway.write_json_atomic(gateway.ACCESS_FILE, {
            "users": {
                gateway.OWNER_ID: {"status": "owner"},
                "111222333": {"status": "active", "username": "reporter1"},
                "222333444": {"status": "active", "role": "admin", "displayName": "ادمین دیگر"},
            }
        })

        class _AvatarUpload:
            name = "avatar"
            filename = "me.png"

            def __init__(self) -> None:
                self.file = io.BytesIO(b"\x89PNG\r\n\x1a\ntest")

        gateway._NEWSROOM_STORE = None
        gateway._NEWSROOM_STORE_DATA_DIR = None
        with (
            mock.patch.object(gateway, "DATA_DIR", self.data_dir),
            mock.patch.object(gateway, "AVATAR_DIR", self.data_dir / "avatars"),
            mock.patch.object(gateway, "CONTENT_PROJECT_DIR", self.data_dir / "content-projects"),
            mock.patch.object(gateway, "ENGAGEMENT_INBOX_FILE", self.data_dir / "eng-inbox.json"),
            mock.patch.object(gateway, "ENGAGEMENT_CONFIG_FILE", self.data_dir / "eng-cfg.json"),
            mock.patch.object(gateway, "N8N_SHARED_SECRET", "test-secret-profile"),
            mock.patch.object(gateway, "sync_media_to_s3", return_value=""),
            mock.patch.object(gateway, "notify_browser"),
        ):
            # Member updates own name + avatar cleanly.
            updated = gateway.manage_user_profile(
                FakeForm({"action": "update", "displayName": "فاطمه رضایی"}, [_AvatarUpload()]),
                {"id": "111222333"},
            )
            self.assertEqual(updated["profile"]["displayName"], "فاطمه رضایی")
            self.assertIn("/users/avatar?", updated["profile"]["avatarUrl"])

            # Delegated admin cannot hijack another admin's profile.
            with self.assertRaises(gateway.ClientError):
                gateway.manage_user_profile(
                    FakeForm({"action": "update", "chatId": gateway.OWNER_ID, "displayName": "هک"}),
                    {"id": "222333444"},
                )

            # NewsSeeker + Instagram internal hooks auto-post into Newsroom Messenger.
            gateway.create_content_project(FakeForm({
                "project": json.dumps({
                    "brand": "kalametaze",
                    "rawText": "متن خبر از جستجوگر",
                    "saveToSubject": True,
                    "source": {"kind": "news_seeker", "publisher": "ایرنا", "url": "https://irna.ir/1"},
                    "article": {"title": "تیتر جستجوگر", "body": "متن خبر"},
                })
            }), {"id": "111222333"})

            gateway.write_json_atomic(gateway.ENGAGEMENT_CONFIG_FILE, {"accounts": [{"id": "conn1:acc1", "username": "kalametaze"}]})
            gateway.write_json_atomic(gateway.ENGAGEMENT_INBOX_FILE, [{
                "eventId": "ev-dm-1",
                "accountId": "conn1:acc1",
                "eventType": "messaging",
                "senderId": "ig-u-1",
                "senderUsername": "citizen_user",
                "text": "یک گزارش مردمی داریم",
                "receivedAt": 1700000200,
                "status": "new",
            }])
            gateway.archive_engagement_content(FakeForm({"eventId": "ev-dm-1", "category": "citizen"}), {"id": "111222333"})

            listed = gateway.manage_newsroom_messages(FakeForm({"action": "list"}), {"id": gateway.OWNER_ID})
            sources = {m["sourceKey"]: m for m in listed["messages"]}
            self.assertIn("news_seeker", sources)
            self.assertIn("instagram_dm", sources)
            self.assertIn("@kalametaze", sources["instagram_dm"]["sourceLabel"])
            self.assertEqual(sources["news_seeker"]["senderName"], "فاطمه رضایی")


if __name__ == "__main__":
    unittest.main()
