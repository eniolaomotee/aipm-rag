import { describe, expect, it } from 'vitest';
import { parseAnswer, parseConversationDetail, parseWorkflows } from '../parse';
import { AssistantApiError, LEAVE_WORKFLOW, type AssistantAnswer } from '../types';
import { sufficientAnswer } from './fixtures';
import { createMockClient } from './mockClient';
import { MOCK_WORKFLOWS, WORKFLOW_NOTICE } from './scrum';

async function started(name: string) {
  const client = createMockClient({ delayMs: 0 });
  const { id } = await client.createConversation();
  const workflow = MOCK_WORKFLOWS.find((item) => item.name === name)!;
  const first = await client.ask(workflow.starter, { conversationId: id, workflow: name });
  const send = (message: string, extra: { workflow?: string } = {}) =>
    client.ask(message, { conversationId: id, ...extra });
  return { client, id, first, send };
}

describe('the mock’s guided workflows', () => {
  it('lists the workflows of the contract, and none when they are off', async () => {
    const listed = await createMockClient({ delayMs: 0 }).listWorkflows();
    expect(listed.map((workflow) => [workflow.name, workflow.steps])).toEqual([
      ['sprint_planning', 4],
      ['daily_standup', 3],
      ['sprint_review', 3],
      ['sprint_retrospective', 3],
      ['user_story', 3],
      ['project_schedule', 3],
    ]);
    // What the mock sends is what the page's parser accepts.
    expect(parseWorkflows({ workflows: listed })).toEqual(listed);

    expect(await createMockClient({ delayMs: 0, workflows: false }).listWorkflows()).toEqual([]);
  });

  it('starts with the first question: fixed text, no notice, step 1', async () => {
    const { first } = await started('sprint_planning');

    expect(first.basis).toBe('workflow');
    expect(first.answer).toContain('What is the sprint goal?');
    expect(first.limitation).toBeNull();
    expect(first.sources).toEqual([]);
    expect(first.insufficient_context).toBe(false);
    expect(first.workflow).toEqual({
      name: 'sprint_planning',
      title: 'Sprint planning',
      step: 1,
      steps: 4,
      question: first.answer,
      done: false,
    });
    expect(() => parseAnswer(structuredClone(first))).not.toThrow();
  });

  it('asks its questions in order and ends with the result built from the replies', async () => {
    const { send, client, id } = await started('daily_standup');

    const second = await send('Finished the login page');
    expect(second.workflow).toMatchObject({ step: 2, done: false, question: 'What will you work on next?' });
    expect(second.answer).toContain('What will you work on next?');
    expect(second.limitation).toBe(WORKFLOW_NOTICE);

    const third = await send('The password reset');
    expect(third.workflow).toMatchObject({ step: 3, done: false });

    const result = await send('Waiting on the email settings');
    expect(result.workflow).toEqual({
      name: 'daily_standup',
      title: 'Daily stand-up',
      step: 3,
      steps: 3,
      question: null,
      done: true,
    });
    expect(result.answer).toContain('Done: Finished the login page');
    expect(result.answer).toContain('Blockers: Waiting on the email settings');

    // It is over: the conversation is in no workflow and the next answer is an ordinary one.
    expect((await client.getConversation(id)).workflow).toBeNull();
    const after: AssistantAnswer = await send('And then');
    expect(after.workflow).toBeUndefined();
    expect(after.basis).not.toBe('workflow');
  });

  it('answers a question of the user’s own the ordinary way and stays on the same step', async () => {
    const { send, first } = await started('sprint_retrospective');

    const own = await send('What is a retrospective for?');
    expect(own.basis).not.toBe('workflow');
    expect(own.sources.length).toBeGreaterThan(0);
    expect(own.workflow).toEqual(first.workflow);

    expect((await send('The pairing sessions')).workflow).toMatchObject({ step: 2 });
  });

  it('leaves with "none" on a question, and with the route that asks nothing', async () => {
    const one = await started('sprint_review');
    const left = await one.send('What does a charter contain?', { workflow: LEAVE_WORKFLOW });
    expect(left.workflow).toBeUndefined();
    expect((await one.client.getConversation(one.id)).workflow).toBeNull();

    const two = await started('sprint_review');
    await two.client.leaveWorkflow(two.id);
    await two.client.leaveWorkflow(two.id);
    const detail = await two.client.getConversation(two.id);
    expect(detail.workflow).toBeNull();
    // Nothing was added to the thread by leaving.
    expect(detail.messages).toHaveLength(2);
    expect((await two.send('Carry on')).workflow).toBeUndefined();
  });

  it('says where a conversation stands when it is reopened', async () => {
    const { client, id, send } = await started('sprint_planning');
    await send('Ship the sign-in flow');

    const detail = await client.getConversation(id);
    expect(detail.workflow).toMatchObject({ name: 'sprint_planning', step: 2, steps: 4, done: false });
    expect(parseConversationDetail(structuredClone(detail)).workflow).toEqual(detail.workflow);
  });

  it('starts a different workflow from inside one, dropping the first', async () => {
    const { send } = await started('sprint_planning');
    const other = await send('Help me write a user story.', { workflow: 'user_story' });
    expect(other.workflow).toMatchObject({ name: 'user_story', step: 1, steps: 3 });
  });

  it('writes the user story from what the user said', async () => {
    const { send } = await started('user_story');
    await send('A student');
    await send('I want to save my answers');
    const story = await send('So that I can revise from them later');

    expect(story.answer).toContain('As a student, I want to save my answers, so that I can revise from them later.');
    expect(story.workflow?.done).toBe(true);
  });

  it('refuses an unknown workflow, one without a conversation, and any when they are off', async () => {
    const client = createMockClient({ delayMs: 0 });
    const { id } = await client.createConversation();

    await expect(client.ask('x', { conversationId: id, workflow: 'no_such' })).rejects.toMatchObject({
      code: 'workflow_not_found',
      status: 404,
    });
    await expect(client.ask('x', { workflow: 'user_story' })).rejects.toMatchObject({
      code: 'invalid_request',
      status: 422,
    });

    const off = createMockClient({ delayMs: 0, workflows: false });
    const conversation = await off.createConversation();
    await expect(off.ask('x', { conversationId: conversation.id, workflow: 'user_story' })).rejects.toBeInstanceOf(
      AssistantApiError,
    );
  });
});

