import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { AssistantApiError, type Connector, MAX_HOLIDAYS, type Schedule, type WorkspaceClient } from '../api/types';
import { Gantt } from '../components/Gantt';
import { Icon } from '../components/Icon';
import { errorCopy } from '../lib/format';
import { jiraQuestion, PROJECT_KEY } from '../lib/jiraQuestion';
import { Link, PATHS } from '../router';
import {
  blankDraft,
  blankTask,
  isWeekend,
  withHoliday,
  EXAMPLE_TASKS,
  type Draft,
  type DraftTask,
  loadDraft,
  MAX_DAYS,
  MAX_NAME_CHARS,
  MAX_TASKS,
  type Problem,
  readDraft,
  saveDraft,
  without,
} from '../lib/scheduleDraft';

type ScheduleClient = Pick<WorkspaceClient, 'computeSchedule'> & Partial<Pick<WorkspaceClient, 'listConnectors'>>;

/**
 * Sends the drawn schedule's tasks to Jira, by way of the assistant: the page
 * writes the question, the Ask page shows what would be created, and nothing
 * is created until that is confirmed there. Shown only when the server offers Jira.
 */
function ToJira({ client, schedule, onAsk }: { client: ScheduleClient; schedule: Schedule; onAsk: (question: string) => void }) {
  const id = useId();
  const [jira, setJira] = useState<Connector | null>(null);
  const [project, setProject] = useState('');
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    if (!client.listConnectors) return;
    const stop = new AbortController();
    client
      .listConnectors(stop.signal)
      .then((connectors) => setJira(connectors.find((connector) => connector.name === 'jira') ?? null))
      // No list, no offer: the chart is still there.
      .catch(() => undefined);
    return () => stop.abort();
  }, [client]);

  if (!jira) return null;

  function send(event: FormEvent) {
    event.preventDefault();
    const key = project.trim().toUpperCase();
    if (!PROJECT_KEY.test(key)) {
      setProblem('Give the project’s key: the short code before the number in an issue such as DEMO-12.');
      return;
    }
    const question = jiraQuestion(schedule, key);
    if (question === null) {
      setProblem('There are too many tasks to send in one request. Remove some, draw the schedule again, and send the rest after.');
      return;
    }
    onAsk(question);
  }

  return (
    <section className="tojira" aria-labelledby={`${id}-heading`}>
      <h3 id={`${id}-heading`} className="listing__sub">
        Send these tasks to Jira
      </h3>
      {jira.connected ? (
        <form className="tojira__form" onSubmit={send} noValidate>
          <p className="listing__intro">
            Each task becomes an issue in the project you name{jira.account ? `, as ${jira.account}` : ''}. The assistant
            first shows what it would create; nothing is created until you confirm it there.
          </p>
          <div className="tojira__row">
            <div className="plan__field">
              <label className="composer__label" htmlFor={`${id}-project`}>
                Jira project key
              </label>
              <input
                id={`${id}-project`}
                className="sign-in__field"
                type="text"
                value={project}
                maxLength={10}
                placeholder="DEMO"
                autoComplete="off"
                autoCapitalize="characters"
                spellCheck={false}
                aria-invalid={problem !== null || undefined}
                onChange={(event) => {
                  setProject(event.target.value);
                  setProblem(null);
                }}
              />
            </div>
            <button type="submit" className="button button--primary">
              Send to Jira
            </button>
          </div>
          {problem && (
            <p role="alert" className="composer__help composer__help--error">
              {problem}
            </p>
          )}
        </form>
      ) : (
        <p className="listing__intro">
          Jira is not connected to your account. <Link to={PATHS.account}>Connect it on the Account page</Link>, then
          come back: your task list is kept.
        </p>
      )}
    </section>
  );
}

/** A small project to look at before typing one's own. */
function example(start: string): Draft {
  return {
    start,
    tasks: EXAMPLE_TASKS.map((task) => ({ ...task })),
    holidays: [],
  };
}

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
/** "Fri 25 Dec 2026", written out so it reads the same in every browser. */
function longDate(date: string): string {
  const at = new Date(`${date}T00:00:00Z`);
  return `${DAYS[at.getUTCDay()]} ${at.getUTCDate()} ${MONTHS[at.getUTCMonth()]} ${at.getUTCFullYear()}`;
}

interface Drawn {
  schedule: Schedule;
  /** The draft it was drawn from, to tell when the fields have moved on. */
  from: string;
}

/**
 * A task list, scheduled. The user types the tasks; the server works out the
 * dates and the critical path (`POST /schedules`), and the chart is drawn
 * from its answer. No language model is involved and nothing is stored.
 */
