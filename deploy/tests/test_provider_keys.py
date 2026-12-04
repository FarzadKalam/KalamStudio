from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

if 'cgi' not in sys.modules:
    stub = types.ModuleType('cgi')
    stub.FieldStorage = object
    sys.modules['cgi'] = stub
spec = importlib.util.spec_from_file_location('gateway_key_tests', Path(__file__).resolve().parents[1] / 'kalam-design-gateway.app.py')
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class Form:
    def __init__(self, **fields): self.fields = fields
    def getfirst(self, key, default=''): return self.fields.get(key, default)


class ProviderKeyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'private' / 'keys.sqlite3'
        self.store = gateway._AI_PROVIDERS.ProviderKeyStore(self.path, {'avalai': 'test-env-avalai-secret'})

    def test_listing_is_masked_and_environment_key_is_not_copied_to_disk(self):
        result = self.store.list_providers()
        self.assertNotIn('test-env-avalai-secret', json.dumps(result))
        self.assertNotIn(b'test-env-avalai-secret', self.path.read_bytes())
        self.assertTrue(result['providers'][0]['keys'][0]['active'])

    def test_activation_is_scoped_and_deleting_active_key_does_not_restore_environment(self):
        self.store.add('avalai', 'new account', 'test-added-avalai-secret', True)
        self.store.add('tars', 'other provider', 'test-added-tars-secret', True)
        self.assertEqual(self.store.resolve('avalai'), 'test-added-avalai-secret')
        key = next(row for row in self.store.list_providers()['providers'][0]['keys'] if row['active'])
        self.store.change('avalai', key['id'], 'delete')
        self.assertEqual(self.store.resolve('avalai'), '')
        self.assertEqual(self.store.resolve('tars'), 'test-added-tars-secret')
        self.assertNotIn(b'test-added-avalai-secret', self.path.read_bytes())

    def test_environment_delete_survives_reopening_store(self):
        self.store.change('avalai', 'environment:avalai', 'delete')
        reopened = gateway._AI_PROVIDERS.ProviderKeyStore(self.path, {'avalai': 'test-env-avalai-secret'})
        self.assertEqual(reopened.resolve('avalai'), '')
        self.assertEqual(reopened.list_providers()['providers'][0]['keys'], [])

    def test_cannot_reveal_or_activate_key_through_another_provider(self):
        self.store.add('tars', 'tars account', 'test-added-tars-secret', True)
        key = self.store.list_providers()['providers'][1]['keys'][0]
        for action in ('activate', 'delete', 'reveal'):
            with self.subTest(action=action), self.assertRaises(ValueError): self.store.change('avalai', key['id'], action)

    def test_duplicate_and_malformed_keys_are_rejected_without_secret_in_error(self):
        for token in ('short', 'bad token value'):
            with self.assertRaises(ValueError): self.store.add('tars', 'account', token, True)
        with self.assertRaises(ValueError): self.store.add('unknown', 'account', 'test-valid-token', True)
        with self.assertRaises(ValueError) as error: self.store.add('avalai', 'duplicate', 'test-env-avalai-secret', True)
        self.assertNotIn('test-env-avalai-secret', str(error.exception))

    def test_parallel_updates_keep_one_active_key(self):
        self.store.list_providers()
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda i: self.store.add('tars', f'account {i}', f'test-parallel-secret-{i}', True), range(8)))
        keys = self.store.list_providers()['providers'][1]['keys']
        self.assertEqual(len(keys), 8)
        self.assertEqual(sum(row['active'] for row in keys), 1)

    def test_corrupt_store_fails_closed(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b'not a database')
        with self.assertRaises(sqlite3.DatabaseError): self.store.resolve('avalai')

    def test_owner_required_for_every_action_and_reveal_is_explicit(self):
        with mock.patch.object(gateway, 'DATA_DIR', Path(self.directory.name)):
            for action in ('list', 'add', 'delete', 'activate', 'reveal'):
                with self.subTest(action=action), self.assertRaises(gateway.ClientError):
                    gateway.manage_text_model_settings(Form(action='provider_keys_' + action), {'id': 'not-owner'})
            owner = {'id': gateway.OWNER_ID}
            listing = gateway.manage_text_model_settings(Form(action='provider_keys_add', provider='tars', label='account', apiKey='test-owner-secret', activate='true'), owner)
            self.assertNotIn('test-owner-secret', json.dumps(listing))
            key = listing['providers'][1]['keys'][0]
            revealed = gateway.manage_text_model_settings(Form(action='provider_keys_reveal', provider='tars', keyId=key['id']), owner)
            self.assertEqual(revealed['apiKey'], 'test-owner-secret')
            self.assertEqual(gateway.ai_provider_key('tars'), 'test-owner-secret')
            headers = []
            gateway.json_response(lambda status, values: headers.extend(values), gateway.HTTPStatus.OK, revealed)
            self.assertIn(('Cache-Control', 'no-store'), headers)

    def test_credential_actions_require_non_form_header(self):
        body = b'action=provider_keys_list'
        environ = {'REQUEST_METHOD': 'POST', 'PATH_INFO': '/settings/text-models',
                   'CONTENT_LENGTH': str(len(body)), 'CONTENT_TYPE': 'multipart/form-data; boundary=test', 'wsgi.input': io.BytesIO(body)}
        statuses = []
        with mock.patch.object(gateway.cgi, 'FieldStorage', return_value=Form(action='provider_keys_list')), mock.patch.object(gateway, 'authenticated_user', return_value={'id': gateway.OWNER_ID}):
            gateway.app(environ, lambda status, headers: statuses.append(status))
        self.assertTrue(statuses[0].startswith('403'))
        statuses.clear()
        environ['HTTP_X_KALAM_PROVIDER_KEYS'] = '1'
        with mock.patch.object(gateway, 'DATA_DIR', Path(self.directory.name)), mock.patch.object(gateway.cgi, 'FieldStorage', return_value=Form(action='provider_keys_list')), mock.patch.object(gateway, 'authenticated_user', return_value={'id': gateway.OWNER_ID}):
            gateway.app(environ, lambda status, headers: statuses.append(status))
        self.assertTrue(statuses[0].startswith('200'))


if __name__ == '__main__': unittest.main()
