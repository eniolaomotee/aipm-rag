import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { parsePlanDraft, parseSavedSchedule, parseSavedSchedules } from './api/parse';
import { createMockClient } from './api/mock/mockClient';
import { computeSchedule } from './api/mock/schedule';
import { AssistantApiError } from './api/types';
import { REAL_PLAN_DRAFT } from './fixtures/planDraft';
import { jiraQuestion } from './lib/jiraQuestion';
import { blankDraft, isWeekend, loadDraft, nextId, readDraft, saveDraft, withHoliday, without } from './lib/scheduleDraft';
import { SchedulePage } from './pages/SchedulePage';
import { Root } from './Root';
import { PATHS } from './router';
import { clearSession } from './session';

type User = ReturnType<typeof userEvent.setup>;

function open(client = createMockClient({ delayMs: 0 })) {
  render(<SchedulePage client={client} />);
  return { user: userEvent.setup(), client };
}

async function fillTask(user: User, id: string, name: string, days: string, after = '') {
  await user.type(screen.getByLabelText(`Task ${id}`), name);
  await user.type(screen.getByLabelText(`Days for task ${id}`), days);
  if (after) await user.type(screen.getByLabelText(`Comes after (task ${id})`), after);
}

const chart = () => screen.findByRole('table', {}, { timeout: 8000 });

beforeEach(() => window.sessionStorage.clear());
afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
  window.history.replaceState(null, '', '/');
});

