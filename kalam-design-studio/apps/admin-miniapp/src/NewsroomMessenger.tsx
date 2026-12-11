import { ChangeEvent, FormEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  AccessUser,
  NewsroomBotChannel,
  NewsroomMessage,
  NewsroomReactionKey,
  NewsroomSenderOption,
  manageNewsroomBots,
  manageNewsroomMessages,
} from "./api";

export type ForwardTarget = "editorial" | "create" | "video" | "publish";

const PERSIAN_DIGITS = ["۰", "۱", "۲", "۳", "۴", "۵", "۶", "۷", "۸", "۹"];
const toPersianDigits = (value: string) =>
  value.replace(/\d/g, (digit) => PERSIAN_DIGITS[Number(digit)] ?? digit);

const REACTIONS: Array<{ key: NewsroomReactionKey; emoji: string; label: string }> = [
  { key: "approve", emoji: "✅", label: "تایید" },
  { key: "needs_edit", emoji: "✏️", label: "نیاز به ویرایش" },
  { key: "urgent", emoji: "🔥", label: "فوری" },
  { key: "great", emoji: "🌟", label: "عالی" },
  { key: "cancel", emoji: "❌", label: "لغو" },
];

const SOURCE_FILTER_ITEMS: Array<{ key: string; label: string }> = [
  { key: "all", label: "همه مراجع" },
  { key: "manual", label: "ارسال دستی" },
  { key: "telegram", label: "تلگرام" },
  { key: "rubika", label: "روبیکا" },
  { key: "club", label: "باشگاه مخاطبان" },
  { key: "instagram_dm", label: "دایرکت اینستا" },
  { key: "instagram_comment", label: "کامنت اینستا" },
  { key: "news_seeker", label: "جستجوگر خبر" },
  { key: "editorial", label: "ویرایش متن AI" },
  { key: "create", label: "استودیو تصویر" },
];

function initialsForName(name: string): string {
  const clean = (name || "ک").trim();
  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return `${parts[0][0] ?? ""}${parts[1][0] ?? ""}`;
  return clean.slice(0, 2);
}

export function UserAvatar({
  avatarUrl,
  name,
  size = 36,
}: {
  avatarUrl?: string;
  name: string;
  size?: number;
}) {
  const [broken, setBroken] = useState(false);
  useEffect(() => {
    setBroken(false);
  }, [avatarUrl]);
  if (avatarUrl && !broken) {
    return (
      <img
        alt={name}
        className="nm-avatar-img"
        onError={() => setBroken(true)}
        src={avatarUrl}
        style={{ width: size, height: size }}
      />
    );
  }
  return (
    <span
      aria-hidden="true"
      className="nm-avatar-fallback"
      style={{ width: size, height: size, fontSize: Math.max(11, Math.round(size * 0.38)) }}
    >
      {initialsForName(name)}
    </span>
  );
}

function formatMessageTime(ts: number): string {
  if (!ts) return "";
  try {
    return new Intl.DateTimeFormat("fa-IR", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(ts * 1000));
  } catch {
    return "";
  }
}

