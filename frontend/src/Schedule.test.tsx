import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './api/httpClient';
import { createMockClient } from './api/mock/mockClient';
import { computeSchedule } from './api/mock/schedule';
import { AssistantApiError } from './api/types';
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
