/** Provider receipts and action results belong to metadata, never to a chat. */
const systemEvents = new Set([
  "follow_status", "list_stories", "list_story", "list_posts", "list_post",
  "send_message", "send_image", "send_attachment", "send_generic_template", "reply_comment",
  "messaging_seen", "messaging_deliveries", "message_reactions", "conversation_conversations",
  "show_profile", "profile", "profile_result", "user_profile",
]);

export function isEngagementSystemEvent(item: { eventType?: string }): boolean {
  const event = (item.eventType ?? "").toLowerCase();
  return event.startsWith("action.") || systemEvents.has(event);
}

export function engagementMediaIsVideo(value?: string): boolean {
  if (!value) return false;
  try {
    const url = new URL(value, "https://studio.invalid");
    return /\.(mp4|mov|webm|m4v)$/i.test(url.searchParams.get("file") || url.pathname);
  } catch {
    return false;
  }
}