describe('the draft', () => {
  it('gives ids A to Z and then T27, skipping those in use', () => {
    expect(nextId([])).toBe('A');
    expect(nextId([{ id: 'A' }, { id: 'C' }])).toBe('B');
    const letters = [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'].map((id) => ({ id }));
    expect(nextId(letters)).toBe('T27');
    expect(nextId([...letters, { id: 'T27' }])).toBe('T28');
  });

  it('reads a draft into the tasks the scheduler takes', () => {
    const read = readDraft({
      start: '2026-01-05',
      holidays: [],
      tasks: [
        { id: 'A', name: '  Scope ', days: ' 3 ', after: '' },
        { id: 'B', name: 'Build', days: '5', after: 'a, A' },
      ],
    });
    expect(read).toEqual({
      tasks: [
        { id: 'A', name: 'Scope', duration_days: 3, depends_on: [] },
        { id: 'B', name: 'Build', duration_days: 5, depends_on: ['A'] },
      ],
    });
  });

  it('names the task and the field for each thing that stops it', () => {
    const read = readDraft({
      start: '',
      holidays: [],
      tasks: [
        { id: 'A', name: ' ', days: '0', after: 'A' },
        { id: 'B', name: 'Build', days: '2.5', after: 'X' },
        { id: 'C', name: 'Test', days: '366', after: '' },
      ],
    });
    if (!('problems' in read)) throw new Error('expected problems');
    expect(read.problems.map((problem) => problem.at ?? null)).toEqual([
      null,
      { id: 'A', field: 'name' },
      { id: 'A', field: 'days' },
      { id: 'A', field: 'after' },
      { id: 'B', field: 'days' },
      { id: 'B', field: 'after' },
      { id: 'C', field: 'days' },
    ]);
    expect(read.problems[5]!.message).toBe('Task B comes after “X”, which is not in the list.');
  });

  it('takes a removed task out of what the others come after', () => {
    const left = without(
      [
        { id: 'A', name: 'One', days: '1', after: '' },
        { id: 'B', name: 'Two', days: '1', after: 'A' },
        { id: 'C', name: 'Three', days: '1', after: 'a, B' },
      ],
      'A',
    );
    expect(left).toEqual([
      { id: 'B', name: 'Two', days: '1', after: '' },
      { id: 'C', name: 'Three', days: '1', after: 'B' },
    ]);
  });

  it('is kept for the tab, ignores what it cannot read, and goes at sign-out', () => {
    expect(loadDraft()).toBeNull();
    const draft = { start: '2026-01-05', tasks: [{ id: 'A', name: 'One', days: '1', after: '' }], holidays: [] };
    saveDraft(draft);
    expect(loadDraft()).toEqual(draft);
    window.sessionStorage.setItem('aipm.schedule.draft', '{"start":1}');
    expect(loadDraft()).toBeNull();
    saveDraft(draft);
    clearSession();
    expect(loadDraft()).toBeNull();
  });
});

describe('the Schedule page', () => {
  it('starts with one empty task and today as the start', () => {
    open();
    expect(screen.getByRole('heading', { name: 'Schedule and critical path' })).toBeInTheDocument();
    expect(screen.getByLabelText('Project starts')).toHaveValue(blankDraft().start);
    expect(within(screen.getByRole('list', { name: 'Tasks' })).getAllByRole('listitem')).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Remove task A' })).toBeDisabled();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('sends the typed tasks to the scheduler and draws what comes back', async () => {
    const { user, client } = open();
    const sent = vi.spyOn(client, 'computeSchedule');
    await user.clear(screen.getByLabelText('Project starts'));
    await user.type(screen.getByLabelText('Project starts'), '2026-01-05');
    await fillTask(user, 'A', 'Agree the scope', '3');
    await user.click(screen.getByRole('button', { name: 'Add a task' }));
    // The new row takes the cursor.
    expect(screen.getByLabelText('Task B')).toHaveFocus();
    await fillTask(user, 'B', 'Build it', '5', 'a');
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));

    const table = await chart();
    expect(sent).toHaveBeenCalledWith(
      '2026-01-05',
      [
        { id: 'A', name: 'Agree the scope', duration_days: 3, depends_on: [] },
        { id: 'B', name: 'Build it', duration_days: 5, depends_on: ['A'] },
      ],
      expect.anything(),
      [],
    );
    expect(within(table).getAllByRole('row')).toHaveLength(3);
    expect(within(table).getByRole('rowheader', { name: /^Build it/ })).toBeInTheDocument();
    expect(screen.getByText('8 working days')).toBeInTheDocument();
    expect(screen.getByText('Wednesday 14 January 2026')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Draw it again' })).toBeInTheDocument();
  });

  it('says what is missing without asking the server, and marks the fields', async () => {
    const { user, client } = open();
    const sent = vi.spyOn(client, 'computeSchedule');
    await user.type(screen.getByLabelText('Comes after (task A)'), 'Z');
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Task A needs a name.');
    expect(alert).toHaveTextContent('Task A needs a length in whole working days, from 1 to 365.');
    expect(alert).toHaveTextContent('Task A comes after “Z”, which is not in the list.');
    expect(screen.getByLabelText('Task A')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByLabelText('Days for task A')).toHaveAttribute('aria-invalid', 'true');
    expect(sent).not.toHaveBeenCalled();

    // Typing clears the complaint.
    await user.type(screen.getByLabelText('Task A'), 'Scope');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows the server’s own words when the tasks depend on each other', async () => {
    const { user } = open();
    await fillTask(user, 'A', 'One', '1', 'B');
    await user.click(screen.getByRole('button', { name: 'Add a task' }));
    await fillTask(user, 'B', 'Two', '1', 'A');
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(/depend on each other/);
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('says so when the scheduler cannot be reached, and can be tried again', async () => {
    const client = createMockClient({ delayMs: 0 });
    const call = vi.spyOn(client, 'computeSchedule');
    call.mockRejectedValueOnce(new AssistantApiError('network_error', 'down'));
    const { user } = open(client);
    await fillTask(user, 'A', 'One', '2');
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    expect(await chart()).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('fills in an example, and says when the chart is behind the fields', async () => {
    saveDraft({ ...blankDraft(), start: '2026-01-05' });
    const { user } = open();
    await user.click(screen.getByRole('button', { name: 'Fill in an example' }));
    expect(within(screen.getByRole('list', { name: 'Tasks' })).getAllByRole('listitem')).toHaveLength(7);
    expect(screen.getByLabelText('Comes after (task G)')).toHaveValue('E, F');
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    const table = await chart();
    expect(within(table).getAllByRole('row')).toHaveLength(8);
    expect(screen.queryByText(/changed the tasks since/)).not.toBeInTheDocument();

    await user.type(screen.getByLabelText('Days for task C'), '0');
    expect(screen.getByText(/You have changed the tasks since this was drawn\./)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Draw it again' }));
    // 3 + 5 + 80 + 4 + 1 on the critical path.
    expect(await screen.findByText('93 working days', {}, { timeout: 8000 })).toBeInTheDocument();
    expect(screen.queryByText(/changed the tasks since/)).not.toBeInTheDocument();
  }, 20_000);

  it('removes a task and its mentions, and starts over', async () => {
    const { user } = open();
    await user.click(screen.getByRole('button', { name: 'Fill in an example' }));
    await user.click(screen.getByRole('button', { name: 'Remove task F' }));
    expect(screen.queryByLabelText('Task F')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Comes after (task G)')).toHaveValue('E');

    // The freed letter is used again.
    await user.click(screen.getByRole('button', { name: 'Add a task' }));
    expect(screen.getByLabelText('Task F')).toHaveValue('');

    await user.click(screen.getByRole('button', { name: 'Start over' }));
    expect(within(screen.getByRole('list', { name: 'Tasks' })).getAllByRole('listitem')).toHaveLength(1);
    expect(screen.getByLabelText('Task A')).toHaveValue('');
  });

  it('keeps what was typed when the page is left and come back to', async () => {
    const first = render(<SchedulePage client={createMockClient({ delayMs: 0 })} />);
    const user = userEvent.setup();
    await fillTask(user, 'A', 'Agree the scope', '3');
    first.unmount();

    render(<SchedulePage client={createMockClient({ delayMs: 0 })} />);
    expect(screen.getByLabelText('Task A')).toHaveValue('Agree the scope');
    expect(screen.getByLabelText('Days for task A')).toHaveValue('3');
  });

  it('stops adding at sixty tasks', () => {
    const tasks = Array.from({ length: 60 }, (_, at) => ({ id: `T${at + 30}`, name: 'x', days: '1', after: '' }));
    saveDraft({ start: '2026-01-05', tasks, holidays: [] });
    open();
    expect(screen.getByRole('button', { name: 'Add a task' })).toBeDisabled();
  }, 20_000);
});

describe('the scheduler behind the page', () => {
  it('the mock answers as the scheduler does, and refuses in its words', async () => {
    const client = createMockClient({ delayMs: 0 });
    const tasks = [
      { id: 'A', name: 'One', duration_days: 2, depends_on: [] },
      { id: 'B', name: 'Two', duration_days: 3, depends_on: ['A'] },
    ];
    expect(await client.computeSchedule('2026-01-05', tasks)).toEqual(computeSchedule('2026-01-05', tasks));
    await expect(client.computeSchedule('2026-01-05', [{ ...tasks[0]!, duration_days: 0 }])).rejects.toMatchObject({
      code: 'invalid_schedule',
      message: 'tasks.0.duration_days: must be between 1 and 365',
    });
    await expect(client.computeSchedule('2026-01-05', [])).rejects.toMatchObject({ code: 'invalid_schedule' });
  });

  it('over HTTP, posts start_date and tasks and reads {schedule}', async () => {
    const tasks = [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }];
    const schedule = computeSchedule('2026-01-05', tasks);
    const fetched = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ schedule }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    const client = createHttpClient({ baseUrl: '/api' });
    expect(await client.computeSchedule('2026-01-05', tasks)).toEqual(schedule);
    const [url, init] = fetched.mock.calls[0]!;
    expect(String(url)).toBe('/api/schedules');
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({ start_date: '2026-01-05', tasks });
  });

  it('over HTTP, a refusal keeps the server’s message', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ error: { code: 'invalid_schedule', message: 'Two tasks have the id "B".', request_id: 'r1' } }), {
        status: 422,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    await expect(createHttpClient({ baseUrl: '/api' }).computeSchedule('2026-01-05', [])).rejects.toMatchObject({
      code: 'invalid_schedule',
      message: 'Two tasks have the id "B".',
    });
  });
});

describe('getting to the page', () => {
  it('is in the side panel and opens at /schedule', async () => {
    render(<Root client={createMockClient({ delayMs: 0 })} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('link', { name: 'Schedule' }, { timeout: 8000 }));
    expect(window.location.pathname).toBe(PATHS.schedule);
    expect(await screen.findByRole('heading', { name: 'Schedule and critical path' })).toBeInTheDocument();
  });
});

describe('sending the tasks to Jira', () => {
  async function drawExample(client: ReturnType<typeof createMockClient>, onAsk = vi.fn()) {
    saveDraft({ ...blankDraft(), start: '2026-01-05' });
    render(<SchedulePage client={client} onAsk={onAsk} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Fill in an example' }));
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    await chart();
    return { user, onAsk };
  }

  it('writes one line per task, with its dates, what it follows and whether it is critical', () => {
    const schedule = computeSchedule('2026-01-05', [
      { id: 'A', name: 'Scope', duration_days: 1, depends_on: [] },
      { id: 'B', name: 'Build', duration_days: 3, depends_on: ['A'] },
    ]);
    expect(jiraQuestion(schedule, 'DEMO')).toBe(
      [
        'Create these 2 tasks as issues in Jira project DEMO, one issue each, with the title as written and the details in brackets as the description:',
        '1. Scope (1 working day; 5 Jan 2026; on the critical path)',
        '2. Build (3 working days; 6 Jan 2026 to 8 Jan 2026; after Scope; on the critical path)',
      ].join('\n'),
    );
  });

  it('gives no question when the list is too long for one', () => {
    const tasks = Array.from({ length: 60 }, (_, at) => ({ id: `T${at}`, name: 'x'.repeat(120), duration_days: 1, depends_on: [] }));
    expect(jiraQuestion(computeSchedule('2026-01-05', tasks), 'DEMO')).toBeNull();
  });

  it('is not offered when the server has no Jira', async () => {
    await drawExample(createMockClient({ delayMs: 0, connectors: false }));
    await new Promise((done) => setTimeout(done, 30));
    expect(screen.queryByRole('heading', { name: 'Send these tasks to Jira' })).not.toBeInTheDocument();
  });

  it('points to the Account page when Jira is not connected', async () => {
    await drawExample(createMockClient({ delayMs: 0 }));
    expect(await screen.findByRole('heading', { name: 'Send these tasks to Jira' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Connect it on the Account page' })).toHaveAttribute('href', PATHS.account);
    expect(screen.queryByRole('button', { name: 'Send to Jira' })).not.toBeInTheDocument();
  });

  it('asks for a project key, then hands the question over', async () => {
    const { user, onAsk } = await drawExample(createMockClient({ delayMs: 0, connected: true }));
    await user.click(await screen.findByRole('button', { name: 'Send to Jira' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Give the project’s key');
    expect(onAsk).not.toHaveBeenCalled();

    await user.type(screen.getByLabelText('Jira project key'), 'demo');
    await user.click(screen.getByRole('button', { name: 'Send to Jira' }));
    expect(onAsk).toHaveBeenCalledTimes(1);
    const question = onAsk.mock.calls[0]![0] as string;
    expect(question).toMatch(/^Create these 7 tasks as issues in Jira project DEMO/);
    expect(question).toContain('7. Go live (1 working day; 2 Feb 2026; after Test, Train the users; on the critical path)');
  });

  it('is withdrawn while the chart is behind the fields', async () => {
    const { user } = await drawExample(createMockClient({ delayMs: 0, connected: true }));
    await screen.findByRole('button', { name: 'Send to Jira' });
    await user.type(screen.getByLabelText('Days for task C'), '0');
    expect(screen.queryByRole('button', { name: 'Send to Jira' })).not.toBeInTheDocument();
  });

  it('from the page, opens a new conversation whose answer waits to be confirmed', async () => {
    saveDraft({ ...blankDraft(), start: '2026-01-05' });
    window.history.replaceState(null, '', PATHS.schedule);
    render(<Root client={createMockClient({ delayMs: 0, connected: true })} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Fill in an example' }, { timeout: 8000 }));
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    await user.type(await screen.findByLabelText('Jira project key', {}, { timeout: 8000 }), 'DEMO');
    await user.click(screen.getByRole('button', { name: 'Send to Jira' }));

    expect(window.location.pathname).toBe(PATHS.ask);
    expect(await screen.findByRole('button', { name: 'Confirm' }, { timeout: 8000 })).toBeInTheDocument();
    expect(screen.getAllByText(/Create these 7 tasks as issues in Jira project DEMO/).length).toBeGreaterThan(0);
  }, 30_000);
});

describe('days off', () => {
  const tasks = [
    { id: 'A', name: 'One', duration_days: 3, depends_on: [] },
    { id: 'B', name: 'Two', duration_days: 2, depends_on: ['A'] },
  ];

  it('the mock skips them, keeps the day numbers, and lists those that applied', () => {
    const plain = computeSchedule('2026-01-05', tasks);
    // Tue 6 Jan is worked around; Sat 10 Jan and a day after the finish change nothing.
    const moved = computeSchedule('2026-01-05', tasks, ['2026-01-10', '2026-01-06', '2026-03-02']);
    expect(plain.finish_date).toBe('2026-01-09');
    expect(moved.finish_date).toBe('2026-01-12');
    expect(moved.duration_days).toBe(plain.duration_days);
    expect(moved.tasks.map((task) => [task.earliest_start, task.slack_days])).toEqual(plain.tasks.map((task) => [task.earliest_start, task.slack_days]));
    expect(moved.tasks[0]).toMatchObject({ start_date: '2026-01-05', finish_date: '2026-01-08' });
    expect(moved.holidays).toEqual(['2026-01-06']);
    expect(plain.holidays).toEqual([]);
    // A start on a day off moves to the next working day.
    expect(computeSchedule('2026-01-05', tasks, ['2026-01-05']).start_date).toBe('2026-01-06');
  });

  it('keeps the list unique and in date order, and knows a weekend', () => {
    expect(withHoliday(['2026-01-06'], '2026-01-01')).toEqual(['2026-01-01', '2026-01-06']);
    expect(withHoliday(['2026-01-06'], '2026-01-06')).toEqual(['2026-01-06']);
    expect(withHoliday([], 'soon')).toEqual([]);
    expect(isWeekend('2026-01-10')).toBe(true);
    expect(isWeekend('2026-01-09')).toBe(false);
  });

  it('reads a draft saved before days off existed', () => {
    window.sessionStorage.setItem('aipm.schedule.draft', JSON.stringify({ start: '2026-01-05', tasks: [{ id: 'A', name: 'One', days: '1', after: '' }] }));
    expect(loadDraft()).toMatchObject({ holidays: [] });
  });

  it('adds and removes them on the page, sends them, and the chart says which were left out', async () => {
    saveDraft({ ...blankDraft(), start: '2026-01-05' });
    const { user, client } = open();
    const sent = vi.spyOn(client, 'computeSchedule');
    await fillTask(user, 'A', 'One', '3');

    await user.click(screen.getByRole('button', { name: 'Add day off' }));
    expect(screen.getByText('Choose a date first.')).toBeInTheDocument();
    for (const date of ['2026-01-07', '2026-01-06', '2026-01-10']) {
      await user.type(screen.getByLabelText('A day off'), date);
      await user.click(screen.getByRole('button', { name: 'Add day off' }));
    }
    expect(screen.getByText(/It falls on a weekend/)).toBeInTheDocument();
    await user.type(screen.getByLabelText('A day off'), '2026-01-06');
    await user.click(screen.getByRole('button', { name: 'Add day off' }));
    expect(screen.getByText('That day is already in the list.')).toBeInTheDocument();

    const listed = () => within(screen.getByRole('list', { name: 'Days off' })).getAllByRole('listitem').map((item) => item.querySelector('time')?.textContent);
    expect(listed()).toEqual(['Tue 6 Jan 2026', 'Wed 7 Jan 2026', 'Sat 10 Jan 2026']);
    await user.click(screen.getByRole('button', { name: 'Remove Wed 7 Jan 2026' }));
    expect(listed()).toEqual(['Tue 6 Jan 2026', 'Sat 10 Jan 2026']);

    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    await chart();
    expect(sent.mock.calls[0]![3]).toEqual(['2026-01-06', '2026-01-10']);
    expect(screen.getByText('Thursday 8 January 2026')).toBeInTheDocument();
    expect(screen.getByText(/1 day off is left out: 6 Jan\./)).toBeInTheDocument();
  }, 20_000);

  it('says so when the server is from before days off', async () => {
    saveDraft({ start: '2026-01-05', tasks: [{ id: 'A', name: 'One', days: '2', after: '' }], holidays: ['2026-01-06'] });
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'computeSchedule').mockRejectedValueOnce(
      new AssistantApiError('invalid_schedule', 'Only start_date and tasks are accepted.', 422),
    );
    const { user } = open(client);
    await user.click(screen.getByRole('button', { name: 'Draw the schedule' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This server cannot take days off into account yet.');
  });

  it('over HTTP, sends holidays only when there are some, and keeps those the server returns', async () => {
    const one = [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }];
    const schedule = computeSchedule('2026-01-05', one, ['2026-01-06']);
    const reply = () => new Response(JSON.stringify({ schedule }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    const fetched = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(reply()).mockResolvedValueOnce(reply());
    const client = createHttpClient({ baseUrl: '/api' });

    expect((await client.computeSchedule('2026-01-05', one, undefined, ['2026-01-06'])).holidays).toEqual(['2026-01-06']);
    expect(JSON.parse(String(fetched.mock.calls[0]![1]?.body))).toEqual({ start_date: '2026-01-05', tasks: one, holidays: ['2026-01-06'] });
    await client.computeSchedule('2026-01-05', one);
    expect(JSON.parse(String(fetched.mock.calls[1]![1]?.body))).toEqual({ start_date: '2026-01-05', tasks: one });
  });
});

describe('saved schedules', () => {
  const input = {
    name: 'Capstone plan',
    start_date: '2026-01-05',
    tasks: [
      { id: 'A', name: 'Scope', duration_days: 3, depends_on: [] },
      { id: 'B', name: 'Build', duration_days: 5, depends_on: ['A'] },
    ],
    holidays: ['2026-01-06'],
  };
  const rows = () => [...document.querySelectorAll('.saved__name')].map((node) => node.textContent);

  it('the mock keeps the input, lists the newest first, and refuses what could not be scheduled', async () => {
    const client = createMockClient({ delayMs: 0 });
    expect(await client.listSavedSchedules()).toEqual([]);
    const first = await client.createSavedSchedule({ ...input, name: '  Capstone plan ' });
    expect(first).toMatchObject({ name: 'Capstone plan', holidays: ['2026-01-06'], tasks: input.tasks });
    const second = await client.createSavedSchedule({ ...input, name: 'Second' });
    expect((await client.listSavedSchedules())!.map((item) => [item.name, item.task_count])).toEqual([['Second', 2], ['Capstone plan', 2]]);

    const replaced = await client.replaceSavedSchedule(first.id, { ...input, name: 'Renamed', holidays: [] });
    expect(replaced).toMatchObject({ id: first.id, name: 'Renamed', holidays: [], created_at: first.created_at });
    expect((await client.listSavedSchedules())![0]!.name).toBe('Renamed');

    await expect(client.createSavedSchedule({ ...input, name: ' ' })).rejects.toMatchObject({ code: 'invalid_schedule' });
    const loop = [{ id: 'A', name: 'One', duration_days: 1, depends_on: ['A'] }];
    await expect(client.createSavedSchedule({ ...input, tasks: loop })).rejects.toMatchObject({ code: 'invalid_schedule' });

    await client.deleteSavedSchedule(second.id);
    await expect(client.getSavedSchedule(second.id)).rejects.toMatchObject({ code: 'saved_schedule_not_found' });
    await expect(client.deleteSavedSchedule(second.id)).rejects.toMatchObject({ code: 'saved_schedule_not_found' });
  });

  it('the mock stops at fifty', async () => {
    const client = createMockClient({ delayMs: 0 });
    for (let at = 0; at < 50; at += 1) await client.createSavedSchedule({ ...input, name: `Plan ${at}` });
    await expect(client.createSavedSchedule(input)).rejects.toMatchObject({ code: 'saved_schedule_limit', status: 409 });
  });

  it('reads the contract’s shapes, leaving out a list entry it cannot read', () => {
    const stored = { id: 'u1', ...input, created_at: '2026-12-01T09:00:00Z', updated_at: '2026-12-01T09:00:00Z' };
    expect(parseSavedSchedule(stored)).toEqual(stored);
    expect(parseSavedSchedule({ ...stored, holidays: undefined, tasks: [{ id: 'A', name: 'Scope', duration_days: 3 }] })).toMatchObject({
      holidays: [],
      tasks: [{ depends_on: [] }],
    });
    expect(() => parseSavedSchedule({ ...stored, tasks: [] })).toThrow();
    const summary = { id: 'u1', name: 'Capstone plan', start_date: '2026-01-05', task_count: 7, created_at: 'x', updated_at: 'y' };
    expect(parseSavedSchedules({ saved_schedules: [summary, { id: 3 }] })).toEqual([summary]);
    expect(() => parseSavedSchedules({ schedules: [] })).toThrow();
  });

  it('over HTTP, uses the five routes, and a missing list route means saving is not offered', async () => {
    const stored = { id: 'u1', ...input, created_at: '2026-12-01T09:00:00Z', updated_at: '2026-12-01T09:00:00Z' };
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    const fetched = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(json({ error: { code: 'not_found', message: 'Not Found' } }, 404))
      .mockResolvedValueOnce(json({ saved_schedules: [] }))
      .mockResolvedValueOnce(json(stored, 201))
      .mockResolvedValueOnce(json(stored))
      .mockResolvedValueOnce(json(stored))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(json({ error: { code: 'saved_schedule_limit', message: 'You already have 50.', request_id: 'r' } }, 409));
    const client = createHttpClient({ baseUrl: '/api' });

    expect(await client.listSavedSchedules()).toBeNull();
    expect(await client.listSavedSchedules()).toEqual([]);
    expect(await client.createSavedSchedule(input)).toEqual(stored);
    expect(await client.getSavedSchedule('u1')).toEqual(stored);
    expect(await client.replaceSavedSchedule('u1', input)).toEqual(stored);
    await client.deleteSavedSchedule('u1');
    await expect(client.createSavedSchedule(input)).rejects.toMatchObject({ code: 'saved_schedule_limit' });

    const calls = fetched.mock.calls.map(([url, init]) => `${init?.method} ${String(url)}`);
    expect(calls).toEqual([
      'GET /api/saved-schedules',
      'GET /api/saved-schedules',
      'POST /api/saved-schedules',
      'GET /api/saved-schedules/u1',
      'PUT /api/saved-schedules/u1',
      'DELETE /api/saved-schedules/u1',
      'POST /api/saved-schedules',
    ]);
    expect(JSON.parse(String(fetched.mock.calls[2]![1]?.body))).toEqual(input);
  });

  it('is not offered by a server that does not keep schedules', async () => {
    open(createMockClient({ delayMs: 0, savedSchedules: false }));
    await new Promise((done) => setTimeout(done, 30));
    expect(screen.queryByLabelText('Save as')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Saved schedules' })).not.toBeInTheDocument();
  });

  it('saves under a name, saves changes to the same one, and saves a copy', async () => {
    saveDraft({ ...blankDraft(), start: '2026-01-05' });
    const { user, client } = open();
    await screen.findByText(/None yet/);
    await user.click(screen.getByRole('button', { name: 'Fill in an example' }));

    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Give the schedule a name');
    await user.type(screen.getByLabelText('Save as'), 'Capstone plan');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    await vi.waitFor(() => expect(rows()).toEqual(['Capstone plan']));
    expect(screen.getByText(/7 tasks · starts Mon 5 Jan 2026/)).toHaveTextContent('open now');

    await user.type(screen.getByLabelText('Days for task A'), '0');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('Changes saved.')).toBeInTheDocument();
    const list = (await client.listSavedSchedules())!;
    expect(list).toHaveLength(1);
    expect((await client.getSavedSchedule(list[0]!.id)).tasks[0]!.duration_days).toBe(30);

    await user.clear(screen.getByLabelText('Save as'));
    await user.type(screen.getByLabelText('Save as'), 'A copy');
    await user.click(screen.getByRole('button', { name: 'Save as new' }));
    await vi.waitFor(() => expect(rows()).toEqual(['A copy', 'Capstone plan']));
  }, 20_000);

  it('does not save tasks the page can see are wrong, and shows the server’s words for a loop', async () => {
    const { user, client } = open();
    const create = vi.spyOn(client, 'createSavedSchedule');
    await screen.findByText(/None yet/);
    await user.type(screen.getByLabelText('Save as'), 'Plan');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.getAllByRole('alert').map((node) => node.textContent).join(' ')).toMatch(/Task A needs a name\..*Correct the tasks above/);
    expect(create).not.toHaveBeenCalled();

    await fillTask(user, 'A', 'One', '1', '');
    await user.click(screen.getByRole('button', { name: 'Add a task' }));
    await fillTask(user, 'B', 'Two', '1', 'A');
    await user.type(screen.getByLabelText('Comes after (task A)'), 'B');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(/depend on each other/)).toBeInTheDocument();
    expect(await client.listSavedSchedules()).toEqual([]);
  }, 20_000);

  it('opens a saved schedule into the fields and draws it', async () => {
    const client = createMockClient({ delayMs: 0 });
    await client.createSavedSchedule(input);
    const { user } = open(client);
    await user.click(await screen.findByRole('button', { name: 'Open Capstone plan' }));

    await chart();
    expect(screen.getByLabelText('Project starts')).toHaveValue('2026-01-05');
    expect(screen.getByLabelText('Task B')).toHaveValue('Build');
    expect(screen.getByLabelText('Comes after (task B)')).toHaveValue('A');
    expect(screen.getByLabelText('Save as')).toHaveValue('Capstone plan');
    expect(within(screen.getByRole('list', { name: 'Days off' })).getByText('Tue 6 Jan 2026')).toBeInTheDocument();
    // 8 working days from Mon 5 Jan, with Tue 6 Jan off.
    expect(screen.getByText('Thursday 15 January 2026')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeInTheDocument();
  });

  it('deletes only after a second press, and keeps what is in the fields', async () => {
    const client = createMockClient({ delayMs: 0 });
    await client.createSavedSchedule(input);
    const { user } = open(client);
    await user.click(await screen.findByRole('button', { name: 'Open Capstone plan' }));
    await chart();

    await user.click(screen.getByRole('button', { name: 'Delete Capstone plan' }));
    await user.click(screen.getByRole('button', { name: 'Keep' }));
    expect(await client.listSavedSchedules()).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: 'Delete Capstone plan' }));
    await user.click(screen.getByRole('button', { name: 'Delete for good' }));
    expect(await screen.findByText('“Capstone plan” was deleted.')).toBeInTheDocument();
    expect(await client.listSavedSchedules()).toEqual([]);
    expect(screen.getByLabelText('Task B')).toHaveValue('Build');
    // No longer tied to a saved one: the next save makes a new one.
    expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();
  });

  it('says so when the one being changed was deleted elsewhere, and when the limit is reached', async () => {
    const client = createMockClient({ delayMs: 0 });
    const stored = await client.createSavedSchedule(input);
    const { user } = open(client);
    await user.click(await screen.findByRole('button', { name: 'Open Capstone plan' }));
    await chart();
    await client.deleteSavedSchedule(stored.id);
    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText(/has been deleted\. Save again/)).toBeInTheDocument();

    vi.spyOn(client, 'createSavedSchedule').mockRejectedValueOnce(new AssistantApiError('saved_schedule_limit', 'full', 409));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(/as many saved schedules as can be kept/)).toBeInTheDocument();
  });
});

describe('a plan drafted from a description', () => {
  const box = () => screen.findByLabelText('Describe your project');
  const NOTICE = /draft the assistant wrote from your description and general practice, not from your course documents/i;

  it('is not offered by a server that does not draft plans', async () => {
    const client = createMockClient({ delayMs: 0, draftPlans: false });
    const can = vi.spyOn(client, 'canDraftPlan');
    open(client);
    await vi.waitFor(() => expect(can).toHaveBeenCalled());
    await can.mock.results[0]!.value;
    expect(screen.queryByLabelText('Describe your project')).not.toBeInTheDocument();
  });

  it('is not offered when workflows are switched off', async () => {
    const client = createMockClient({ delayMs: 0, workflows: false });
    expect(await client.canDraftPlan()).toBe(false);
  });

  it('fills the tasks, draws the chart and shows the notice and the assumptions', async () => {
    const client = createMockClient({ delayMs: 0 });
    const draftPlan = vi.spyOn(client, 'draftPlan');
    const { user } = open(client);

    await user.type(await box(), 'A booking website for a small clinic');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));

    expect(await chart()).toBeInTheDocument();
    expect(draftPlan).toHaveBeenCalledWith('A booking website for a small clinic', expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), expect.anything());
    expect(screen.getByLabelText('Task A')).toHaveValue('Agree the scope and the deliverables');
    expect(screen.getByLabelText('Days for task D')).toHaveValue('10');
    expect(screen.getByLabelText('Comes after (task F)')).toHaveValue('D, E');

    const about = screen.getByRole('region', { name: 'About this draft' });
    expect(within(about).getByText('Draft')).toBeInTheDocument();
    expect(within(about).getByText(NOTICE)).toBeInTheDocument();
    expect(within(about).getByText('One small team works on the project full time.')).toBeInTheDocument();
    // The chart is current: nothing says to draw it again.
    expect(screen.queryByText(/Draw it again to bring it up to date/)).not.toBeInTheDocument();
    expect(await box()).toHaveValue('');
  }, 20000);

  it('keeps the notice with the tasks across a reload, and drops it on Start over', async () => {
    const first = open();
    await first.user.type(await box(), 'A booking website for a small clinic');
    await first.user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    await chart();
    cleanup();

    const { user } = open();
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    expect(screen.getByLabelText('Task A')).toHaveValue('Agree the scope and the deliverables');

    await user.click(screen.getByRole('button', { name: 'Start over' }));
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();
  }, 20000);

  it('says when the plan takes longer than the description gave, until it fits', async () => {
    const { user } = open();
    // The mock's plan takes 25 working days; four weeks is 20.
    await user.type(await box(), 'A booking website for a small clinic in 4 weeks');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    await chart();
    expect(screen.getByText(/takes 25 working days; your description gave 20/)).toBeInTheDocument();

    const build = screen.getByLabelText('Days for task D');
    await user.clear(build);
    await user.type(build, '5');
    await user.click(screen.getByRole('button', { name: 'Draw it again' }));
    await vi.waitFor(() => expect(screen.queryByText(/your description gave 20/)).not.toBeInTheDocument(), { timeout: 8000 });
  }, 20000);

  it('says nothing about length when the description gave none, or the plan fits', async () => {
    const { user } = open();
    await user.type(await box(), 'A booking website for a small clinic in 6 weeks');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    await chart();
    expect(screen.queryByText(/your description gave/)).not.toBeInTheDocument();
  }, 20000);

  it('asks before replacing tasks that are already typed', async () => {
    const client = createMockClient({ delayMs: 0 });
    const draftPlan = vi.spyOn(client, 'draftPlan');
    const { user } = open(client);
    await fillTask(user, 'A', 'My own task', '2');

    await user.type(await box(), 'A booking website for a small clinic');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    expect(screen.getByText(/A draft replaces the tasks below/)).toBeInTheDocument();
    expect(draftPlan).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Keep them' }));
    expect(screen.getByLabelText('Task A')).toHaveValue('My own task');
    expect(draftPlan).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    await user.click(screen.getByRole('button', { name: 'Replace them' }));
    await chart();
    expect(screen.getByLabelText('Task A')).toHaveValue('Agree the scope and the deliverables');
  }, 20000);

  it('does not send a description that is too short', async () => {
    const client = createMockClient({ delayMs: 0 });
    const draftPlan = vi.spyOn(client, 'draftPlan');
    const { user } = open(client);

    await user.type(await box(), 'a site');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Say a little more/);
    expect(draftPlan).not.toHaveBeenCalled();
  });

  it('shows the server’s words when the description is not a project, and fills nothing in', async () => {
    const { user } = open();
    await user.type(await box(), 'helloooooo there');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));

    expect(await screen.findByText('That does not describe a project I can plan. Say what the project should deliver.')).toBeInTheDocument();
    expect(screen.getByLabelText('Task A')).toHaveValue('');
    expect(screen.queryByRole('region', { name: 'About this draft' })).not.toBeInTheDocument();
  });

  it('offers another try when the model’s plan could not be used', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'draftPlan').mockRejectedValueOnce(new AssistantApiError('generation_failed', 'x', 502));
    const { user } = open(client);

    await user.type(await box(), 'A booking website for a small clinic');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    expect(await screen.findByText(/could not be used, so nothing was filled in\. Try again\./)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    expect(await chart()).toBeInTheDocument();
  }, 20000);

  it('says no plan was drafted when the model cannot be reached', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'draftPlan').mockRejectedValueOnce(new AssistantApiError('model_unavailable', 'x', 503));
    const { user } = open(client);

    await user.type(await box(), 'A booking website for a small clinic');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    expect(await screen.findByText(/isn’t available, so no plan was drafted/)).toBeInTheDocument();
    expect(screen.queryByText(/documents were searched/)).not.toBeInTheDocument();
  });

  it('takes the box away when the route turns out not to exist', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'draftPlan').mockRejectedValueOnce(new AssistantApiError('not_found', 'Not found.', 404));
    const { user } = open(client);

    await user.type(await box(), 'A booking website for a small clinic');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));
    await vi.waitFor(() => expect(screen.queryByLabelText('Describe your project')).not.toBeInTheDocument());
  });

  it('reads the response, keeping only text among the assumptions', () => {
    const schedule = computeSchedule('2026-01-05', [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }]);
    const plan = parsePlanDraft({
      draft: { start_date: '2026-01-05', tasks: [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }], holidays: [] },
      schedule,
      assumptions: ['One team.', 7, '', '  ', 'a', 'b', 'c', 'd', 'e'],
      notice: 'Fixed text.',
    });
    expect(plan.draft.tasks).toHaveLength(1);
    expect(plan.assumptions).toEqual(['One team.', 'a', 'b', 'c', 'd']);
    expect(plan.notice).toBe('Fixed text.');
    expect(plan.target_days).toBeNull();
    expect(parsePlanDraft({ draft: plan.draft, schedule, assumptions: [], notice: 'x', target_days: 30 }).target_days).toBe(30);
    expect(parsePlanDraft({ draft: plan.draft, schedule, assumptions: [], notice: 'x', target_days: 'soon' }).target_days).toBeNull();
    expect(() => parsePlanDraft({ schedule, assumptions: [], notice: 'x' })).toThrow();
  });
});

