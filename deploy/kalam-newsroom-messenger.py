"""Lightweight SQLite WAL newsroom messenger with Telegram and Rubika bot ingestion."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable


REACTION_DEFINITIONS: dict[str, dict[str, str]] = {
    "approve": {"label": "تایید", "emoji": "✅"},
    "needs_edit": {"label": "نیاز به ویرایش", "emoji": "✏️"},
    "urgent": {"label": "فوری", "emoji": "🔥"},
    "great": {"label": "عالی", "emoji": "🌟"},
    "cancel": {"label": "لغو", "emoji": "❌"},
}
ALLOWED_REACTIONS = tuple(REACTION_DEFINITIONS.keys())

SOURCE_LABELS: dict[str, str] = {
    "manual": "ارسال دستی تحریریه",
    "telegram": "ربات تلگرام تحریریه",
    "rubika": "ربات روبیکا",
    "club": "باشگاه مخاطبان",
    "instagram_dm": "دایرکت اینستاگرام",
    "instagram_comment": "کامنت اینستاگرام",
    "news_seeker": "جستجوگر خبر",
    "editorial": "ویرایشگر متن AI",
    "create": "استودیو تصویر",
}

ALLOWED_MEDIA_EXTENSIONS = {
    "jpg", "jpeg", "png", "webp", "gif",
    "mp4", "mov", "m4v", "webm",
    "mp3", "m4a", "wav", "ogg", "aac", "flac", "opus",
    "pdf", "txt", "doc", "docx", "xlsx", "zip",
}
MAX_MEDIA_BYTES = 25 * 1024 * 1024
MAX_ATTACHMENTS_PER_MESSAGE = 10


def safe_filename(raw_name: str, fallback_ext: str = "bin") -> str:
    clean = Path(str(raw_name or "file")).name
    clean = re.sub(r"[^a-zA-Z0-9._\-\u0600-\u06FF ]+", "_", clean).strip(" .")
    if not clean:
        clean = f"file.{fallback_ext}"
    if "." not in clean and fallback_ext:
        clean = f"{clean}.{fallback_ext}"
    return clean[:160]


def media_kind_for_suffix(suffix: str) -> str:
    ext = suffix.lower().lstrip(".")
    if ext in {"jpg", "jpeg", "png", "webp", "gif"}:
        return "image"
    if ext in {"mp4", "mov", "m4v", "webm"}:
        return "video"
    if ext in {"mp3", "m4a", "wav", "ogg", "aac", "flac", "opus"}:
        return "audio"
    return "file"


def mask_secret(token: str) -> str:
    value = str(token or "").strip()
    if not value:
        return ""
    if len(value) <= 8:
        return "••••"
    return f"••••••{value[-4:]}"


def parse_allowed_chats(raw: object) -> list[str]:
    if isinstance(raw, list):
        items = [str(v).strip() for v in raw]
    else:
        items = re.split(r"[\s,،]+", str(raw or ""))
    seen: list[str] = []
    for item in items:
        clean = item.strip()
        if clean and clean not in seen and len(clean) <= 120:
            seen.append(clean)
    return seen[:30]


class NewsroomMessengerStore:
    """Thread-safe SQLite WAL store for newsroom messaging, reactions, read cursors, and bots."""

    def __init__(
        self,
        data_dir: Path,
        *,
        sign_media_url: Callable[[str, str], str],
        resolve_user_profile: Callable[[str], dict[str, str]] | None = None,
        sync_media: Callable[[Path], str] | None = None,
        restore_media: Callable[[Path], bool] | None = None,
        on_new_message: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / "private" / "newsroom-messenger.sqlite3"
        self.media_dir = self.data_dir / "newsroom-media"
        self.sign_media_url = sign_media_url
        self.resolve_user_profile = resolve_user_profile
        self.sync_media = sync_media or (lambda _path: "")
        self.restore_media = restore_media or (lambda _path: False)
        self.on_new_message = on_new_message
        self._poll_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._poller_thread: threading.Thread | None = None
        self._seeded = False

    def _ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        if not self.db_path.exists():
            fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self.media_dir.mkdir(parents=True, exist_ok=True, mode=0o750)

    @contextmanager
    def _db(self, write: bool = False):
        self._ensure_dirs()
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    sender_kind TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    sender_name TEXT NOT NULL,
                    sender_username TEXT NOT NULL DEFAULT '',
                    sender_avatar TEXT NOT NULL DEFAULT '',
                    source_key TEXT NOT NULL,
                    source_label TEXT NOT NULL,
                    source_meta_json TEXT NOT NULL DEFAULT '{}',
                    title TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    reply_to_id TEXT NOT NULL DEFAULT '',
                    forward_origin TEXT NOT NULL DEFAULT '',
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    content_project_id TEXT NOT NULL DEFAULT '',
                    external_dedup_key TEXT UNIQUE
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msg_deleted_seq ON messages(deleted, seq DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msg_source ON messages(source_key, seq DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msg_sender ON messages(sender_id, seq DESC)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reactions (
                    message_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    reaction TEXT NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (message_id, user_id, reaction)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_reactions_msg ON reactions(message_id)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS read_cursors (
                    user_id TEXT PRIMARY KEY,
                    last_read_seq INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_configs (
                    channel TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    token TEXT NOT NULL DEFAULT '',
                    webhook_secret TEXT NOT NULL DEFAULT '',
                    bot_username TEXT NOT NULL DEFAULT '',
                    bot_display_name TEXT NOT NULL DEFAULT '',
                    allowed_chats_json TEXT NOT NULL DEFAULT '[]',
                    last_offset TEXT NOT NULL DEFAULT '',
                    last_poll_at INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write:
                conn.commit()
        except BaseException:
            if write:
                conn.rollback()
            raise
        finally:
            conn.close()

    def media_target_path(self, message_id: str, stored_filename: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_\-]{3,80}", str(message_id)):
            raise ValueError("invalid message media container")
        clean_name = Path(str(stored_filename)).name
        if clean_name != stored_filename or ".." in clean_name:
            raise ValueError("invalid stored media filename")
        target = (self.media_dir / message_id / clean_name).resolve()
        root = self.media_dir.resolve()
        target.relative_to(root)
        return target

    def save_uploaded_bytes(
        self,
        message_id: str,
        filename: str,
        content: bytes,
        *,
        mime_type: str = "",
        media_id: str = "",
    ) -> dict[str, Any] | None:
        if not content or len(content) > MAX_MEDIA_BYTES:
            return None
        safe_name = safe_filename(filename)
        suffix = Path(safe_name).suffix.lower().lstrip(".")
        if suffix not in ALLOWED_MEDIA_EXTENSIONS:
            guessed = mimetypes.guess_extension((mime_type or "").split(";")[0].strip()) or ""
            suffix = guessed.lstrip(".").lower()
            if suffix not in ALLOWED_MEDIA_EXTENSIONS:
                return None
            safe_name = f"{Path(safe_name).stem}.{suffix}"
        item_id = media_id or str(uuid.uuid4())
        stored_name = f"{item_id}.{suffix}"
        target = self.media_target_path(message_id, stored_name)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        target.write_bytes(content)
        try:
            os.chmod(target, 0o640)
        except OSError:
            pass
        kind = media_kind_for_suffix(suffix)
        resolved_mime = mime_type.split(";")[0].strip() or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        s3_key = self.sync_media(target)
        return {
            "mediaId": item_id,
            "filename": safe_name,
            "storedFilename": stored_name,
            "mimeType": resolved_mime,
            "kind": kind,
            "bytes": len(content),
            "s3Key": s3_key,
        }

    def copy_local_file(
        self,
        message_id: str,
        source_path: Path,
        display_filename: str,
        *,
        mime_type: str = "",
    ) -> dict[str, Any] | None:
        if not source_path.is_file():
            if not self.restore_media(source_path):
                return None
        try:
            size = source_path.stat().st_size
        except OSError:
            return None
        if size <= 0 or size > MAX_MEDIA_BYTES:
            return None
        safe_name = safe_filename(display_filename or source_path.name, source_path.suffix.lstrip(".") or "bin")
        suffix = Path(safe_name).suffix.lower().lstrip(".")
        if suffix not in ALLOWED_MEDIA_EXTENSIONS:
            return None
        item_id = str(uuid.uuid4())
        stored_name = f"{item_id}.{suffix}"
        target = self.media_target_path(message_id, stored_name)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        shutil.copyfile(source_path, target)
        try:
            os.chmod(target, 0o640)
        except OSError:
            pass
        kind = media_kind_for_suffix(suffix)
        resolved_mime = mime_type.split(";")[0].strip() or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        s3_key = self.sync_media(target)
        return {
            "mediaId": item_id,
            "filename": safe_name,
            "storedFilename": stored_name,
            "mimeType": resolved_mime,
            "kind": kind,
            "bytes": size,
            "s3Key": s3_key,
        }

    def _serialize_message(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        viewer_id: str,
        reply_cache: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        msg_id = str(row["id"])
        sender_kind = str(row["sender_kind"])
        sender_id = str(row["sender_id"])
        sender_name = str(row["sender_name"])
        sender_username = str(row["sender_username"] or "")
        sender_avatar = str(row["sender_avatar"] or "")

        if sender_kind == "studio_user" and self.resolve_user_profile:
            live = self.resolve_user_profile(sender_id)
            if live.get("displayName"):
                sender_name = live["displayName"]
            if live.get("username"):
                sender_username = live["username"]
            if live.get("avatarUrl"):
                sender_avatar = live["avatarUrl"]
        elif sender_avatar.startswith("_tg_avatars/"):
            sender_avatar = self.sign_media_url("_tg_avatars", Path(sender_avatar).name)

        try:
            raw_attachments = json.loads(row["attachments_json"] or "[]")
        except json.JSONDecodeError:
            raw_attachments = []
        attachments = []
        for att in raw_attachments:
            if not isinstance(att, dict):
                continue
            stored = str(att.get("storedFilename") or "")
            attachments.append({
                "mediaId": str(att.get("mediaId") or ""),
                "filename": str(att.get("filename") or "file"),
                "mimeType": str(att.get("mimeType") or "application/octet-stream"),
                "kind": str(att.get("kind") or "file"),
                "bytes": int(att.get("bytes") or 0),
                "url": self.sign_media_url(msg_id, stored) if stored else str(att.get("url") or ""),
            })

        try:
            source_meta = json.loads(row["source_meta_json"] or "{}")
        except json.JSONDecodeError:
            source_meta = {}

        # Reaction summary
        reaction_rows = conn.execute(
            "SELECT reaction, user_id, user_name FROM reactions WHERE message_id=? ORDER BY updated_at ASC",
            (msg_id,),
        ).fetchall()
        grouped: dict[str, dict[str, Any]] = {}
        for rkey in ALLOWED_REACTIONS:
            grouped[rkey] = {"count": 0, "reactedByMe": False, "users": []}
        for r in reaction_rows:
            rkey = str(r["reaction"])
            if rkey not in grouped:
                continue
            uid = str(r["user_id"])
            uname = str(r["user_name"] or uid)
            if self.resolve_user_profile:
                live = self.resolve_user_profile(uid)
                if live.get("displayName"):
                    uname = live["displayName"]
            grouped[rkey]["count"] += 1
            grouped[rkey]["users"].append(uname)
            if uid == str(viewer_id):
                grouped[rkey]["reactedByMe"] = True

        # Reply preview lookup
        reply_to = None
        reply_id = str(row["reply_to_id"] or "")
        if reply_id:
            if reply_cache is not None and reply_id in reply_cache:
                reply_to = reply_cache[reply_id]
            else:
                parent = conn.execute(
                    "SELECT id, seq, sender_kind, sender_id, sender_name, title, body, deleted FROM messages WHERE id=?",
                    (reply_id,),
                ).fetchone()
                if parent:
                    p_name = str(parent["sender_name"])
                    if str(parent["sender_kind"]) == "studio_user" and self.resolve_user_profile:
                        live_p = self.resolve_user_profile(str(parent["sender_id"]))
                        if live_p.get("displayName"):
                            p_name = live_p["displayName"]
                    snippet = "پیام حذف شده است" if int(parent["deleted"]) else (str(parent["title"] or parent["body"]).strip().replace("\n", " ")[:120] or "پیوست رسانه")
                    reply_to = {"id": str(parent["id"]), "seq": int(parent["seq"]), "senderName": p_name, "snippet": snippet}
                    if reply_cache is not None:
                        reply_cache[reply_id] = reply_to

        return {
            "seq": int(row["seq"]),
            "id": msg_id,
            "createdAt": int(row["created_at"]),
            "updatedAt": int(row["updated_at"]),
            "senderKind": sender_kind,
            "senderId": sender_id,
            "senderName": sender_name,
            "senderUsername": sender_username,
            "senderAvatar": sender_avatar,
            "sourceKey": str(row["source_key"]),
            "sourceLabel": str(row["source_label"]),
            "sourceMeta": source_meta,
            "title": str(row["title"] or ""),
            "body": str(row["body"] or ""),
            "replyToId": reply_id,
            "replyTo": reply_to,
            "forwardOrigin": str(row["forward_origin"] or ""),
            "attachments": attachments,
            "contentProjectId": str(row["content_project_id"] or ""),
            "reactions": grouped,
        }

    def post_message(
        self,
        *,
        sender_kind: str,
        sender_id: str,
        sender_name: str,
        sender_username: str = "",
        sender_avatar: str = "",
        source_key: str,
        source_label: str = "",
        source_meta: dict[str, Any] | None = None,
        title: str = "",
        body: str = "",
        reply_to_id: str = "",
        forward_origin: str = "",
        attachments: list[dict[str, Any]] | None = None,
        content_project_id: str = "",
        external_dedup_key: str | None = None,
        message_id: str = "",
        created_at: int = 0,
        notify: bool = True,
    ) -> dict[str, Any]:
        msg_id = message_id or str(uuid.uuid4())
        now = int(created_at or time.time())
        clean_source = source_key if source_key in SOURCE_LABELS else "manual"
        resolved_label = (source_label or SOURCE_LABELS.get(clean_source, "ارسال دستی تحریریه")).strip()[:120]
        clean_title = str(title or "").replace("\x00", "").strip()[:260]
        clean_body = str(body or "").replace("\x00", "").strip()[:16000]
        clean_reply = str(reply_to_id or "").strip()
        clean_forward = str(forward_origin or "").replace("\x00", "").strip()[:240]
        clean_attachments = list(attachments or [])[:MAX_ATTACHMENTS_PER_MESSAGE]

        with self._db(write=True) as conn:
            if external_dedup_key:
                existing = conn.execute(
                    "SELECT * FROM messages WHERE external_dedup_key=?",
                    (external_dedup_key,),
                ).fetchone()
                if existing:
                    return {
                        "message": self._serialize_message(conn, existing, sender_id),
                        "duplicate": True,
                    }
            if clean_reply:
                exists_parent = conn.execute("SELECT id FROM messages WHERE id=? AND deleted=0", (clean_reply,)).fetchone()
                if not exists_parent:
                    clean_reply = ""
            conn.execute(
                """
                INSERT INTO messages (
                    id, created_at, updated_at, deleted, sender_kind, sender_id,
                    sender_name, sender_username, sender_avatar, source_key, source_label,
                    source_meta_json, title, body, reply_to_id, forward_origin,
                    attachments_json, content_project_id, external_dedup_key
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    now,
                    now,
                    sender_kind[:40],
                    str(sender_id)[:120],
                    (sender_name or str(sender_id))[:120],
                    str(sender_username or "")[:80],
                    str(sender_avatar or "")[:600],
                    clean_source,
                    resolved_label,
                    json.dumps(source_meta or {}, ensure_ascii=False),
                    clean_title,
                    clean_body,
                    clean_reply,
                    clean_forward,
                    json.dumps(clean_attachments, ensure_ascii=False),
                    str(content_project_id or "")[:64],
                    external_dedup_key,
                ),
            )
            inserted = conn.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()
            assert inserted is not None
            seq = int(inserted["seq"])
            if sender_kind == "studio_user" and sender_id:
                conn.execute(
                    """
                    INSERT INTO read_cursors (user_id, last_read_seq, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        last_read_seq = MAX(read_cursors.last_read_seq, excluded.last_read_seq),
                        updated_at = excluded.updated_at
                    """,
                    (str(sender_id), seq, int(time.time())),
                )
            serialized = self._serialize_message(conn, inserted, sender_id)

        if notify and self.on_new_message:
            try:
                self.on_new_message(serialized)
            except Exception:
                pass
        return {"message": serialized, "duplicate": False}

    def unread_status(self, user_id: str) -> dict[str, int]:
        uid = str(user_id)
        with self._db(write=False) as conn:
            cursor_row = conn.execute("SELECT last_read_seq FROM read_cursors WHERE user_id=?", (uid,)).fetchone()
            last_read = int(cursor_row["last_read_seq"]) if cursor_row else 0
            latest_row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS latest FROM messages WHERE deleted=0").fetchone()
            latest_seq = int(latest_row["latest"]) if latest_row else 0
            unread_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM messages
                WHERE deleted=0 AND seq > ? AND NOT (sender_kind='studio_user' AND sender_id=?)
                """,
                (last_read, uid),
            ).fetchone()
            unread = int(unread_row["cnt"]) if unread_row else 0
        return {"unreadCount": unread, "lastReadSeq": last_read, "latestSeq": latest_seq}

    def mark_read(self, user_id: str, up_to_seq: int = 0) -> dict[str, int]:
        uid = str(user_id)
        now = int(time.time())
        with self._db(write=True) as conn:
            latest_row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS latest FROM messages WHERE deleted=0").fetchone()
            latest_seq = int(latest_row["latest"]) if latest_row else 0
            target = min(max(int(up_to_seq or 0), latest_seq if up_to_seq <= 0 else int(up_to_seq)), latest_seq)
            conn.execute(
                """
                INSERT INTO read_cursors (user_id, last_read_seq, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    last_read_seq = MAX(read_cursors.last_read_seq, excluded.last_read_seq),
                    updated_at = excluded.updated_at
                """,
                (uid, target, now),
            )
            cursor_row = conn.execute("SELECT last_read_seq FROM read_cursors WHERE user_id=?", (uid,)).fetchone()
            last_read = int(cursor_row["last_read_seq"]) if cursor_row else target
            unread_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE deleted=0 AND seq > ? AND NOT (sender_kind='studio_user' AND sender_id=?)",
                (last_read, uid),
            ).fetchone()
            unread = int(unread_row["cnt"]) if unread_row else 0
        return {"unreadCount": unread, "lastReadSeq": last_read, "latestSeq": latest_seq}

    def list_messages(
        self,
        user_id: str,
        *,
        before_seq: int = 0,
        since_seq: int = 0,
        limit: int = 50,
        source_key: str = "",
        sender_id: str = "",
        query: str = "",
        mark_read: bool = False,
    ) -> dict[str, Any]:
        uid = str(user_id)
        clamped_limit = min(max(int(limit or 50), 1), 100)
        clauses = ["deleted=0"]
        params: list[Any] = []
        if source_key and source_key != "all":
            clauses.append("source_key=?")
            params.append(source_key)
        if sender_id and sender_id != "all":
            clauses.append("sender_id=?")
            params.append(sender_id)
        if query:
            like = f"%{query.strip()}%"
            clauses.append("(title LIKE ? OR body LIKE ? OR sender_name LIKE ? OR source_label LIKE ? OR forward_origin LIKE ?)")
            params.extend([like, like, like, like, like])

        with self._db(write=mark_read) as conn:
            if since_seq > 0:
                clauses.append("seq > ?")
                params.append(int(since_seq))
                sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY seq ASC LIMIT ?"
                rows = conn.execute(sql, [*params, clamped_limit]).fetchall()
                has_more = False
            else:
                if before_seq > 0:
                    clauses.append("seq < ?")
                    params.append(int(before_seq))
                sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY seq DESC LIMIT ?"
                fetched = conn.execute(sql, [*params, clamped_limit + 1]).fetchall()
                has_more = len(fetched) > clamped_limit
                rows = list(reversed(fetched[:clamped_limit]))

            reply_cache: dict[str, dict[str, Any]] = {}
            messages = [self._serialize_message(conn, row, uid, reply_cache) for row in rows]

            if mark_read:
                latest_all_row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS latest FROM messages WHERE deleted=0").fetchone()
                latest_all = int(latest_all_row["latest"]) if latest_all_row else 0
                conn.execute(
                    """
                    INSERT INTO read_cursors (user_id, last_read_seq, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        last_read_seq = MAX(read_cursors.last_read_seq, excluded.last_read_seq),
                        updated_at = excluded.updated_at
                    """,
                    (uid, latest_all, int(time.time())),
                )

            sender_rows = conn.execute(
                """
                SELECT sender_kind, sender_id, MAX(sender_name) AS sender_name,
                       MAX(sender_username) AS sender_username, MAX(sender_avatar) AS sender_avatar,
                       COUNT(*) AS message_count
                FROM messages WHERE deleted=0
                GROUP BY sender_kind, sender_id
                ORDER BY MAX(seq) DESC
                LIMIT 60
                """
            ).fetchall()
            senders = []
            seen_senders: set[str] = set()
            for s in sender_rows:
                sid = str(s["sender_id"])
                if sid in seen_senders:
                    continue
                seen_senders.add(sid)
                sname = str(s["sender_name"])
                suser = str(s["sender_username"] or "")
                savatar = str(s["sender_avatar"] or "")
                if str(s["sender_kind"]) == "studio_user" and self.resolve_user_profile:
                    live = self.resolve_user_profile(sid)
                    if live.get("displayName"):
                        sname = live["displayName"]
                    if live.get("username"):
                        suser = live["username"]
                    if live.get("avatarUrl"):
                        savatar = live["avatarUrl"]
                elif savatar.startswith("_tg_avatars/"):
                    savatar = self.sign_media_url("_tg_avatars", Path(savatar).name)
                senders.append({
                    "senderId": sid,
                    "senderKind": str(s["sender_kind"]),
                    "senderName": sname,
                    "senderUsername": suser,
                    "senderAvatar": savatar,
                    "count": int(s["message_count"]),
                })

            source_rows = conn.execute(
                "SELECT source_key, MAX(source_label) AS source_label, COUNT(*) AS cnt FROM messages WHERE deleted=0 GROUP BY source_key"
            ).fetchall()
            sources = [
                {"key": str(r["source_key"]), "label": SOURCE_LABELS.get(str(r["source_key"]), str(r["source_label"])), "count": int(r["cnt"])}
                for r in source_rows
            ]

            cursor_row = conn.execute("SELECT last_read_seq FROM read_cursors WHERE user_id=?", (uid,)).fetchone()
            last_read = int(cursor_row["last_read_seq"]) if cursor_row else 0
            latest_row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS latest FROM messages WHERE deleted=0").fetchone()
            latest_seq = int(latest_row["latest"]) if latest_row else 0
            unread_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE deleted=0 AND seq > ? AND NOT (sender_kind='studio_user' AND sender_id=?)",
                (last_read, uid),
            ).fetchone()
            unread = int(unread_row["cnt"]) if unread_row else 0

        return {
            "messages": messages,
            "hasMore": has_more,
            "unreadCount": unread,
            "lastReadSeq": last_read,
            "latestSeq": latest_seq,
            "senders": senders,
            "sources": sources,
            "reactionDefs": REACTION_DEFINITIONS,
        }

    def toggle_reaction(self, message_id: str, user_id: str, user_name: str, reaction: str) -> dict[str, Any]:
        if reaction not in REACTION_DEFINITIONS:
            raise ValueError("واکنش انتخاب‌شده معتبر نیست.")
        uid = str(user_id)
        now = int(time.time())
        with self._db(write=True) as conn:
            msg = conn.execute("SELECT * FROM messages WHERE id=? AND deleted=0", (message_id,)).fetchone()
            if not msg:
                raise KeyError("پیام پیدا نشد.")
            existing = conn.execute(
                "SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND reaction=?",
                (message_id, uid, reaction),
            ).fetchone()
            if existing:
                conn.execute(
                    "DELETE FROM reactions WHERE message_id=? AND user_id=? AND reaction=?",
                    (message_id, uid, reaction),
                )
            else:
                conn.execute(
                    "INSERT INTO reactions (message_id, user_id, reaction, user_name, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (message_id, uid, reaction, (user_name or uid)[:120], now),
                )
            serialized = self._serialize_message(conn, msg, uid)
        return {"message": serialized}

    def delete_message(self, message_id: str, actor_id: str, is_admin: bool) -> dict[str, str]:
        uid = str(actor_id)
        now = int(time.time())
        with self._db(write=True) as conn:
            msg = conn.execute("SELECT * FROM messages WHERE id=? AND deleted=0", (message_id,)).fetchone()
            if not msg:
                raise KeyError("پیام پیدا نشد.")
            is_author = str(msg["sender_kind"]) == "studio_user" and str(msg["sender_id"]) == uid
            if not is_admin and not is_author:
                raise PermissionError("حذف فقط برای نویسندهٔ پیام یا مدیران مجاز است.")
            conn.execute("UPDATE messages SET deleted=1, updated_at=? WHERE id=?", (now, message_id))
        return {"deleted": message_id}

    def seed_from_content_projects_if_empty(self, records: list[dict[str, Any]]) -> int:
        if self._seeded:
            return 0
        with self._db(write=False) as conn:
            count_row = conn.execute("SELECT COUNT(*) AS cnt FROM messages").fetchone()
            if count_row and int(count_row["cnt"]) > 0:
                self._seeded = True
                return 0
        imported = 0
        for rec in sorted(records, key=lambda item: int(item.get("createdAt") or 0))[-40:]:
            pid = str(rec.get("contentProjectId") or "")
            if not pid:
                continue
            source = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            kind = str(source.get("kind") or "manual")
            mapped_source = {
                "instagram": "instagram_dm",
                "club": "club",
                "news_seeker": "news_seeker",
                "ai_editor": "editorial",
                "editorial": "editorial",
            }.get(kind, "manual")
            article = rec.get("article") if isinstance(rec.get("article"), dict) else {}
            title = str(article.get("title") or "").strip()
            body = str(rec.get("rawText") or article.get("body") or article.get("lead") or "").strip()
            if not title and not body:
                continue
            created_by = rec.get("createdBy") if isinstance(rec.get("createdBy"), dict) else {}
            owner_id = str(rec.get("ownerId") or "studio")
            owner_name = str(created_by.get("name") or owner_id)
            self.post_message(
                sender_kind="studio_user",
                sender_id=owner_id,
                sender_name=owner_name,
                source_key=mapped_source,
                source_label=SOURCE_LABELS.get(mapped_source, "آرشیو سوژه"),
                source_meta={"importedLegacy": True, "url": str(source.get("url") or "")},
                title=title,
                body=body,
                content_project_id=pid,
                external_dedup_key=f"legacy-project:{pid}",
                created_at=int(rec.get("createdAt") or time.time()),
                notify=False,
            )
            imported += 1
        self._seeded = True
        return imported

    # ---------------- External Bot Connectors (Telegram & Rubika) ----------------

    def list_bot_configs(self) -> list[dict[str, Any]]:
        channels = []
        with self._db(write=False) as conn:
            rows = {str(r["channel"]): dict(r) for r in conn.execute("SELECT * FROM bot_configs").fetchall()}
        for channel, label in (("telegram", "ربات تلگرام گروه تحریریه"), ("rubika", "ربات روبیکا")):
            row = rows.get(channel, {})
            token = str(row.get("token") or "")
            try:
                allowed_chats = json.loads(row.get("allowed_chats_json") or "[]")
            except json.JSONDecodeError:
                allowed_chats = []
            channels.append({
                "channel": channel,
                "label": label,
                "enabled": bool(row.get("enabled")),
                "configured": bool(token),
                "maskedToken": mask_secret(token),
                "botUsername": str(row.get("bot_username") or ""),
                "botDisplayName": str(row.get("bot_display_name") or ""),
                "allowedChats": allowed_chats if isinstance(allowed_chats, list) else [],
                "lastPollAt": int(row.get("last_poll_at") or 0),
                "lastError": str(row.get("last_error") or ""),
                "webhookSecret": str(row.get("webhook_secret") or ""),
            })
        return channels

    def get_bot_config(self, channel: str) -> dict[str, Any] | None:
        with self._db(write=False) as conn:
            row = conn.execute("SELECT * FROM bot_configs WHERE channel=?", (channel,)).fetchone()
            return dict(row) if row else None

    def save_bot_config(
        self,
        channel: str,
        *,
        token: str = "",
        enabled: bool = True,
        allowed_chats: list[str] | None = None,
        verify: bool = True,
    ) -> dict[str, Any]:
        if channel not in {"telegram", "rubika"}:
            raise ValueError("کانال ربات معتبر نیست.")
        now = int(time.time())
        with self._db(write=False) as conn:
            existing = conn.execute("SELECT * FROM bot_configs WHERE channel=?", (channel,)).fetchone()
            existing_dict = dict(existing) if existing else {}
        effective_token = token.strip() or str(existing_dict.get("token") or "")
        if not effective_token:
            raise ValueError("توکن ربات را وارد کنید.")
        if re.search(r"\s", effective_token) or len(effective_token) < 15:
            raise ValueError("ساختار توکن معتبر نیست.")
        webhook_secret = str(existing_dict.get("webhook_secret") or uuid.uuid4().hex)
        bot_username = str(existing_dict.get("bot_username") or "")
        bot_display_name = str(existing_dict.get("bot_display_name") or "")
        chats = parse_allowed_chats(allowed_chats) if allowed_chats is not None else json.loads(existing_dict.get("allowed_chats_json") or "[]")
        last_error = ""
        if verify:
            info = self._verify_bot_token(channel, effective_token)
            bot_username = info.get("username", bot_username)
            bot_display_name = info.get("name", bot_display_name)
        with self._db(write=True) as conn:
            conn.execute(
                """
                INSERT INTO bot_configs (channel, enabled, token, webhook_secret, bot_username, bot_display_name, allowed_chats_json, last_offset, last_poll_at, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel) DO UPDATE SET
                    enabled=excluded.enabled,
                    token=excluded.token,
                    bot_username=excluded.bot_username,
                    bot_display_name=excluded.bot_display_name,
                    allowed_chats_json=excluded.allowed_chats_json,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (
                    channel,
                    1 if enabled else 0,
                    effective_token,
                    webhook_secret,
                    bot_username[:120],
                    bot_display_name[:120],
                    json.dumps(chats, ensure_ascii=False),
                    str(existing_dict.get("last_offset") or ""),
                    int(existing_dict.get("last_poll_at") or 0),
                    last_error,
                    now,
                ),
            )
        return next(item for item in self.list_bot_configs() if item["channel"] == channel)

    def delete_bot_config(self, channel: str) -> None:
        if channel not in {"telegram", "rubika"}:
            raise ValueError("کانال ربات معتبر نیست.")
        with self._db(write=True) as conn:
            conn.execute("DELETE FROM bot_configs WHERE channel=?", (channel,))

    def _http_json(self, url: str, payload: dict[str, Any] | None = None, timeout: int = 12) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method="POST" if data is not None else "GET",
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _download_bytes(self, url: str, timeout: int = 25) -> bytes:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            chunks: list[bytes] = []
            total = 0
            while chunk := resp.read(256 * 1024):
                total += len(chunk)
                if total > MAX_MEDIA_BYTES:
                    raise ValueError("file exceeds limit")
                chunks.append(chunk)
            return b"".join(chunks)

    def _verify_bot_token(self, channel: str, token: str) -> dict[str, str]:
        if channel == "telegram":
            res = self._http_json(f"https://api.telegram.org/bot{token}/getMe")
            if not res.get("ok") or not isinstance(res.get("result"), dict):
                raise RuntimeError("اتصال به ربات تلگرام برقرار نشد؛ توکن را بررسی کنید.")
            # Prefer polling compatibility unless user explicitly switches later.
            try:
                self._http_json(f"https://api.telegram.org/bot{token}/deleteWebhook", {"drop_pending_updates": False}, timeout=8)
            except Exception:
                pass
            bot = res["result"]
            return {
                "username": str(bot.get("username") or ""),
                "name": str(bot.get("first_name") or bot.get("username") or "ربات تلگرام"),
            }
        # Rubika Bot API v3
        res = self._http_json(f"https://botapi.rubika.ir/v3/{token}/getMe", {})
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        bot = data.get("bot") if isinstance(data.get("bot"), dict) else data
        if res.get("status") not in (None, "OK", "ok", 200, True) and not bot:
            raise RuntimeError("اتصال به ربات روبیکا برقرار نشد؛ توکن را بررسی کنید.")
        return {
            "username": str(bot.get("username") or bot.get("bot_id") or ""),
            "name": str(bot.get("bot_title") or bot.get("first_name") or bot.get("name") or "ربات روبیکا"),
        }

    def _cache_telegram_avatar(self, token: str, tg_user_id: str) -> str:
        if not token or not tg_user_id:
            return ""
        avatar_name = f"{tg_user_id}.jpg"
        try:
            target = self.media_target_path("_tg_avatars", avatar_name)
        except ValueError:
            return ""
        try:
            if target.is_file() and (time.time() - target.stat().st_mtime) < 12 * 3600:
                return f"_tg_avatars/{avatar_name}"
        except OSError:
            pass
        try:
            photos = self._http_json(
                f"https://api.telegram.org/bot{token}/getUserProfilePhotos",
                {"user_id": int(tg_user_id) if tg_user_id.lstrip("-").isdigit() else tg_user_id, "limit": 1},
                timeout=8,
            )
            photo_sets = (photos.get("result") or {}).get("photos") or []
            if not photo_sets:
                return ""
            sizes = photo_sets[0]
            file_id = str((sizes[-1] if isinstance(sizes, list) and sizes else {}).get("file_id") or "")
            if not file_id:
                return ""
            fmeta = self._http_json(f"https://api.telegram.org/bot{token}/getFile", {"file_id": file_id}, timeout=8)
            fpath = str(((fmeta.get("result") or {}).get("file_path")) or "")
            if not fpath:
                return ""
            raw = self._download_bytes(f"https://api.telegram.org/file/bot{token}/{fpath}", timeout=15)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            target.write_bytes(raw)
            os.chmod(target, 0o640)
            self.sync_media(target)
            return f"_tg_avatars/{avatar_name}"
        except Exception:
            return ""

    def _telegram_download_media(self, token: str, msg_id: str, msg: dict[str, Any]) -> list[dict[str, Any]]:
        if not token:
            return []
        candidates: list[tuple[str, str, str]] = []
        if isinstance(msg.get("photo"), list) and msg["photo"]:
            best = msg["photo"][-1]
            if isinstance(best, dict) and best.get("file_id"):
                candidates.append((str(best["file_id"]), f"tg-photo-{best.get('file_unique_id', 'img')}.jpg", "image/jpeg"))
        for key, default_name in (("video", "video.mp4"), ("audio", "audio.mp3"), ("voice", "voice.ogg"), ("document", "document")):
            part = msg.get(key)
            if isinstance(part, dict) and part.get("file_id"):
                size = int(part.get("file_size") or 0)
                if size <= MAX_MEDIA_BYTES:
                    candidates.append((
                        str(part["file_id"]),
                        str(part.get("file_name") or default_name),
                        str(part.get("mime_type") or ""),
                    ))
        saved: list[dict[str, Any]] = []
        for file_id, fname, mtype in candidates[:3]:
            try:
                fmeta = self._http_json(f"https://api.telegram.org/bot{token}/getFile", {"file_id": file_id}, timeout=10)
                fpath = str(((fmeta.get("result") or {}).get("file_path")) or "")
                if not fpath:
                    continue
                if "." not in Path(fname).name and "." in fpath:
                    fname = f"{fname}{Path(fpath).suffix}"
                raw = self._download_bytes(f"https://api.telegram.org/file/bot{token}/{fpath}", timeout=25)
                item = self.save_uploaded_bytes(msg_id, fname, raw, mime_type=mtype)
                if item:
                    saved.append(item)
            except Exception:
                continue
        return saved

    def ingest_telegram_update(self, update: dict[str, Any], token: str = "", allowed_chats: list[str] | None = None) -> dict[str, Any] | None:
        if not isinstance(update, dict):
            return None
        msg = update.get("message") or update.get("channel_post") or update.get("edited_message")
        if not isinstance(msg, dict):
            return None
        sender_obj = msg.get("from") if isinstance(msg.get("from"), dict) else {}
        if sender_obj.get("is_bot"):
            return None
        chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        chat_id = str(chat.get("id") or "")
        chat_type = str(chat.get("type") or "private")
        chat_username = str(chat.get("username") or "")
        if allowed_chats:
            normalized_allowed = {c.lstrip("@").lower() for c in allowed_chats}
            if chat_id.lower() not in normalized_allowed and chat_username.lower() not in normalized_allowed:
                return None

        tg_msg_id = str(msg.get("message_id") or "")
        if not chat_id or not tg_msg_id:
            return None

        text = str(msg.get("text") or msg.get("caption") or "").strip()
        has_media = any(msg.get(k) for k in ("photo", "video", "audio", "voice", "document"))
        if not text and not has_media:
            return None

        dedup_key = f"telegram:{chat_id}:{tg_msg_id}"
        new_id = str(uuid.uuid4())
        attachments = self._telegram_download_media(token, new_id, msg) if has_media else []

        tg_uid = str(sender_obj.get("id") or chat_id)
        sender_name = " ".join(part for part in (str(sender_obj.get("first_name") or "").strip(), str(sender_obj.get("last_name") or "").strip()) if part) or str(chat.get("title") or sender_obj.get("username") or tg_uid)
        sender_username = str(sender_obj.get("username") or "")
        avatar_rel = self._cache_telegram_avatar(token, tg_uid) if sender_obj.get("id") else ""

        chat_title = str(chat.get("title") or chat_username or "").strip()
        if chat_type == "private":
            source_label = "ربات تلگرام (ارسال مستقیم)"
        elif chat_title:
            source_label = f"تلگرام · {chat_title}"
        else:
            source_label = "گروه تلگرام تحریریه"

        # Forward attribution
        forward_origin = ""
        fo = msg.get("forward_origin") if isinstance(msg.get("forward_origin"), dict) else {}
        if fo:
            fchat = fo.get("chat") or fo.get("sender_chat") or {}
            fuser = fo.get("sender_user") or {}
            forward_origin = str(fchat.get("title") or fuser.get("first_name") or fo.get("sender_user_name") or "")
        elif isinstance(msg.get("forward_from_chat"), dict):
            forward_origin = str(msg["forward_from_chat"].get("title") or "")
        elif isinstance(msg.get("forward_from"), dict):
            fuser = msg["forward_from"]
            forward_origin = " ".join(p for p in (str(fuser.get("first_name") or ""), str(fuser.get("last_name") or "")) if p)
        elif msg.get("forward_sender_name"):
            forward_origin = str(msg.get("forward_sender_name"))

        # Reply linking if parent message already exists in SQLite
        reply_to_id = ""
        reply_obj = msg.get("reply_to_message") if isinstance(msg.get("reply_to_message"), dict) else {}
        if reply_obj and reply_obj.get("message_id"):
            parent_dedup = f"telegram:{chat_id}:{reply_obj['message_id']}"
            with self._db(write=False) as conn:
                parent_row = conn.execute("SELECT id FROM messages WHERE external_dedup_key=?", (parent_dedup,)).fetchone()
                if parent_row:
                    reply_to_id = str(parent_row["id"])

        created = int(msg.get("date") or time.time())
        result = self.post_message(
            message_id=new_id,
            sender_kind="telegram_dm" if chat_type == "private" else "telegram_group",
            sender_id=f"tg:{tg_uid}",
            sender_name=sender_name,
            sender_username=sender_username,
            sender_avatar=avatar_rel,
            source_key="telegram",
            source_label=source_label,
            source_meta={"chatId": chat_id, "chatType": chat_type, "chatTitle": chat_title, "messageId": tg_msg_id},
            body=text,
            reply_to_id=reply_to_id,
            forward_origin=forward_origin,
            attachments=attachments,
            external_dedup_key=dedup_key,
            created_at=created,
        )
        # Acknowledge direct private submissions silently cleanly
        if not result.get("duplicate") and chat_type == "private" and token:
            try:
                self._http_json(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    {"chat_id": chat_id, "text": "✅ پیام شما در گروه سوژه خبری استودیو ثبت شد.", "reply_to_message_id": int(tg_msg_id) if tg_msg_id.isdigit() else None},
                    timeout=5,
                )
            except Exception:
                pass
        return result

    def ingest_rubika_update(self, update: dict[str, Any], token: str = "", allowed_chats: list[str] | None = None) -> dict[str, Any] | None:
        if not isinstance(update, dict):
            return None
        upd_type = str(update.get("type") or "")
        msg = update.get("new_message") if isinstance(update.get("new_message"), dict) else (update if update.get("message_id") else None)
        if not isinstance(msg, dict) or (upd_type and upd_type not in {"ReceiveMessage", "NewMessage", "new_message"} and not msg.get("message_id")):
            return None
        chat_id = str(update.get("chat_id") or msg.get("chat_id") or "")
        rubika_msg_id = str(msg.get("message_id") or "")
        if not chat_id or not rubika_msg_id:
            return None
        if allowed_chats and chat_id not in allowed_chats:
            return None

        text = str(msg.get("text") or "").strip()
        file_obj = msg.get("file") if isinstance(msg.get("file"), dict) else (msg.get("file_inline") if isinstance(msg.get("file_inline"), dict) else None)
        if not text and not file_obj:
            return None

        dedup_key = f"rubika:{chat_id}:{rubika_msg_id}"
        new_id = str(uuid.uuid4())
        attachments: list[dict[str, Any]] = []
        if file_obj and token:
            file_id = str(file_obj.get("file_id") or "")
            fname = str(file_obj.get("file_name") or file_obj.get("name") or "rubika-file")
            if file_id:
                try:
                    fres = self._http_json(f"https://botapi.rubika.ir/v3/{token}/getFile", {"file_id": file_id}, timeout=12)
                    fdata = fres.get("data") if isinstance(fres.get("data"), dict) else fres
                    dl_url = str(fdata.get("download_url") or "")
                    if dl_url.startswith("http"):
                        raw = self._download_bytes(dl_url, timeout=25)
                        saved = self.save_uploaded_bytes(new_id, fname, raw, mime_type=str(file_obj.get("mime_type") or ""))
                        if saved:
                            attachments.append(saved)
                except Exception:
                    pass

        sender_id = str(msg.get("sender_id") or chat_id)
        sender_name = str(msg.get("sender_name") or update.get("chat_title") or "کاربر روبیکا")
        chat_title = str(update.get("chat_title") or "").strip()
        source_label = f"روبیکا · {chat_title}" if chat_title else "ربات روبیکا"

        reply_to_id = ""
        if msg.get("reply_to_message_id"):
            parent_dedup = f"rubika:{chat_id}:{msg['reply_to_message_id']}"
            with self._db(write=False) as conn:
                prow = conn.execute("SELECT id FROM messages WHERE external_dedup_key=?", (parent_dedup,)).fetchone()
                if prow:
                    reply_to_id = str(prow["id"])

        return self.post_message(
            message_id=new_id,
            sender_kind="rubika_bot",
            sender_id=f"rubika:{sender_id}",
            sender_name=sender_name,
            source_key="rubika",
            source_label=source_label,
            source_meta={"chatId": chat_id, "messageId": rubika_msg_id, "chatTitle": chat_title},
            body=text,
            reply_to_id=reply_to_id,
            attachments=attachments,
            external_dedup_key=dedup_key,
            created_at=int(msg.get("time") or time.time()),
        )

    def poll_channel_once(self, channel: str) -> dict[str, Any]:
        cfg = self.get_bot_config(channel)
        if not cfg or not cfg.get("enabled") or not cfg.get("token"):
            return {"channel": channel, "ingested": 0, "skipped": True}
        token = str(cfg["token"])
        allowed_chats = parse_allowed_chats(json.loads(cfg.get("allowed_chats_json") or "[]"))
        offset = str(cfg.get("last_offset") or "")
        ingested = 0
        now = int(time.time())
        try:
            if channel == "telegram":
                payload: dict[str, Any] = {"limit": 50, "timeout": 0, "allowed_updates": ["message", "edited_message", "channel_post"]}
                if offset and offset.lstrip("-").isdigit():
                    payload["offset"] = int(offset)
                res = self._http_json(f"https://api.telegram.org/bot{token}/getUpdates", payload, timeout=12)
                if not res.get("ok"):
                    raise RuntimeError(str(res.get("description") or "Telegram getUpdates error"))
                updates = res.get("result") or []
                next_offset = offset
                for upd in updates:
                    uid = upd.get("update_id")
                    if isinstance(uid, int):
                        next_offset = str(uid + 1)
                    out = self.ingest_telegram_update(upd, token=token, allowed_chats=allowed_chats)
                    if out and not out.get("duplicate"):
                        ingested += 1
                with self._db(write=True) as conn:
                    conn.execute(
                        "UPDATE bot_configs SET last_offset=?, last_poll_at=?, last_error='' WHERE channel=?",
                        (next_offset, now, channel),
                    )
            elif channel == "rubika":
                payload = {"limit": 50}
                if offset:
                    payload["offset_id"] = offset
                res = self._http_json(f"https://botapi.rubika.ir/v3/{token}/getUpdates", payload, timeout=12)
                data = res.get("data") if isinstance(res.get("data"), dict) else res
                updates = data.get("updates") or []
                next_offset = str(data.get("next_offset_id") or offset)
                for upd in updates:
                    out = self.ingest_rubika_update(upd, token=token, allowed_chats=allowed_chats)
                    if out and not out.get("duplicate"):
                        ingested += 1
                with self._db(write=True) as conn:
                    conn.execute(
                        "UPDATE bot_configs SET last_offset=?, last_poll_at=?, last_error='' WHERE channel=?",
                        (next_offset, now, channel),
                    )
            return {"channel": channel, "ingested": ingested, "error": ""}
        except Exception as exc:
            err_text = str(exc)[:300]
            with self._db(write=True) as conn:
                conn.execute(
                    "UPDATE bot_configs SET last_poll_at=?, last_error=? WHERE channel=?",
                    (now, err_text, channel),
                )
            return {"channel": channel, "ingested": ingested, "error": err_text}

    def poll_all_once(self) -> list[dict[str, Any]]:
        if not self._poll_lock.acquire(blocking=False):
            return []
        try:
            results = []
            for ch in ("telegram", "rubika"):
                cfg = self.get_bot_config(ch)
                if cfg and cfg.get("enabled") and cfg.get("token"):
                    results.append(self.poll_channel_once(ch))
            return results
        finally:
            self._poll_lock.release()

    def start_poller(self, interval_seconds: float = 5.0) -> None:
        if self._poller_thread and self._poller_thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            lock_path = self.media_dir.parent / "newsroom-poller.lock"
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = lock_path.open("a", encoding="utf-8")
            try:
                try:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                except ImportError:
                    pass
                while not self._stop_event.wait(interval_seconds):
                    try:
                        self.poll_all_once()
                    except Exception:
                        pass
            finally:
                try:
                    handle.close()
                except Exception:
                    pass

        self._poller_thread = threading.Thread(target=_loop, name="newsroom-bot-poller", daemon=True)
        self._poller_thread.start()

    def stop_poller(self) -> None:
        self._stop_event.set()
