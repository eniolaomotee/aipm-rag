
import { describe, expect, it } from 'vitest';
import { followUpAnswer, sufficientAnswer } from './fixtures';
import { createMockClient } from './mockClient';
import { SCRUM_NOTICE } from './scrum';

const PLANNING =
  'Help me conduct sprint planning. Guide me through the sprint goal, capacity, backlog selection, task breakdown and sprint commitment.';
const STORY =
  'Help me write a user story with acceptance criteria. Guide me through the user role, goal, benefit and testable acceptance criteria.';

describe('Scrum guided workflows', () => {
  it('starts Sprint Planning with the sprint goal question', async () => {
    const client = createMockClient({ delayMs: 0 });

    const result = await client.ask(
      'Help me conduct sprint planning. Guide me through the sprint goal, capacity, backlog selection, task breakdown and sprint commitment.',
    );

    expect(result.answer).toContain('what is your sprint goal');
  });

  it('starts Daily Stand-up with the completed work question', async () => {
    const client = createMockClient({ delayMs: 0 });

    const result = await client.ask(
      'Help me prepare for a daily Scrum stand-up. Guide me through what I completed, what I will do next and any blockers.',
    );

    expect(result.answer).toContain(
      'What did you complete since your last stand-up?',
    );
  });

  it('starts Sprint Review by asking about completed work', async () => {
    const client = createMockClient({ delayMs: 0 });

    const result = await client.ask(
      'Help me conduct a sprint review. Guide me through completed work, the sprint goal, stakeholder feedback and next steps.',
    );

    expect(result.answer).toContain(
      'what work did your team complete',
    );
  });

  it('starts Sprint Retrospective by asking what went well', async () => {
    const client = createMockClient({ delayMs: 0 });

    const result = await client.ask(
      'Help me conduct a sprint retrospective. Guide me through what went well, what did not go well and what we should improve.',
    );

    expect(result.answer).toContain(
      'what went well during this sprint',
    );
  });

  it('starts the User Stories workflow', async () => {
    const client = createMockClient({ delayMs: 0 });

    const result = await client.ask(
      'Help me write a user story with acceptance criteria. Guide me through the user role, goal, benefit and testable acceptance criteria.',
    );

    expect(result.answer).toContain(
      'who is the user or person who needs this feature',
    );
  });
  it('returns to normal chat when the user asks an unrelated question', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    await client.ask(PLANNING, { conversationId: id });
    const charter = await client.ask('What does a project charter contain?', { conversationId: id });

    expect(charter.limitation).not.toBe(SCRUM_NOTICE);
    expect(charter.answer).toBe(followUpAnswer.answer);

    // Once left, the workflow does not come back for a plain reply.
    const later = await client.ask('Our goal is to ship the sign-in page', { conversationId: id });
    expect(later.limitation).not.toBe(SCRUM_NOTICE);
  });

  it('asks its questions in order and then ends', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    await client.ask(PLANNING, { conversationId: id });
    const second = await client.ask('Ship the sign-in page', { conversationId: id });
    const closing = await client.ask('Six tasks, about 30 hours', { conversationId: id });
    const after = await client.ask('Thanks', { conversationId: id });

    expect(second.answer).toContain('identify the team capacity');
    expect(closing.answer).toContain('That completes the Sprint Planning walkthrough');
    expect(closing.limitation).toBe(SCRUM_NOTICE);
    expect(after.limitation).not.toBe(SCRUM_NOTICE);
  });

  it.each([
    'What is sprint planning?',
    'What is the difference between a sprint review and a retrospective?',
    'What makes a good user story?',
    'How long should a daily stand-up be?',
  ])('answers an ordinary question as usual: %s', async (question) => {
    const client = createMockClient({ delayMs: 0 });

    const result = await client.ask(question);

    expect(result.limitation).not.toBe(SCRUM_NOTICE);
    expect(result.answer).toBe(sufficientAnswer.answer);
  });

  it('starts a different workflow from inside one', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    await client.ask(PLANNING, { conversationId: id });
    const story = await client.ask(STORY, { conversationId: id });
    const next = await client.ask('a student', { conversationId: id });

    expect(story.answer).toContain('who is the user or person who needs this feature');
    expect(next.answer).toContain('What does this user want to achieve?');
  });

  it('writes the story and acceptance criteria from what the user said', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    await client.ask(STORY, { conversationId: id });
    await client.ask('a student', { conversationId: id });
    await client.ask('export my answers as a PDF', { conversationId: id });
    const done = await client.ask('I can revise offline', { conversationId: id });

    expect(done.answer).toContain(
      'As a student, I want to export my answers as a PDF, so that I can revise offline.',
    );
    expect(done.answer).toContain('when they choose to export their answers as a PDF');
    expect(done.answer).toContain('then the student can revise offline');
    expect(done.answer).not.toContain('project manager');

    const after = await client.ask('What does a project charter contain?', { conversationId: id });
    expect(after.limitation).not.toBe(SCRUM_NOTICE);
  });

  it('follows a different story', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    await client.ask(STORY, { conversationId: id });
    await client.ask('An instructor', { conversationId: id });
    await client.ask('To see which students are behind.', { conversationId: id });
    const done = await client.ask('It helps me offer support early.', { conversationId: id });

    expect(done.answer).toContain(
      'As an instructor, I want to see which students are behind, so that I can offer support early.',
    );
    expect(done.answer).toContain('then the instructor can offer support early');
  });
});
