import test from 'node:test';
import assert from 'node:assert/strict';
import { engagementMediaIsVideo, isEngagementSystemEvent } from '../src/engagement-events.ts';

test('legacy callbacks captured in the HAR never become selectable conversations', () => {
  for (const eventType of ['follow_status', 'list_stories', 'send_message', 'send_image', 'messaging_seen', 'conversation_conversations', 'action.send_generic_template', 'profile_result']) {
    assert.equal(isEngagementSystemEvent({ eventType }), true, eventType);
  }
});

test('real text, attachment-only, outgoing and postback messages retain their conversation', () => {
  for (const eventType of ['messaging', 'messaging_postbacks', 'comment', 'comments', 'story_reply']) {
    assert.equal(isEngagementSystemEvent({ eventType }), false, eventType);
  }
});

test('signed story videos use the file parameter even when more query parameters follow it', () => {
  assert.equal(engagementMediaIsVideo('/studio/api/engagement/media?event=test&file=media-0123456789abcdef.mp4&expires=100&signature=test'), true);
  assert.equal(engagementMediaIsVideo('https://example.test/story.webm?expires=100'), true);
  assert.equal(engagementMediaIsVideo('/studio/api/engagement/media?file=thumbnail-0123456789abcdef.jpg&expires=100'), false);
  assert.equal(engagementMediaIsVideo(undefined), false);
});
