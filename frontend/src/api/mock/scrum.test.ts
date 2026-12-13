
import { describe, expect, it } from 'vitest';
import { createMockClient } from './mockClient';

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

    await client.ask(
      'Help me conduct sprint planning. Guide me through the sprint goal, capacity, backlog selection, task breakdown and sprint commitment.',
      { conversationId: id },
    );

    const result = await client.ask(
      'What does a project charter contain?',
      { conversationId: id },
    );

    expect(result.answer).not.toContain('what is your sprint goal');
  });
});