export function SchedulePage({ client, onAsk }: { client: ScheduleClient; onAsk?: (question: string) => void }) {
  const id = useId();
  const [draft, setDraft] = useState<Draft>(() => loadDraft() ?? blankDraft());
  const [problems, setProblems] = useState<Problem[]>([]);
  const [refused, setRefused] = useState<{ title: string; advice?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [drawn, setDrawn] = useState<Drawn | null>(null);
  const inFlight = useRef<AbortController | null>(null);
  const added = useRef<string | null>(null);
  const [dayOff, setDayOff] = useState('');
  const [dayOffNote, setDayOffNote] = useState<string | null>(null);

  useEffect(() => saveDraft(draft), [draft]);
  useEffect(() => () => inFlight.current?.abort(), []);

  // A new row takes the cursor, so tasks can be typed one after another.
  useEffect(() => {
    if (added.current === null) return;
    document.getElementById(`${id}-${added.current}-name`)?.focus();
    added.current = null;
  });

  function change(next: Draft) {
    setDraft(next);
    setProblems([]);
    setRefused(null);
  }

  function setTask(taskId: string, field: keyof Omit<DraftTask, 'id'>, value: string) {
    change({ ...draft, tasks: draft.tasks.map((task) => (task.id === taskId ? { ...task, [field]: value } : task)) });
  }

  function add() {
    const task = blankTask(draft.tasks);
    added.current = task.id;
    change({ ...draft, tasks: [...draft.tasks, task] });
  }

  function addDayOff() {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dayOff)) {
      setDayOffNote('Choose a date first.');
      return;
    }
    if (draft.holidays.includes(dayOff)) setDayOffNote('That day is already in the list.');
    else if (draft.holidays.length >= MAX_HOLIDAYS) setDayOffNote(`At most ${MAX_HOLIDAYS} days off can be given.`);
    else {
      // A weekend is taken, as the server takes it, and said to change nothing.
      setDayOffNote(isWeekend(dayOff) ? 'Added. It falls on a weekend, which is not worked anyway.' : null);
      change({ ...draft, holidays: withHoliday(draft.holidays, dayOff) });
      setDayOff('');
    }
  }

  async function draw(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const read = readDraft(draft);
    if ('problems' in read) {
      setProblems(read.problems);
      return;
    }
    const from = JSON.stringify(draft);
    const stop = new AbortController();
    inFlight.current = stop;
    setBusy(true);
    setRefused(null);
    try {
      const schedule = await client.computeSchedule(draft.start, read.tasks, stop.signal, draft.holidays);
      if (!stop.signal.aborted) setDrawn({ schedule, from });
    } catch (error) {
      if (stop.signal.aborted) return;
      if (
        error instanceof AssistantApiError &&
        error.code === 'invalid_schedule' &&
        draft.holidays.length > 0 &&
        /^Only start_date and tasks are accepted/.test(error.message)
      ) {
        // A server from before days off refuses the field it does not know.
        setRefused({
          title: 'This server cannot take days off into account yet.',
          advice: 'Remove the days off to draw the schedule on weekdays alone.',
        });
      } else if (error instanceof AssistantApiError && error.code === 'invalid_schedule' && error.message) {
        // Written by the server from the task ids the page sent: safe to show.
        setRefused({ title: error.message });
      } else {
        const copy = errorCopy(error instanceof AssistantApiError ? error.code : 'unknown');
        setRefused({ title: copy.title, advice: copy.advice });
      }
    } finally {
      if (!stop.signal.aborted) setBusy(false);
    }
  }

  const wrong = (taskId: string, field: 'name' | 'days' | 'after') =>
    problems.some((problem) => problem.at?.id === taskId && problem.at.field === field);
  const untouched = draft.tasks.every((task) => !task.name && !task.days && !task.after);
  const stale = drawn !== null && drawn.from !== JSON.stringify(draft);

  return (
    <main className="main">
      <section className="listing" aria-labelledby="schedule-heading">
        <h2 id="schedule-heading" className="listing__title">
          Schedule and critical path
        </h2>
        <p className="listing__intro">
          List the tasks of a project, how many working days each takes, and which tasks each one comes after. You get
          the dates, the finish and the critical path as a Gantt chart. The arithmetic is done by a program, not by the
          language model.
        </p>

        <form className="plan" onSubmit={(event) => void draw(event)} noValidate aria-label="Tasks to schedule">
          <div className="plan__start">
            <label className="composer__label" htmlFor={`${id}-start`}>
              Project starts
            </label>
            <input
              id={`${id}-start`}
              className="sign-in__field"
              type="date"
              value={draft.start}
              onChange={(event) => change({ ...draft, start: event.target.value })}
              aria-describedby={`${id}-start-help`}
            />
            <p id={`${id}-start-help`} className="composer__help">
              Monday to Friday are working days. A weekend start moves to the Monday.
            </p>
          </div>

          <div className="plan__off" role="group" aria-labelledby={`${id}-off-label`}>
            <span className="composer__label" id={`${id}-off-label`}>
              Days off
            </span>
            <div className="plan__off-row">
              <input
                className="sign-in__field"
                type="date"
                aria-label="A day off"
                value={dayOff}
                onChange={(event) => {
                  setDayOff(event.target.value);
                  setDayOffNote(null);
                }}
              />
              <button type="button" className="button button--quiet" onClick={addDayOff}>
                Add day off
              </button>
            </div>
            <p className="composer__help" role="status">
              {dayOffNote ?? 'Public holidays and other days nobody works. Weekends are left out already.'}
            </p>
            {draft.holidays.length > 0 && (
              <ul className="plan__off-list" aria-label="Days off">
                {draft.holidays.map((date) => (
                  <li key={date}>
                    <time dateTime={date}>{longDate(date)}</time>
                    <button
                      type="button"
                      className="plan__off-remove"
                      aria-label={`Remove ${longDate(date)}`}
                      onClick={() => change({ ...draft, holidays: draft.holidays.filter((other) => other !== date) })}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <ol className="plan__tasks" aria-label="Tasks">
            {draft.tasks.map((task) => (
              <li key={task.id} className="plan__task">
                <span className="plan__id" aria-hidden="true">
                  {task.id}
                </span>
                <div className="plan__field plan__field--name">
                  <label className="composer__label" htmlFor={`${id}-${task.id}-name`}>
                    Task<span className="plan__which"> {task.id}</span>
                  </label>
                  <input
                    id={`${id}-${task.id}-name`}
                    className="sign-in__field"
                    type="text"
                    value={task.name}
                    maxLength={MAX_NAME_CHARS}
                    placeholder="What is done"
                    autoComplete="off"
                    aria-invalid={wrong(task.id, 'name') || undefined}
                    onChange={(event) => setTask(task.id, 'name', event.target.value)}
                  />
                </div>
                <div className="plan__field plan__field--days">
                  <label className="composer__label" htmlFor={`${id}-${task.id}-days`}>
                    Days<span className="visually-hidden"> for task {task.id}</span>
                  </label>
                  <input
                    id={`${id}-${task.id}-days`}
                    className="sign-in__field"
                    type="text"
                    inputMode="numeric"
                    value={task.days}
                    maxLength={3}
                    placeholder={`1–${MAX_DAYS}`}
                    autoComplete="off"
                    aria-invalid={wrong(task.id, 'days') || undefined}
                    onChange={(event) => setTask(task.id, 'days', event.target.value)}
                  />
                </div>
                <div className="plan__field plan__field--after">
                  <label className="composer__label" htmlFor={`${id}-${task.id}-after`}>
                    Comes after<span className="visually-hidden"> (task {task.id})</span>
                  </label>
                  <input
                    id={`${id}-${task.id}-after`}
                    className="sign-in__field"
                    type="text"
                    value={task.after}
                    placeholder="None"
                    autoComplete="off"
                    autoCapitalize="characters"
                    aria-invalid={wrong(task.id, 'after') || undefined}
                    onChange={(event) => setTask(task.id, 'after', event.target.value)}
                  />
                </div>
                <button
                  type="button"
                  className="button button--quiet button--small plan__remove"
                  disabled={draft.tasks.length === 1}
                  onClick={() => change({ ...draft, tasks: without(draft.tasks, task.id) })}
                >
                  Remove<span className="visually-hidden"> task {task.id}</span>
                </button>
              </li>
            ))}
          </ol>
          <p className="composer__help">
            In “Comes after”, give the letters of the tasks that must finish first, such as “A, B”. Leave it empty for
            a task that can start on the first day.
          </p>

          {problems.length > 0 && (
            <ul role="alert" className="plan__problems">
              {problems.map((problem) => (
                <li key={problem.message}>{problem.message}</li>
              ))}
            </ul>
          )}
          {refused && (
            <p role="alert" className="plan__problems">
              <strong>{refused.title}</strong>
              {refused.advice && <> {refused.advice}</>}
            </p>
          )}

          <div className="plan__buttons">
            <button type="submit" className="button button--primary" disabled={busy}>
              {busy ? 'Working it out…' : drawn ? 'Draw it again' : 'Draw the schedule'}
            </button>
            <button type="button" className="button button--quiet" disabled={draft.tasks.length >= MAX_TASKS} onClick={add}>
              <Icon name="plus" />
              Add a task
            </button>
            {untouched ? (
              <button type="button" className="button button--quiet" onClick={() => change(example(draft.start))}>
                Fill in an example
              </button>
            ) : (
              <button
                type="button"
                className="button button--quiet"
                onClick={() => {
                  inFlight.current?.abort();
                  setBusy(false);
                  setDrawn(null);
                  change(blankDraft());
                }}
              >
                Start over
              </button>
            )}
          </div>
        </form>
      </section>

      {drawn && (
        <section className="listing plan__result" aria-label="The schedule">
          {stale && (
            <p role="status" className="plan__stale">
              You have changed the tasks since this was drawn. Draw it again to bring it up to date.
            </p>
          )}
          <Gantt schedule={drawn.schedule} />
          {/* Only what is on the chart is sent: an edit has to be drawn first. */}
          {onAsk && !stale && <ToJira client={client} schedule={drawn.schedule} onAsk={onAsk} />}
        </section>
      )}
    </main>
  );
}