describe('a draft as the real server sent it', () => {
  it('is read whole', () => {
    const plan = parsePlanDraft(REAL_PLAN_DRAFT);
    expect(plan.draft.tasks).toHaveLength(8);
    expect(plan.draft.tasks[5]).toEqual({
      id: 'F',
      name: 'Develop user interface for booking and payment processes',
      duration_days: 5,
      depends_on: ['C', 'D', 'E'],
    });
    expect(plan.schedule.duration_days).toBe(26);
    expect(plan.schedule.critical_path).toEqual(['A', 'B', 'D', 'F', 'G', 'H']);
    expect(plan.target_days).toBe(30);
    expect(plan.assumptions).toHaveLength(5);
    expect(plan.notice).toMatch(/not from your course documents/);
  });

  it('fills the page, and fits the six weeks it was given', async () => {
    const client = createMockClient({ delayMs: 0 });
    vi.spyOn(client, 'draftPlan').mockResolvedValueOnce(parsePlanDraft(REAL_PLAN_DRAFT));
    const { user } = open(client);

    await user.type(await screen.findByLabelText('Describe your project'), 'A booking website for a sports club');
    await user.click(screen.getByRole('button', { name: 'Draft a plan' }));

    expect(await chart()).toBeInTheDocument();
    expect(screen.getByLabelText('Project starts')).toHaveValue('2026-01-05');
    expect(screen.getByLabelText('Task H')).toHaveValue('Deploy the website and provide user documentation');
    expect(screen.getByLabelText('Comes after (task F)')).toHaveValue('C, D, E');
    expect(screen.getByText('Testing includes functional testing and bug fixing only.')).toBeInTheDocument();
    expect(screen.queryByText(/your description gave/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Draw it again to bring it up to date/)).not.toBeInTheDocument();
  }, 20000);
});

