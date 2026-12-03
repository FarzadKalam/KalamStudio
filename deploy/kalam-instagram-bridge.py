"""Optional TazeSystem transport for the existing Studio inbox and rule engine.

Disabled without KALAM_TAZE_INSTAGRAM_URL and KALAM_TAZE_INSTAGRAM_TOKEN.
No BoxAPI credential is needed. Cursor commits follow durable inbox ingestion.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
import urllib.request
import urllib.parse
import uuid


class Bridge:
    def __init__(self, url, token, directory, load_config, save_config, ingest, load_inbox):
        if not url.startswith("https://") or not token.startswith("igb_"):
            raise ValueError("Invalid managed Instagram configuration")
        self.url, self.token = url, token
        self.directory = Path(directory)
        self.load_config, self.save_config = load_config, save_config
        self.ingest, self.load_inbox = ingest, load_inbox
        self.thread = None
        self.lock = threading.Lock()

    def request(self, action, **values):
        body = json.dumps({"action": action, **values}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.url, data=body, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json",
        }, method="POST")
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not isinstance(result, dict) or result.get("success") is not True:
            raise RuntimeError("Managed Instagram operation failed")
        return result

    def accounts(self):
        result = self.request("bridge_accounts")
        config = self.load_config()
        old_accounts = config.get("accounts", [])
        old_connections = config.get("connections", [])
        connections = {str(item.get("connectionId")): item for item in old_connections}
        managed = []
        for row in result.get("data", []):
            remote_id = str(row["id"])
            old = next((a for a in old_accounts if str(a.get("remoteAccountId")) == remote_id
                        or (row.get("instagram_user_id") and a.get("instagramUserId") == row["instagram_user_id"])), {})
            connection_id = str(old.get("connectionId") or "tazesystem")
            # Preserve IDs used by saved rules, news subjects, and inbox records.
            connections.setdefault(connection_id, {"connectionId": connection_id, "name": "اتصال تازه سیستم", "active": True})
            connections[connection_id] = {**connections[connection_id], "managed": True, "hasApiKey": True, "connectionsUrl": result.get("connectionsUrl", "")}
            managed.append({**old, "id": old.get("id") or connection_id + ":" + remote_id,
                            "remoteAccountId": remote_id, "connectionId": connection_id,
                            "instagramUserId": row.get("instagram_user_id", ""), "username": row.get("username", ""),
                            "profilePhoto": row.get("profile_photo", ""), "active": row.get("is_active", False),
                            "expiresAt": row.get("expires_at", ""), "managed": True})
        # Only the accounts explicitly granted to this bridge remain actionable.
        # Inbox history is stored separately and is never deleted here.
        config["accounts"] = managed
        config["connections"] = list(connections.values())
        self.save_config(config)
        return result

    def operation(self, path, method="GET", payload=None, request_scope=""):
        if path == "/service/accounts":
            return self.accounts()
        if not path.startswith("/service/actions/"):
            raise ValueError("Connect pages from TazeSystem settings")
        operation = path.rsplit("/", 1)[-1]
        serialized = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        request_id = (request_scope or str(uuid.uuid4())) + ":" + operation + ":" + digest
        return self.request("bridge_operation", operation=operation, payload=payload or {}, requestId=request_id)

    def _envelope(self, event):
        payload = event.get("payload") or {}
        if event["event_type"] == "bridge_metadata":
            return payload.get("envelope")
        record = payload.get("record") or {}
        raw = record.get("provider_payload") or {}
        remote = str(payload.get("remote_account_id") or "")
        incoming = record.get("direction") == "inbound"
        if event["event_type"] == "bridge_comment":
            data = {**raw, "id": record.get("provider_comment_id"), "text": record.get("content_text", ""),
                    "media": {"id": payload.get("media_id") or raw.get("media_id") or (raw.get("media") or {}).get("id")},
                    "from": {"id": record.get("author_scoped_id") or (raw.get("from") or {}).get("id"),
                             "username": record.get("author_username"), "name": record.get("author_name")}}
            kind = "comments"
        else:
            # Contact identity is supplied by the existing central conversation.
            contact = payload.get("contact") or {}
            data = raw if incoming else {"sender": {"id": remote}, "recipient": {"id": contact.get("id", "")},
                                         "message": {"mid": record.get("provider_message_id"), "text": record.get("content_text", "")}}
            if incoming and contact:
                data = {**data, "profile": contact}
            kind = "messaging"
        # Match the old provider event when moving an already-working inbox.
        mid = record.get("provider_message_id") or record.get("provider_comment_id")
        def prior_mid(item):
            data = ((item.get("raw") or {}).get("data") or {})
            return str(item.get("providerMessageId") or (data.get("message") or {}).get("mid") or "")
        prior = next((item for item in self.load_inbox() if item.get("centralRecordId") == record.get("id")
                      or (mid and prior_mid(item) == str(mid))), None)
        return {"event_id": (prior or {}).get("eventId") or "taze:" + str(record.get("id")),
                "event_type": kind, "account_id": remote, "data": data,
                "_taze": {"recordId": record.get("id"), "sourceApp": record.get("source_app"),
                          "direction": "incoming" if incoming else "outgoing", "providerMessageId": mid,
                          "conversationId": payload.get("conversation_id"), "contactId": payload.get("contact_id"),
                          "text": record.get("content_text", "")}}

    def poll_once(self):
        cursor_file = self.directory / "tazesystem-cursor.json"
        try:
            cursor = json.loads(cursor_file.read_text(encoding="utf-8"))["cursor"]
        except (OSError, ValueError, KeyError):
            cursor = "0"
        result = self.request("bridge_poll", cursor=cursor)
        for event in result.get("events", []):
            envelope = self._envelope(event)
            if envelope:
                self.ingest(envelope)
        self.directory.mkdir(parents=True, exist_ok=True)
        temp = cursor_file.with_suffix(".tmp")
        temp.write_text(json.dumps({"cursor": result.get("cursor", cursor)}), encoding="utf-8")
        os.replace(temp, cursor_file)

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._run, daemon=True, name="taze-instagram")
            self.thread.start()

    def _run(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        # Gunicorn can import the gateway in several workers. One process owns
        # the cursor; on process exit the OS releases the lock for recovery.
        handle = (self.directory / "tazesystem-poll.lock").open("a")
        try:
            try:
                import fcntl
                # Standby worker threads wait here and take over if the current
                # owner exits. The web worker itself remains available.
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except ImportError:
                pass  # Windows development; production is Linux.
            checked_at = 0
            while True:
                try:
                    if time.time() - checked_at > 60:
                        self.accounts()
                        checked_at = time.time()
                    self.poll_once()
                except Exception:
                    # Never log the endpoint, bearer, private messages, or provider body.
                    print("Managed Instagram synchronization pending; will retry", flush=True)
                time.sleep(5)
        finally:
            handle.close()
