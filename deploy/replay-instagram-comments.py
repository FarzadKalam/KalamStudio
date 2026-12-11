"""Replay pending Instagram comments through the deployed durable inbox."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile


REMOTE = r'''
import importlib.util, json, os, sys, time
from pathlib import Path

payload = json.load(sys.stdin)
for line in Path('/etc/kalam-design/taze-instagram.env').read_text(encoding='utf-8').splitlines():
    if '=' in line:
        key, value = line.split('=', 1)
        os.environ[key] = value
spec = importlib.util.spec_from_file_location('kalam_gateway_replay', '/opt/kalam-design-gateway/app.py')
module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(module)
keyword = str(payload.get('keyword') or '').strip().casefold()
limit = max(1, min(int(payload.get('limit') or 1000), 1000))
rules = module.engagement_load(module.ENGAGEMENT_RULES_FILE, [])
rules = [rule for rule in rules if isinstance(rule, dict) and rule.get('enabled')]
entries = module.engagement_load(module.ENGAGEMENT_INBOX_FILE, [])
records = {str(item.get('eventId')): item for item in entries if isinstance(item, dict) and item.get('eventId')}
all_comments = [item for item in records.values() if module.engagement_is_comment(item)]
latest_comments = sorted(all_comments, key=lambda item: int(item.get('receivedAt') or 0), reverse=True)[:10]
keyword_comments = []
candidates = []
for item in records.values():
    if not module.engagement_is_comment(item) or item.get('direction') == 'outgoing':
        continue
    if keyword and keyword not in str(item.get('text') or '').casefold():
        continue
    keyword_comments.append(item)
    if str(item.get('status') or '') not in {'new', 'auto_reply_failed', 'auto_reply_processing'}:
        continue
    if any(
        other.get('direction') == 'outgoing'
        and str(other.get('parentEventId') or '') == str(item.get('eventId') or '')
        and other.get('status') in {'sent', 'replied'}
        for other in records.values()
        if isinstance(other, dict)
    ):
        continue
    if not any(module.engagement_rule_matches(rule, item) for rule in rules):
        continue
    candidates.append(item)
candidates = sorted(candidates, key=lambda item: (int(item.get('receivedAt') or 0), str(item.get('eventId') or '')))[:limit]
config = module.engagement_config()
result = {
    'matched': len(candidates),
    'keywordComments': len(keyword_comments),
    'totalRecords': len(records),
    'totalComments': len(all_comments),
    'latestCommentAt': max((int(item.get('receivedAt') or 0) for item in all_comments), default=0),
    'latestComments': [
        {'eventId': str(item.get('eventId') or ''), 'receivedAt': int(item.get('receivedAt') or 0), 'status': str(item.get('status') or ''), 'text': str(item.get('text') or '')[:240], 'accountId': str(item.get('accountId') or '')}
        for item in latest_comments
    ],
    'activeRules': [
        {'ruleId': str(rule.get('ruleId') or ''), 'name': str(rule.get('name') or ''), 'eventTypes': rule.get('eventTypes', []), 'match': (rule.get('match') or {}).get('terms', [])}
        for rule in rules
    ],
    'claimed': 0, 'sent': 0, 'failed': 0, 'errors': [],
}
for item in candidates:
    event_id = str(item.get('eventId') or '')
    try:
        claimed, owns_claim = module.engagement_claim_auto_reply(item)
        if not owns_claim:
            continue
        result['claimed'] += 1
        records[event_id] = claimed
        module.engagement_apply_auto_rules(records, claimed, config)
        current = records[event_id]
        if current.get('status') == 'auto_reply_processing':
            current['status'] = 'new'
        current.pop('autoReplyProcessingAt', None)
        module.engagement_merge_save(list(records.values()))
        if current.get('status') == 'auto_reply_failed':
            result['failed'] += 1
        else:
            result['sent'] += 1
    except Exception as exc:
        current = records.get(event_id, item)
        current['status'] = 'auto_reply_failed'
        current['autoReplyError'] = str(exc)[:500]
        current.pop('autoReplyProcessingAt', None)
        module.engagement_merge_save(list(records.values()))
        result['failed'] += 1
        result['errors'].append({'eventId': event_id, 'error': str(exc)[:180]})
    time.sleep(0.75)
print(json.dumps(result, ensure_ascii=False))
'''


def main() -> None:
    host = os.environ['DEPLOY_HOST']
    port = os.environ.get('DEPLOY_PORT', '2244')
    user = os.environ.get('DEPLOY_USER', 'root')
    key_value = os.environ['KALAM_STUDIO_SSH_KEY']
    payload = json.dumps({'keyword': os.environ.get('COMMENT_KEYWORD', 'چناران'), 'limit': 1000}, ensure_ascii=False).encode()
    with tempfile.TemporaryDirectory(prefix='studio-comment-replay-') as directory:
        key = Path(directory) / 'key'
        key.write_text(key_value, encoding='utf-8')
        key.chmod(0o600)
        scan = subprocess.run(['ssh-keyscan', '-T', '15', '-p', port, host], capture_output=True, timeout=25)
        if scan.returncode or not scan.stdout:
            raise RuntimeError('Could not verify the configured Studio SSH host')
        known = Path(directory) / 'known_hosts'
        known.write_bytes(scan.stdout)
        command = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', f'UserKnownHostsFile={known}', '-o', 'ConnectTimeout=20', '-i', str(key), '-p', port, f'{user}@{host}', 'python3 -c ' + shlex.quote(REMOTE)]
        result = subprocess.run(command, input=payload, capture_output=True, timeout=900)
        if result.returncode:
            raise RuntimeError('Instagram comment replay failed')
        print(result.stdout.decode('utf-8').strip())


if __name__ == '__main__':
    main()