describe('asking the server whether it drafts plans', () => {
  const answers = (status: number, body: unknown) =>
    vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));

  it('reads a refusal of the empty request as "yes", and 404 or 405 as "no"', async () => {
    const yes = answers(422, { error: { code: 'invalid_schedule', message: 'description: must be between 10 and 2000 characters' } });
    expect(await createHttpClient({ baseUrl: '/api' }).canDraftPlan()).toBe(true);
    const [url, init] = yes.mock.calls[0]!;
    expect(String(url)).toBe('/api/schedules/draft');
    expect(init?.method).toBe('POST');
    expect(String(init?.body)).toBe('{}');
    yes.mockRestore();

    for (const status of [404, 405]) {
      const no = answers(status, { error: { code: 'not_found', message: 'Not found.' } });
      expect(await createHttpClient({ baseUrl: '/api' }).canDraftPlan()).toBe(false);
      no.mockRestore();
    }

    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('offline'));
    expect(await createHttpClient({ baseUrl: '/api' }).canDraftPlan()).toBe(false);
  });

  it('sends the description, and the start date only when there is one', async () => {
    const schedule = computeSchedule('2026-01-05', [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }]);
    const ok = answers(200, {
      draft: { start_date: '2026-01-05', tasks: [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }], holidays: [] },
      schedule,
      assumptions: [],
      notice: 'Fixed text.',
    });
    const client = createHttpClient({ baseUrl: '/api' });
    expect((await client.draftPlan('A clinic booking site', '2026-01-05')).notice).toBe('Fixed text.');
    await client.draftPlan('A clinic booking site');
    const sent = ok.mock.calls.map((call) => JSON.parse(String(call[1]?.body)));
    expect(sent).toEqual([{ description: 'A clinic booking site', start_date: '2026-01-05' }, { description: 'A clinic booking site' }]);
  });
});