describe('parsing what a workflow sends', () => {
  const state = { name: 'user_story', title: 'User story', step: 2, steps: 3, question: 'What next?', done: false };
  const answer = {
    ...sufficientAnswer,
    basis: 'workflow',
    sources: [],
    insufficient_context: false,
    evidence_level: 'none',
    workflow: state,
  };

  it('accepts a workflow answer, whose evidence level is "none" without declining', () => {
    expect(parseAnswer(answer).workflow).toEqual(state);
    // The same pair on a document answer is still refused.
    expect(() => parseAnswer({ ...answer, basis: 'documents', workflow: undefined })).toThrow(/not a valid answer/);
    // A connected tool's answer has the same pair.
    expect(() => parseAnswer({ ...answer, basis: 'connectors', workflow: undefined })).not.toThrow();
  });

  it.each([
    ['a step past the last', { ...state, step: 4 }],
    ['a step of zero', { ...state, step: 0 }],
    ['no question while in progress', { ...state, question: null }],
    ['done that is not true or false', { ...state, done: 'no' }],
    ['no name', { ...state, name: undefined }],
  ])('refuses %s', (_case, workflow) => {
    expect(() => parseAnswer({ ...answer, workflow })).toThrow(/not a valid answer/);
  });

  it('reads a finished state on a conversation as no workflow, and a missing one as unknown', () => {
    const base = { id: 'c', title: null, created_at: '2026-12-14T10:00:00Z', updated_at: '2026-12-14T10:00:00Z', message_count: 0, messages: [] };
    const finished = { ...state, step: 3, question: null, done: true };
    expect(parseConversationDetail({ ...base, workflow: finished }).workflow).toBeNull();
    expect(parseConversationDetail({ ...base, workflow: null }).workflow).toBeNull();
    expect(parseConversationDetail(base).workflow).toBeUndefined();
  });
});
