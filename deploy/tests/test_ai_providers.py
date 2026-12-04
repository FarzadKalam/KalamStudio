from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('studio_ai_providers', Path(__file__).resolve().parents[1] / 'kalam-ai-providers.py')
providers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(providers)


class AiProviderTests(unittest.TestCase):
    def test_same_upstream_model_keeps_two_independent_routes(self):
        catalog = providers.extend_text_catalog({'gpt-6-luna': {'id': 'gpt-6-luna', 'label': 'Luna'}})
        avalai = providers.resolve_text_connection('gpt-6-luna', catalog, 'test-avalai-key', 'test-tars-key')
        tars = providers.resolve_text_connection('tars::gpt-6-luna', catalog, 'test-avalai-key', 'test-tars-key')
        self.assertEqual(avalai['model'], tars['model'])
        self.assertEqual(avalai['api_key'], 'test-avalai-key')
        self.assertEqual(tars['base_url'], 'https://api.tars.chat/v1')
        self.assertEqual(tars['api_key'], 'test-tars-key')
        self.assertIn('AvalAI', catalog['gpt-6-luna']['label'])

    def test_missing_tars_key_never_falls_back_to_avalai(self):
        catalog = providers.extend_text_catalog({})
        with self.assertRaises(ValueError):
            providers.resolve_text_connection('tars::gpt-6-luna', catalog, 'test-avalai-key', '')

    def test_allowlist_can_disable_tars(self):
        with mock.patch.dict(providers.os.environ, {'KALAM_TARS_TEXT_MODELS': ''}):
            self.assertEqual(providers.extend_text_catalog({}), {})

    def test_tars_request_strips_route_and_preserves_retry_idempotency(self):
        catalog = providers.extend_text_catalog({})
        connection = providers.resolve_text_connection('tars::gpt-6-luna', catalog, '', 'test-tars-key')
        opener = mock.Mock()
        with mock.patch.object(providers.urllib.request, 'build_opener', return_value=opener):
            for _ in range(2):
                providers.open_text_request(connection, {'model': 'tars::gpt-6-luna', 'messages': [{'role': 'user', 'content': 'hello'}]}, 45)
        first, second = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(json.loads(first.data)['model'], 'gpt-6-luna')
        self.assertEqual(first.get_header('Idempotency-key'), second.get_header('Idempotency-key'))
        self.assertEqual(first.get_header('Authorization'), 'Bearer test-tars-key')


if __name__ == '__main__':
    unittest.main()
