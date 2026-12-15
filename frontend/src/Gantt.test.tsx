import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { createMockClient } from './api/mock/mockClient';
import { computeSchedule, InvalidSchedule, SAMPLE_TASKS, tasksFromReplies } from './api/mock/schedule';
import { parseAnswer, parseSchedule } from './api/parse';
import { AssistantApiError } from './api/types';
import { App } from './App';
import { Gantt } from './components/Gantt';

const sample = () => computeSchedule('2026-01-05', structuredClone(SAMPLE_TASKS));

describe('the mock scheduler', () => {
  it('schedules by the critical path method on working days, both ends inclusive', () => {
    const schedule = sample();
    const row = (id: string) => schedule.tasks.find((task) => task.id === id)!;

    expect(schedule).toMatchObject({ start_date: '2026-01-05', finish_date: '2026-02-05', duration_days: 24, calendar: 'weekdays' });
    expect(schedule.critical_path).toEqual(['A', 'B', 'C', 'E', 'G']);
    expect(row('A')).toMatchObject({ earliest_start: 1, earliest_finish: 3, start_date: '2026-01-05', finish_date: '2026-01-07', critical: true });
    // The next task starts the day after, and a weekend is not a working day.
    expect(row('B')).toMatchObject({ earliest_start: 4, earliest_finish: 8, start_date: '2026-01-08', finish_date: '2026-01-14' });
    expect(row('D')).toMatchObject({ earliest_start: 4, earliest_finish: 5, latest_start: 11, latest_finish: 12, slack_days: 7, critical: false });
    expect(row('F')).toMatchObject({ slack_days: 5, critical: false });
    expect(schedule.tasks.filter((task) => task.critical).map((task) => task.id)).toEqual(['A', 'B', 'C', 'E', 'G']);
  });

  it('moves a weekend start to Monday, and refuses a loop or an unknown dependency', () => {
    expect(computeSchedule('2026-01-03', [{ id: 'A', name: 'One', duration_days: 1, depends_on: [] }])).toMatchObject({
      start_date: '2026-01-05',
      finish_date: '2026-01-05',
    });
    const loop = [
      { id: 'A', name: 'One', duration_days: 1, depends_on: ['B'] },
      { id: 'B', name: 'Two', duration_days: 1, depends_on: ['A'] },
    ];
    expect(() => computeSchedule('2026-01-05', loop)).toThrow(InvalidSchedule);
    expect(() => computeSchedule('2026-01-05', [{ id: 'A', name: 'One', duration_days: 1, depends_on: ['X'] }])).toThrow(/not in the list/);
  });

  it('reads tasks and dependencies from simple replies', () => {
    const tasks = tasksFromReplies('Design, 4 days\nBuild: 8\n- Test 3 days', 'Build after Design. Test after Build and Design');
    expect(tasks).toEqual([
      { id: 'A', name: 'Design', duration_days: 4, depends_on: [] },
      { id: 'B', name: 'Build', duration_days: 8, depends_on: ['A'] },
      { id: 'C', name: 'Test', duration_days: 3, depends_on: ['B', 'A'] },
    ]);
  });
});

describe('the Gantt chart', () => {
  it('says when the project starts and finishes, how long it is, and the critical path by name', () => {
    render(<Gantt schedule={sample()} />);
    const chart = screen.getByRole('region', { name: 'Schedule' });

    expect(within(chart).getByText('Monday 5 January 2026')).toBeInTheDocument();
    expect(within(chart).getByText('Thursday 5 February 2026')).toBeInTheDocument();
    expect(within(chart).getByText('24 working days')).toBeInTheDocument();
    expect(within(within(chart).getByRole('list', { name: 'Critical path' })).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'Write the project charter',
      'Gather requirements',
      'Design the solution',
      'Build',
      'Test and hand over',
    ]);
  });

  it('is a table that reads without the bars: dates, slack, what each task waits for, and which are critical in words', () => {
    render(<Gantt schedule={sample()} />);
    const rows = within(screen.getByRole('table')).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(7);

    const build = within(screen.getByRole('table')).getByRole('row', { name: /^Build/ });
    expect(within(build).getByRole('rowheader')).toHaveTextContent('BuildCriticalafter Design the solution, Set up the environment');
    expect(build).toHaveTextContent('21 Jan – 30 Jan8 days');
    expect(within(build).getByText('No')).toBeInTheDocument();

    const setUp = within(screen.getByRole('table')).getByRole('row', { name: /^Set up the environment/ });
    expect(within(setUp).queryByText('Critical')).not.toBeInTheDocument();
    expect(within(setUp).getByText('7 days')).toBeInTheDocument();
  });

  it('places each bar by its working days, with its slack behind it', () => {
    const { container } = render(<Gantt schedule={sample()} />);
    const tracks = container.querySelectorAll('.gantt__track');
    // D is third in dependency order: days 4 to 5 of 24, then 7 days of slack.
    const bar = tracks[2].querySelector<HTMLElement>('.gantt__bar')!;
    const slack = tracks[2].querySelector<HTMLElement>('.gantt__slack')!;
    expect(bar.style.left).toBe(`${(3 / 24) * 100}%`);
    expect(bar.style.width).toBe(`${(2 / 24) * 100}%`);
    expect(slack.style.left).toBe(`${(5 / 24) * 100}%`);
    expect(slack.style.width).toBe(`${(7 / 24) * 100}%`);
    expect(bar).not.toHaveClass('gantt__bar--critical');
    // A critical task has no slack drawn.
    expect(tracks[0].querySelector('.gantt__bar')).toHaveClass('gantt__bar--critical');
    expect(tracks[0].querySelector('.gantt__slack')).toBeNull();
  });

  it('labels the start of working weeks on the axis with their dates', () => {
    const { container } = render(<Gantt schedule={sample()} />);
    expect([...container.querySelectorAll('.gantt__axis span')].map((tick) => tick.textContent)).toEqual([
      '5 Jan', '12 Jan', '19 Jan', '26 Jan', '2 Feb',
    ]);
  });

  it('leaves out the key entries that do not apply', () => {
    render(<Gantt schedule={computeSchedule('2026-01-05', [{ id: 'A', name: 'Only', duration_days: 2, depends_on: [] }])} />);
    expect(within(screen.getByRole('list', { name: 'Key' })).getAllByRole('listitem')).toHaveLength(1);
  });
});