export default function NewsroomMessenger({
  active,
  telegramInitData,
  currentUserId,
  isOwner,
  isAdmin,
  teamUsers,
  refreshSignal,
  onUnreadChange,
  onForwardMessage,
}: {
  active: boolean;
  telegramInitData?: string;
  currentUserId: string;
  isOwner: boolean;
  isAdmin: boolean;
  teamUsers: AccessUser[];
  refreshSignal: number;
  onUnreadChange: (unreadCount: number) => void;
  onForwardMessage: (message: NewsroomMessage, target: ForwardTarget) => Promise<void> | void;
}) {
  const [messages, setMessages] = useState<NewsroomMessage[]>([]);
  const [senders, setSenders] = useState<NewsroomSenderOption[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Filters
  const [sourceFilter, setSourceFilter] = useState("all");
  const [senderFilter, setSenderFilter] = useState("all");
  const [searchQuery, setSearchQuery] = useState("");

  // Composer
  const [showTitleInput, setShowTitleInput] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [bodyDraft, setBodyDraft] = useState("");
  const [replyTo, setReplyTo] = useState<NewsroomMessage | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [openForwardId, setOpenForwardId] = useState("");
  const [forwardBusyId, setForwardBusyId] = useState("");
  const [highlightedId, setHighlightedId] = useState("");
  const [lightboxImage, setLightboxImage] = useState<{ url: string; filename: string } | null>(null);

  // Bot Connectors (owner-only)
  const [botPanelOpen, setBotPanelOpen] = useState(false);
  const [bots, setBots] = useState<NewsroomBotChannel[]>([]);
  const [botBusy, setBotBusy] = useState(false);
  const [tgToken, setTgToken] = useState("");
  const [tgEnabled, setTgEnabled] = useState(true);
  const [tgAllowedChats, setTgAllowedChats] = useState("");
  const [rkToken, setRkToken] = useState("");
  const [rkEnabled, setRkEnabled] = useState(true);
  const [rkAllowedChats, setRkAllowedChats] = useState("");

  const composerInputRef = useRef<HTMLTextAreaElement>(null);
  const feedEndRef = useRef<HTMLDivElement>(null);
  const latestSeqRef = useRef(0);

  const mergedSenders = useMemo(() => {
    const map = new Map<string, { id: string; name: string; kind: string }>();
    senders.forEach((s) => map.set(s.senderId, { id: s.senderId, name: s.senderName, kind: s.senderKind }));
    teamUsers
      .filter((u) => ["owner", "active"].includes(u.status))
      .forEach((u) => {
        if (!map.has(u.chatId)) {
          map.set(u.chatId, {
            id: u.chatId,
            name: u.displayName || (u.username ? `@${u.username}` : u.chatId),
            kind: "studio_user",
          });
        }
      });
    return Array.from(map.values());
  }, [senders, teamUsers]);

  async function loadMessages(markRead: boolean) {
    setLoading(true);
    setError("");
    try {
      const res = await manageNewsroomMessages(telegramInitData, "list", {
        limit: 50,
        sourceKey: sourceFilter,
        senderId: senderFilter,
        query: searchQuery.trim(),
        markRead,
      });
      if (!res) return;
      setMessages(res.messages);
      setHasMore(res.hasMore);
      setSenders(res.senders);
      latestSeqRef.current = res.latestSeq;
      onUnreadChange(res.unreadCount);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "بارگذاری پیام‌ها ناموفق بود.");
    } finally {
      setLoading(false);
    }
  }

  async function pollDelta() {
    if (!active || sending) return;
    try {
      const res = await manageNewsroomMessages(telegramInitData, "list", {
        limit: 50,
        sourceKey: sourceFilter,
        senderId: senderFilter,
        query: searchQuery.trim(),
        markRead: true,
      });
      if (!res) return;
      setMessages((current) => {
        if (
          current.length === res.messages.length &&
          current[current.length - 1]?.seq === res.messages[res.messages.length - 1]?.seq &&
          JSON.stringify(current.map((m) => m.reactions)) === JSON.stringify(res.messages.map((m) => m.reactions))
        ) {
          return current;
        }
        return res.messages;
      });
      setHasMore(res.hasMore);
      setSenders(res.senders);
      latestSeqRef.current = res.latestSeq;
      onUnreadChange(res.unreadCount);
    } catch {
      // Silent background sync error; manual refresh remains available.
    }
  }

  async function loadOlder() {
    if (!messages.length || loadingMore) return;
    setLoadingMore(true);
    try {
      const oldestSeq = messages[0].seq;
      const res = await manageNewsroomMessages(telegramInitData, "list", {
        beforeSeq: oldestSeq,
        limit: 50,
        sourceKey: sourceFilter,
        senderId: senderFilter,
        query: searchQuery.trim(),
        markRead: false,
      });
      if (!res) return;
      setMessages((current) => {
        const seen = new Set(current.map((m) => m.id));
        const older = res.messages.filter((m) => !seen.has(m.id));
        return [...older, ...current];
      });
      setHasMore(res.hasMore);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "دریافت پیام‌های قدیمی‌تر ناموفق بود.");
    } finally {
      setLoadingMore(false);
    }
  }

  async function loadBots() {
    if (!isOwner) return;
    try {
      const res = await manageNewsroomBots(telegramInitData, "list");
      if (!res?.bots) return;
      setBots(res.bots);
      const tg = res.bots.find((b) => b.channel === "telegram");
      if (tg) {
        setTgEnabled(tg.enabled);
        setTgAllowedChats(tg.allowedChats.join(", "));
      }
      const rk = res.bots.find((b) => b.channel === "rubika");
      if (rk) {
        setRkEnabled(rk.enabled);
        setRkAllowedChats(rk.allowedChats.join(", "));
      }
    } catch {
      // Ignored until owner opens panel explicitly.
    }
  }

  useEffect(() => {
    if (!active) return;
    void loadMessages(true).then(() => {
      window.setTimeout(() => feedEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }), 80);
    });
    if (isOwner && botPanelOpen) void loadBots();
  }, [active, sourceFilter, senderFilter, refreshSignal]);

  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => {
      void pollDelta();
    }, 4500);
    return () => window.clearInterval(timer);
  }, [active, sourceFilter, senderFilter, searchQuery]);

  async function handleSend(event: FormEvent) {
    event.preventDefault();
    if (!titleDraft.trim() && !bodyDraft.trim() && !files.length) return;
    setSending(true);
    setError("");
    setNotice("");
    try {
      const res = await manageNewsroomMessages(telegramInitData, "send", {
        title: titleDraft.trim(),
        body: bodyDraft.trim(),
        replyToId: replyTo?.id ?? "",
        files,
      });
      if (res?.message) {
        setMessages((current) => [...current.filter((m) => m.id !== res.message.id), res.message]);
        latestSeqRef.current = Math.max(latestSeqRef.current, res.message.seq);
      }
      setTitleDraft("");
      setShowTitleInput(false);
      setBodyDraft("");
      setReplyTo(null);
      setFiles([]);
      onUnreadChange(0);
      window.setTimeout(() => feedEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }), 60);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ارسال پیام ناموفق بود.");
    } finally {
      setSending(false);
    }
  }

  async function handleReact(messageId: string, reaction: NewsroomReactionKey) {
    try {
      const res = await manageNewsroomMessages(telegramInitData, "react", { messageId, reaction });
      if (res?.message) {
        setMessages((current) => current.map((m) => (m.id === messageId ? res.message : m)));
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ثبت واکنش ناموفق بود.");
    }
  }

  async function handleDelete(messageId: string) {
    if (!window.confirm("این پیام از گروه سوژه خبری حذف شود؟")) return;
    try {
      await manageNewsroomMessages(telegramInitData, "delete", { messageId });
      setMessages((current) => current.filter((m) => m.id !== messageId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "حذف پیام ناموفق بود.");
    }
  }

  async function saveBot(channel: "telegram" | "rubika") {
    setBotBusy(true);
    setError("");
    setNotice("");
    try {
      const token = channel === "telegram" ? tgToken : rkToken;
      const enabled = channel === "telegram" ? tgEnabled : rkEnabled;
      const allowedChats = channel === "telegram" ? tgAllowedChats : rkAllowedChats;
      const res = await manageNewsroomBots(telegramInitData, "save", {
        channel,
        token,
        enabled,
        allowedChats,
      });
      if (res?.bots) setBots(res.bots);
      if (channel === "telegram") setTgToken("");
      else setRkToken("");
      setNotice(`اتصال ${channel === "telegram" ? "ربات تلگرام" : "ربات روبیکا"} ذخیره و بررسی شد.`);
      void loadMessages(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ثبت ربات ناموفق بود.");
    } finally {
      setBotBusy(false);
    }
  }

  async function pollNow() {
    setBotBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await manageNewsroomBots(telegramInitData, "poll_now");
      if (res?.bots) setBots(res.bots);
      await loadMessages(true);
      setNotice("دریافت فوری پیام‌های تلگرام و روبیکا انجام شد.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "بررسی پیام‌های جدید ناموفق بود.");
    } finally {
      setBotBusy(false);
    }
  }

  async function removeBot(channel: "telegram" | "rubika") {
    if (!window.confirm(`اتصال ربات ${channel === "telegram" ? "تلگرام" : "روبیکا"} حذف شود؟`)) return;
    setBotBusy(true);
    try {
      const res = await manageNewsroomBots(telegramInitData, "delete", { channel });
      if (res?.bots) setBots(res.bots);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "حذف اتصال ربات ناموفق بود.");
    } finally {
      setBotBusy(false);
    }
  }

  function jumpToMessage(targetId: string) {
    const el = document.getElementById(`newsroom-msg-${targetId}`);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      setHighlightedId(targetId);
      window.setTimeout(() => setHighlightedId((prev) => (prev === targetId ? "" : prev)), 1800);
    }
  }

  function addMention(user: AccessUser) {
    const tag = `@${user.username || user.displayName || user.chatId} `;
    setBodyDraft((current) => `${current}${current && !current.endsWith(" ") && !current.endsWith("\n") ? " " : ""}${tag}`);
    composerInputRef.current?.focus();
  }

  const tgBot = bots.find((b) => b.channel === "telegram");
  const rkBot = bots.find((b) => b.channel === "rubika");

  return (
    <section className={`card newsroom-messenger ${active ? "" : "tab-hidden"}`} aria-label="گروه سوژه خبری">
      <div className="nm-header">
        <div>
          <h2>گروه سوژه خبری</h2>
          <p className="hint">اتاق مشترک دریافت سوژه از تلگرام، روبیکا، اینستاگرام، باشگاه مخاطبان و جستجوگر خبر</p>
        </div>
        <div className="nm-header-actions">
          <button
            className="secondary"
            disabled={loading}
            onClick={() => void loadMessages(true)}
            type="button"
          >
            {loading ? "همگام‌سازی…" : "به‌روزرسانی"}
          </button>
          {isOwner && (
            <button
              className={botPanelOpen ? "primary" : "secondary"}
              onClick={() => {
                const next = !botPanelOpen;
                setBotPanelOpen(next);
                if (next) void loadBots();
              }}
              type="button"
            >
              ربات‌های دریافت خبر
            </button>
          )}
        </div>
      </div>

      {isOwner && botPanelOpen && (
        <section className="nm-bot-panel">
          <div className="nm-bot-panel-head">
            <div>
              <h3>اتصال ربات‌های دریافت خودکار خبر</h3>
              <p className="hint">توکن ربات‌ها فقط توسط مدیر اصلی تنظیم می‌شود و پس از ذخیره مخفی می‌ماند.</p>
            </div>
            <button className="secondary" disabled={botBusy} onClick={() => void pollNow()} type="button">
              {botBusy ? "در حال بررسی…" : "دریافت فوری پیام‌ها"}
            </button>
          </div>

          <div className="nm-bot-grid">
            <article className="nm-bot-card">
              <div className="nm-bot-title">
                <b>ربات تلگرام گروه تحریریه</b>
                <span className={`nm-bot-status ${tgBot?.configured && tgBot.enabled ? "online" : ""}`}>
                  {tgBot?.configured ? (tgBot.enabled ? `فعال · @${tgBot.botUsername || "bot"}` : "غیرفعال") : "تنظیم‌نشده"}
                </span>
              </div>
              {tgBot?.maskedToken && <small className="hint" dir="ltr">Token: {tgBot.maskedToken}</small>}
              {tgBot?.lastError && <p className="error">{tgBot.lastError}</p>}
              <label>
                توکن ربات تلگرام
                <input
                  autoComplete="new-password"
                  dir="ltr"
                  placeholder={tgBot?.configured ? "برای تغییر توکن جدید وارد کنید" : "123456:ABC-DEF..."}
                  type="password"
                  value={tgToken}
                  onChange={(e) => setTgToken(e.target.value)}
                />
              </label>
              <label>
                فیلتر Chat ID گروه/کانال (اختیاری)
                <input
                  dir="ltr"
                  placeholder="مثلاً -1001234567890 (خالی = همه گروه‌ها و پی‌وی ربات)"
                  value={tgAllowedChats}
                  onChange={(e) => setTgAllowedChats(e.target.value)}
                />
              </label>
              <label className="nm-checkbox">
                <input checked={tgEnabled} onChange={(e) => setTgEnabled(e.target.checked)} type="checkbox" />
                <span>دریافت خودکار فعال باشد</span>
              </label>
              <div className="choices">
                <button className="primary" disabled={botBusy || (!tgBot?.configured && !tgToken.trim())} onClick={() => void saveBot("telegram")} type="button">
                  ذخیره ربات تلگرام
                </button>
                {tgBot?.configured && (
                  <button className="link-button" disabled={botBusy} onClick={() => void removeBot("telegram")} type="button">
                    حذف اتصال
                  </button>
                )}
              </div>
            </article>

            <article className="nm-bot-card">
              <div className="nm-bot-title">
                <b>ربات روبیکا (Bot API v3)</b>
                <span className={`nm-bot-status ${rkBot?.configured && rkBot.enabled ? "online" : ""}`}>
                  {rkBot?.configured ? (rkBot.enabled ? `فعال · ${rkBot.botDisplayName || rkBot.botUsername || "روبیکا"}` : "غیرفعال") : "تنظیم‌نشده"}
                </span>
              </div>
              {rkBot?.maskedToken && <small className="hint" dir="ltr">Token: {rkBot.maskedToken}</small>}
              {rkBot?.lastError && <p className="error">{rkBot.lastError}</p>}
              <label>
                توکن ربات روبیکا
                <input
                  autoComplete="new-password"
                  dir="ltr"
                  placeholder={rkBot?.configured ? "برای تغییر توکن جدید وارد کنید" : "توکن ربات از بات‌ساز روبیکا"}
                  type="password"
                  value={rkToken}
                  onChange={(e) => setRkToken(e.target.value)}
                />
              </label>
              <label>
                شناسه چت‌های مجاز (اختیاری)
                <input
                  dir="ltr"
                  placeholder="با کاما جدا کنید یا برای دریافت همه خالی بگذارید"
                  value={rkAllowedChats}
                  onChange={(e) => setRkAllowedChats(e.target.value)}
                />
              </label>
              <label className="nm-checkbox">
                <input checked={rkEnabled} onChange={(e) => setRkEnabled(e.target.checked)} type="checkbox" />
                <span>دریافت خودکار فعال باشد</span>
              </label>
              <div className="choices">
                <button className="primary" disabled={botBusy || (!rkBot?.configured && !rkToken.trim())} onClick={() => void saveBot("rubika")} type="button">
                  ذخیره ربات روبیکا
                </button>
                {rkBot?.configured && (
                  <button className="link-button" disabled={botBusy} onClick={() => void removeBot("rubika")} type="button">
                    حذف اتصال
                  </button>
                )}
              </div>
            </article>
          </div>
          <p className="hint nm-eitaa-note">
            توجه دربارهٔ ایتا: طبق بررسی API رسمی ایتا (eitaayar و developer.eitaa.com)، ایتا هنوز امکان خواندن پیام گروه‌ها یا webhook ورودی ارائه نمی‌دهد و به همین دلیل اتصال گروه ایتا فعلاً فعال نیست.
          </p>
        </section>
      )}

      <div className="nm-filters">
        <div className="nm-filter-row">
          <input
            className="nm-search"
            placeholder="جستجو در پیام‌ها، تیتر یا منبع…"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void loadMessages(true);
              }
            }}
          />
          <select
            aria-label="فیلتر بر اساس فرستنده"
            value={senderFilter}
            onChange={(e) => setSenderFilter(e.target.value)}
          >
            <option value="all">همه فرستنده‌ها</option>
            {mergedSenders.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          <button className="secondary" onClick={() => void loadMessages(true)} type="button">
            جستجو
          </button>
        </div>

        <div className="nm-source-pills" role="tablist" aria-label="فیلتر مرجع پیام">
          {SOURCE_FILTER_ITEMS.map((item) => (
            <button
              className={`nm-source-pill ${sourceFilter === item.key ? "active" : ""}`}
              key={item.key}
              onClick={() => setSourceFilter(item.key)}
              type="button"
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      {error && <p className="error">{error}</p>}
      {notice && <p className="hint">{notice}</p>}

      <div className="nm-feed">
        {hasMore && (
          <button className="secondary nm-load-older" disabled={loadingMore} onClick={() => void loadOlder()} type="button">
            {loadingMore ? "در حال دریافت…" : "نمایش پیام‌های قدیمی‌تر"}
          </button>
        )}

        {!loading && messages.length === 0 && (
          <div className="nm-empty">
            <b>هنوز سوژه یا پیامی با این فیلتر ثبت نشده است.</b>
            <p className="hint">از پایین یک خبر بفرستید یا از بخش‌های اینستاگرام، باشگاه مخاطبان، جستجوگر خبر و تلگرام/روبیکا محتوا ارسال کنید.</p>
          </div>
        )}

        {messages.map((msg) => {
          const canDelete = isAdmin || (msg.senderKind === "studio_user" && msg.senderId === currentUserId);
          return (
            <article
              className={`nm-message source-${msg.sourceKey} ${highlightedId === msg.id ? "highlighted" : ""}`}
              id={`newsroom-msg-${msg.id}`}
              key={msg.id}
            >
              <div className="nm-msg-head">
                <UserAvatar avatarUrl={msg.senderAvatar} name={msg.senderName} size={38} />
                <div className="nm-msg-author">
                  <div className="nm-msg-author-row">
                    <strong>{msg.senderName}</strong>
                    {msg.senderUsername && <small dir="ltr">@{msg.senderUsername.replace(/^@/, "")}</small>}
                  </div>
                  <div className="nm-msg-meta-row">
                    <span className={`nm-source-badge src-${msg.sourceKey}`}>{msg.sourceLabel}</span>
                    <time>{formatMessageTime(msg.createdAt)}</time>
                  </div>
                </div>
              </div>

              {msg.forwardOrigin && (
                <div className="nm-forward-origin">نقل‌قول / مبدا: {msg.forwardOrigin}</div>
              )}

              {msg.replyTo && (
                <button
                  className="nm-reply-quote"
                  onClick={() => jumpToMessage(msg.replyTo!.id)}
                  type="button"
                >
                  <b>در پاسخ به {msg.replyTo.senderName}</b>
                  <small>{msg.replyTo.snippet}</small>
                </button>
              )}

              {msg.title && <h3 className="nm-msg-title">{msg.title}</h3>}
              {msg.body && <p className="nm-msg-body">{msg.body}</p>}

              {msg.attachments.length > 0 && (
                <div className="nm-attachments">
                  {msg.attachments.map((att) =>
                    att.kind === "image" ? (
                      <button
                        className="nm-att-image-btn"
                        key={att.mediaId}
                        onClick={() => setLightboxImage({ url: att.url, filename: att.filename })}
                        type="button"
                      >
                        <img alt={att.filename} loading="lazy" src={att.url} />
                      </button>
                    ) : att.kind === "video" ? (
                      <video className="nm-att-video" controls key={att.mediaId} preload="metadata" src={att.url} />
                    ) : att.kind === "audio" ? (
                      <div className="nm-att-audio" key={att.mediaId}>
                        <small>{att.filename}</small>
                        <audio controls preload="metadata" src={att.url} />
                      </div>
                    ) : (
                      <a className="nm-att-file" download={att.filename} href={att.url} key={att.mediaId} rel="noreferrer" target="_blank">
                        📎 {att.filename}
                      </a>
                    ),
                  )}
                </div>
              )}

              <div className="nm-actions-bar">
                <div className="nm-reactions">
                  {REACTIONS.map((rx) => {
                    const stat = msg.reactions?.[rx.key];
                    const count = stat?.count ?? 0;
                    const activeRx = Boolean(stat?.reactedByMe);
                    const usersTip = stat?.users?.length ? `${rx.label}: ${stat.users.join("، ")}` : rx.label;
                    return (
                      <button
                        className={`nm-rx-btn ${activeRx ? "reacted" : ""} ${count > 0 ? "has-count" : ""}`}
                        key={rx.key}
                        onClick={() => void handleReact(msg.id, rx.key)}
                        title={usersTip}
                        type="button"
                      >
                        <span aria-hidden="true">{rx.emoji}</span>
                        <span className="nm-rx-label">{rx.label}</span>
                        {count > 0 && <b>{toPersianDigits(String(count))}</b>}
                      </button>
                    );
                  })}
                </div>

                <div className="nm-msg-tools">
                  <button
                    className="nm-tool-btn"
                    onClick={() => {
                      setReplyTo(msg);
                      composerInputRef.current?.focus();
                    }}
                    type="button"
                  >
                    ↩ ریپلای
                  </button>
                  <button
                    className={`nm-tool-btn ${openForwardId === msg.id ? "active" : ""}`}
                    onClick={() => setOpenForwardId((prev) => (prev === msg.id ? "" : msg.id))}
                    type="button"
                  >
                    ↪ فوروارد
                  </button>
                  {canDelete && (
                    <button
                      aria-label="حذف پیام"
                      className="nm-tool-btn danger"
                      onClick={() => void handleDelete(msg.id)}
                      type="button"
                    >
                      حذف
                    </button>
                  )}
                </div>
              </div>

              {openForwardId === msg.id && (
                <div className="nm-forward-menu" role="menu">
                  <span>ارسال مستقیم محتوای این پیام به بخش:</span>
                  <div className="nm-forward-targets">
                    {(
                      [
                        { key: "editorial", label: "ویرایش متن خبر" },
                        { key: "create", label: "ساخت تصویر" },
                        { key: "video", label: "ویدیوساز" },
                        { key: "publish", label: "انتشار سریع" },
                      ] as const
                    ).map((dest) => (
                      <button
                        className="secondary"
                        disabled={forwardBusyId === msg.id}
                        key={dest.key}
                        onClick={() => {
                          setForwardBusyId(msg.id);
                          Promise.resolve(onForwardMessage(msg, dest.key)).finally(() => {
                            setForwardBusyId("");
                            setOpenForwardId("");
                          });
                        }}
                        type="button"
                      >
                        {forwardBusyId === msg.id ? "در حال انتقال…" : dest.label}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </article>
          );
        })}
        <div ref={feedEndRef} />
      </div>

      <form className="nm-composer" onSubmit={(e) => void handleSend(e)}>
        {replyTo && (
          <div className="nm-composer-reply">
            <div>
              <b>پاسخ به {replyTo.senderName}</b>
              <small>{(replyTo.title || replyTo.body || "پیوست رسانه").slice(0, 90)}</small>
            </div>
            <button aria-label="لغو پاسخ" onClick={() => setReplyTo(null)} type="button">
              ×
            </button>
          </div>
        )}

        {showTitleInput && (
          <input
            className="nm-title-input"
            maxLength={240}
            placeholder="تیتر اختیاری سوژه یا خبر…"
            value={titleDraft}
            onChange={(e) => setTitleDraft(e.target.value)}
          />
        )}

        {files.length > 0 && (
          <div className="nm-composer-files">
            {files.map((file, idx) => (
              <span className="nm-file-chip" key={`${file.name}-${idx}`}>
                <small>{file.name}</small>
                <button
                  aria-label="حذف فایل"
                  onClick={() => setFiles((cur) => cur.filter((_, i) => i !== idx))}
                  type="button"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}

        {teamUsers.some((u) => ["owner", "active"].includes(u.status)) && bodyDraft.endsWith("@") && (
          <div className="nm-mention-bar">
            {teamUsers
              .filter((u) => ["owner", "active"].includes(u.status))
              .map((u) => (
                <button key={u.chatId} onClick={() => addMention(u)} type="button">
                  <UserAvatar avatarUrl={u.avatarUrl} name={u.displayName || u.chatId} size={22} />
                  <span>{u.displayName || (u.username ? `@${u.username}` : u.chatId)}</span>
                </button>
              ))}
          </div>
        )}

        <div className="nm-composer-row">
          <div className="nm-composer-tools">
            <button
              className={`nm-tool-circle ${showTitleInput ? "active" : ""}`}
              onClick={() => setShowTitleInput((v) => !v)}
              title="افزودن تیتر"
              type="button"
            >
              تیتر
            </button>
            <label className="nm-tool-circle" title="پیوست تصویر، ویدیو، صوت یا فایل">
              📎
              <input
                hidden
                multiple
                onChange={(e: ChangeEvent<HTMLInputElement>) => {
                  const picked = Array.from(e.target.files ?? []);
                  e.target.value = "";
                  if (picked.length) setFiles((cur) => [...cur, ...picked].slice(0, 10));
                }}
                type="file"
              />
            </label>
          </div>
          <textarea
            ref={composerInputRef}
            rows={2}
            placeholder="خبر، سوژه یا پیام خود را بنویسید… (برای منشن @ بزنید)"
            value={bodyDraft}
            onChange={(e) => setBodyDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                void handleSend(e);
              }
            }}
          />
          <button
            className="primary nm-send-btn"
            disabled={sending || (!titleDraft.trim() && !bodyDraft.trim() && !files.length)}
            type="submit"
          >
            {sending ? "…" : "ارسال"}
          </button>
        </div>
      </form>

      {lightboxImage && (
        <div className="image-lightbox" role="dialog" aria-modal="true" onClick={() => setLightboxImage(null)}>
          <figure onClick={(e) => e.stopPropagation()}>
            <button onClick={() => setLightboxImage(null)} type="button">×</button>
            <img alt={lightboxImage.filename} src={lightboxImage.url} />
            <figcaption>{lightboxImage.filename}</figcaption>
          </figure>
        </div>
      )}
    </section>
  );
}