describe('a schedule in an answer', () => {
  const answer = {
    basis: 'workflow', answer: 'The project finishes on 5 February 2026.', sources: [], insufficient_context: false,
    evidence_level: 'none', limitation: 'x', retrieved_chunk_ids: [], rejected_citations: [],
    workflow: { name: 'project_schedule', title: 'Schedule and critical path', step: 3, steps: 3, question: null, done: true },
  };

  it('is kept when its figures hold together', () => {
    expect(parseAnswer({ ...answer, schedule: sample() }).schedule).toEqual(sample());
  });

  it('is left out, and the answer kept, when they do not', () => {
    const broken = sample();
    broken.tasks[0].earliest_finish = 9;
    expect(parseAnswer({ ...answer, schedule: broken }).schedule).toBeUndefined();
    expect(parseAnswer({ ...answer, schedule: 'soon' }).answer).toBe(answer.answer);
    expect(() => parseSchedule({ ...sample(), tasks: [] })).toThrow(AssistantApiError);
    expect(() => parseSchedule({ ...sample(), start_date: '5 January' })).toThrow(AssistantApiError);
  });

  it('is drawn under the answer that ends the schedule activity, and again when the conversation is reopened', async () => {
    const client = createMockClient({ delayMs: 0 });
    const view = render(<App client={client} />);
    await act(async () => {});
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: /Schedule and critical path/ }));
    const replies = ['2026-01-05', 'Design, 4 days\nBuild, 8 days\nGuide, 2 days', 'Build after Design\nGuide after Design'];
    for (const [at, reply] of replies.entries()) {
      // The field is enabled for a moment after Reply is pressed, before the question goes out:
      // wait for the step this reply answers, or a slow machine types it into the turn before.
      await screen.findByText(`Step ${at + 1} of ${replies.length}`, {}, { timeout: 8000 });
      await waitFor(() => expect(screen.getByLabelText('Your reply')).toBeEnabled());
      await user.type(screen.getByLabelText('Your reply'), reply.replace(/\n/g, '{Shift>}{Enter}{/Shift}'));
      await user.click(screen.getByRole('button', { name: 'Reply' }));
    }

    const chart = await screen.findByRole('region', { name: 'Schedule' }, { timeout: 8000 });
    expect(within(chart).getByText('12 working days')).toBeInTheDocument();
    expect(within(within(chart).getByRole('list', { name: 'Critical path' })).getAllByRole('listitem').map((item) => item.textContent)).toEqual(['Design', 'Build']);
    expect(within(chart).getByRole('row', { name: /^Guide/ })).toHaveTextContent('6 days');

    const stored = await client.getConversation((await client.listConversations()).items[0].id);
    view.unmount();
    render(<App client={client} resume={stored} />);
    expect(await screen.findByRole('region', { name: 'Schedule' }, { timeout: 8000 })).toBeInTheDocument();
  }, 30_000);
});

describe('arrows and the dark chart', () => {
  it('draws one arrow per dependency, and marks those along the critical path', () => {
    const { container } = render(<Gantt schedule={sample()} />);
    const arrows = [...container.querySelectorAll('.gantt__arrow')].map((arrow) => [
      arrow.getAttribute('data-from'),
      arrow.getAttribute('data-to'),
      arrow.classList.contains('gantt__arrow--critical'),
    ]);
    const expected = sample().tasks.flatMap((task) => task.depends_on.map((needed) => `${needed}>${task.id}`));
    expect(arrows.map(([from, to]) => `${from}>${to}`)).toEqual(expected);
    expect(arrows.filter(([, , critical]) => critical).map(([from, to]) => `${from}>${to}`)).toEqual(['A>B', 'B>C', 'C>E', 'E>G']);
    // Decoration: the rows say the same in words.
    expect(container.querySelector('.gantt__arrows')).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByText('Must finish first')).toBeInTheDocument();
  });

  it('draws no arrows, and no key for them, when nothing depends on anything', () => {
    const { container } = render(<Gantt schedule={computeSchedule('2026-01-05', [{ id: 'A', name: 'One', duration_days: 2, depends_on: [] }])} />);
    expect(container.querySelector('.gantt__arrows')).toBeNull();
    expect(screen.queryByText('Must finish first')).not.toBeInTheDocument();
  });

  it('switches the chart to a dark surface and remembers the choice', async () => {
    window.localStorage.removeItem('aipm.chart.theme');
    const first = render(<Gantt schedule={sample()} />);
    const user = userEvent.setup();
    const toggle = screen.getByRole('button', { name: 'Dark chart' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('region', { name: 'Schedule' })).not.toHaveClass('gantt--dark');

    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('region', { name: 'Schedule' })).toHaveClass('gantt--dark');
    first.unmount();

    render(<Gantt schedule={sample()} />);
    expect(screen.getByRole('button', { name: 'Dark chart' })).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('button', { name: 'Dark chart' }));
    expect(window.localStorage.getItem('aipm.chart.theme')).toBe('light');
  });
});
