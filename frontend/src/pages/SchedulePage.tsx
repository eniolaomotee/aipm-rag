import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import {
  AssistantApiError,
  type Connector,
  MAX_DESCRIPTION_CHARS,
  MAX_HOLIDAYS,
  MIN_DESCRIPTION_CHARS,
  type PlanDraft,
  MAX_SAVED_NAME_CHARS,
  type SavedScheduleSummary,
  type Schedule,
  type WorkspaceClient,
} from '../api/types';
import { Gantt } from '../components/Gantt';
import { MicButton } from '../components/MicButton';
import { useDictation } from '../hooks/useDictation';
import { Icon } from '../components/Icon';
import { errorCopy, formatWhen, plural } from '../lib/format';
import { jiraQuestion, PROJECT_KEY } from '../lib/jiraQuestion';
import { Link, PATHS } from '../router';
import {
  blankDraft,
  blankTask,
  type Drafted,
  loadDrafted,
  saveDrafted,
  draftFrom,
  type Kept,
  loadKept,
  saveKept,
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

type ScheduleClient = Pick<WorkspaceClient, 'computeSchedule'> &
  Partial<
    Pick<
      WorkspaceClient,
      'canDraftPlan' | 'draftPlan' | 'listConnectors' | 'listSavedSchedules' | 'getSavedSchedule' | 'createSavedSchedule' | 'replaceSavedSchedule' | 'deleteSavedSchedule'
    >
  >;

/**
 * A plan from a description: the assistant proposes the tasks, the server
 * checks and schedules them, and they land in the fields below to be edited.
 * Shown only where the server drafts plans.
 */
function Describe({
  client,
  start,
  replaces,
  onDrafted,
  onGone,
}: {
  client: ScheduleClient;
  start: string;
  /** There are tasks in the fields that a draft would replace. */
  replaces: boolean;
  onDrafted: (plan: PlanDraft) => void;
  /** The server turned out not to draft plans after all. */
  onGone: () => void;
}) {
  const id = useId();
  const [about, setAbout] = useState('');
  const [waiting, setWaiting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  const dictation = useDictation(setAbout);
  useEffect(() => () => inFlight.current?.abort(), []);

  const length = about.trim().length;
  const tooLong = length > MAX_DESCRIPTION_CHARS;

  async function go() {
    dictation.stop();
    setAsking(false);
    setProblem(null);
    if (length < MIN_DESCRIPTION_CHARS) {
      setProblem('Say a little more about what the project should deliver.');
      return;
    }
    if (tooLong) return;
    const stop = new AbortController();
    inFlight.current = stop;
    setWaiting(true);
    try {
      const plan = await client.draftPlan!(about.trim(), /^\d{4}-\d{2}-\d{2}$/.test(start) ? start : undefined, stop.signal);
      if (stop.signal.aborted) return;
      setAbout('');
      onDrafted(plan);
    } catch (error) {
      if (stop.signal.aborted) return;
      if (error instanceof AssistantApiError && (error.status === 404 || error.status === 405)) {
        onGone();
      } else if (error instanceof AssistantApiError && error.code === 'invalid_schedule' && error.message) {
        // The server's own sentence about the description.
        setProblem(error.message);
      } else if (error instanceof AssistantApiError && error.code === 'model_unavailable') {
        // The usual sentence for this speaks of documents being searched, which is not what happened here.
        setProblem('The language model isn’t available, so no plan was drafted. Try again in a moment.');
      } else if (error instanceof AssistantApiError && error.code === 'generation_failed') {
        setProblem('The assistant’s plan could not be used, so nothing was filled in. Try again.');
      } else {
        const copy = errorCopy(error instanceof AssistantApiError ? error.code : 'unknown');
        setProblem(`${copy.title}. ${copy.advice}`);
      }
    } finally {
      if (!stop.signal.aborted) setWaiting(false);
    }
  }

  return (
    <form
      className="describe"
      aria-label="Draft a plan from a description"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (waiting) return;
        if (replaces && !asking) setAsking(true);
        else void go();
      }}
    >
      <label className="composer__label" htmlFor={`${id}-about`}>
        Describe your project
      </label>
      <textarea
        id={`${id}-about`}
        className="composer__field describe__field"
        rows={3}
        value={about}
        placeholder="For example: A booking website for a small clinic, with online payment, built by four students over a term"
        aria-describedby={`${id}-about-help`}
        aria-invalid={tooLong || undefined}
        disabled={waiting}
        onChange={(event) => {
          dictation.stop();
          setAsking(false);
          setAbout(event.target.value);
        }}
      />
      <div className="describe__foot">
        <p id={`${id}-about-help`} className={tooLong ? 'composer__help composer__help--error' : 'composer__help'}>
          {tooLong
            ? `A description can be at most ${MAX_DESCRIPTION_CHARS.toLocaleString('en')} characters. This one has ${length.toLocaleString('en')}.`
            : 'The assistant proposes tasks, durations and their order for you to correct.'}
        </p>
        {dictation.supported && (
          <MicButton
            listening={dictation.listening}
            onStart={() => dictation.start(about)}
            onStop={dictation.stop}
            disabled={waiting}
            what="description"
          />
        )}
        <button type="submit" className="button button--primary" disabled={waiting || tooLong || length === 0}>
          {waiting ? 'Drafting…' : 'Draft a plan'}
        </button>
      </div>
      {dictation.listening && (
        <p className="composer__heard" role="status">
          Listening. Your browser’s speech service turns what you say into text; nothing is sent until you press Draft a
          plan.
        </p>
      )}
      {dictation.problem && !dictation.listening && (
        <p className="composer__heard composer__heard--problem" role="alert">
          {dictation.problem}
        </p>
      )}
      {waiting && (
        <p className="describe__note" role="status">
          Drafting a plan. This can take a little while.{' '}
          <button
            type="button"
            className="button button--quiet"
            onClick={() => {
              inFlight.current?.abort();
              setWaiting(false);
            }}
          >
            Stop waiting
          </button>
        </p>
      )}
      {asking && !waiting && (
        <p className="describe__note" role="alert">
          A draft replaces the tasks below.{' '}
          <button type="button" className="button button--quiet" onClick={() => void go()}>
            Replace them
          </button>{' '}
          <button type="button" className="button button--quiet" onClick={() => setAsking(false)}>
            Keep them
          </button>
        </p>
      )}
      {problem && !waiting && (
        <p className="describe__note describe__note--problem" role="alert">
          {problem}
        </p>
      )}
    </form>
  );
}

/** What the chart depends on: a name is not part of it. */
const fingerprint = (draft: Draft) => JSON.stringify([draft.start, draft.tasks, draft.holidays]);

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

  // Saved schedules: null until the server says it keeps them, and for good if it does not.
  const [list, setList] = useState<SavedScheduleSummary[] | null>(null);
  const [kept, setKept] = useState<Kept>(loadKept);
  const [saveSaid, setSaveSaid] = useState<string | null>(null);
  const [saveProblem, setSaveProblem] = useState<string | null>(null);
  const [working, setWorking] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  useEffect(() => saveKept(kept), [kept]);

  // Draft plans: offered only once the server has said it writes them.
  const [canDraft, setCanDraft] = useState(false);
  const [drafted, setDrafted] = useState<Drafted | null>(loadDrafted);
  useEffect(() => saveDrafted(drafted), [drafted]);
  useEffect(() => {
    if (!client.canDraftPlan || !client.draftPlan) return;
    const stop = new AbortController();
    client
      .canDraftPlan(stop.signal)
      .then((can) => !stop.signal.aborted && setCanDraft(can))
      .catch(() => undefined);
    return () => stop.abort();
  }, [client]);

  function takeDraft(plan: PlanDraft) {
    inFlight.current?.abort();
    setBusy(false);
    const next = draftFrom(plan.draft);
    change(next);
    setDrawn({ schedule: plan.schedule, from: fingerprint(next) });
    setKept({ id: null, name: '' });
    setSaveSaid(null);
    setSaveProblem(null);
    setDrafted({ notice: plan.notice, assumptions: plan.assumptions, target: plan.target_days });
  }

  async function refresh() {
    try {
      setList((await client.listSavedSchedules?.()) ?? null);
    } catch {
      // The list is then as it was; saving and opening say what went wrong when tried.
    }
  }
  useEffect(() => {
    void refresh();
    // Once, when the page opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const said = (error: unknown): string => {
    if (error instanceof AssistantApiError && error.code === 'invalid_schedule' && error.message) return error.message;
    const copy = errorCopy(error instanceof AssistantApiError ? error.code : 'unknown');
    return `${copy.title}. ${copy.advice}`;
  };

  async function save(asNew: boolean) {
    setSaveSaid(null);
    setSaveProblem(null);
    const name = kept.name.trim();
    if (!name) {
      setSaveProblem('Give the schedule a name to save it under.');
      return;
    }
    const read = readDraft(draft);
    if ('problems' in read) {
      setProblems(read.problems);
      setSaveProblem('Correct the tasks above, then save.');
      return;
    }
    const input = { name, start_date: draft.start, tasks: read.tasks, holidays: draft.holidays };
    const replacing = kept.id !== null && !asNew;
    setWorking('save');
    try {
      const stored = replacing ? await client.replaceSavedSchedule!(kept.id!, input) : await client.createSavedSchedule!(input);
      setKept({ id: stored.id, name: stored.name });
      setSaveSaid(replacing ? 'Changes saved.' : 'Saved.');
    } catch (error) {
      if (error instanceof AssistantApiError && error.code === 'saved_schedule_not_found') {
        setKept({ id: null, name });
        setSaveProblem('That saved schedule has been deleted. Save again to keep this as a new one.');
      } else setSaveProblem(said(error));
    } finally {
      setWorking(null);
      void refresh();
    }
  }

  async function openSaved(item: SavedScheduleSummary) {
    setSaveSaid(null);
    setSaveProblem(null);
    setWorking(item.id);
    try {
      const stored = await client.getSavedSchedule!(item.id);
      const next = draftFrom(stored);
      change(next);
      setDrafted(null);
      setKept({ id: stored.id, name: stored.name });
      await drawDraft(next);
    } catch (error) {
      setSaveProblem(said(error));
      void refresh();
    } finally {
      setWorking(null);
    }
  }

  async function removeSaved(item: SavedScheduleSummary) {
    setSaveSaid(null);
    setSaveProblem(null);
    setWorking(item.id);
    try {
      await client.deleteSavedSchedule!(item.id);
    } catch (error) {
      // Already gone is what was asked for.
      if (!(error instanceof AssistantApiError && error.code === 'saved_schedule_not_found')) {
        setSaveProblem(said(error));
        setWorking(null);
        return;
      }
    }
    // What is in the fields stays; it is just no longer tied to a saved one.
    if (kept.id === item.id) setKept({ id: null, name: kept.name });
    setDeleting(null);
    setWorking(null);
    setSaveSaid(`“${item.name}” was deleted.`);
    void refresh();
  }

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
    await drawDraft(draft);
  }

  async function drawDraft(draft: Draft) {
    const read = readDraft(draft);
    if ('problems' in read) {
      setProblems(read.problems);
      return;
    }
    const from = fingerprint(draft);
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
  const stale = drawn !== null && drawn.from !== fingerprint(draft);

  return (
    <main className={list !== null ? 'main sched sched--saved' : 'main sched'}>
      <section className="listing sched__build" aria-labelledby="schedule-heading">
        <header className="sched__head">
          <h2 id="schedule-heading" className="listing__title">
            Schedule and critical path
          </h2>
          <p className="listing__intro">
            Enter the tasks, how long each takes and what it comes after. A program, not the language model, works out
            the dates and the critical path.
          </p>
        </header>

        {canDraft && (
          <div className="sched__step">
            <h3 className="sched__label">
              Start from a description <span className="sched__optional">optional</span>
            </h3>
            <Describe
              client={client}
              start={draft.start}
              replaces={!untouched}
              onDrafted={takeDraft}
              onGone={() => setCanDraft(false)}
            />
          </div>
        )}

        {drafted && (
          <section className="drafted" aria-label="About this draft">
            <p className="drafted__tag">Draft</p>
            <p className="drafted__notice">{drafted.notice}</p>
            {drafted.assumptions.length > 0 && (
              <>
                <p className="drafted__lead">What the assistant assumed:</p>
                <ul className="drafted__list">
                  {drafted.assumptions.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </>
            )}
          </section>
        )}

        <form className="plan" onSubmit={(event) => void draw(event)} noValidate aria-label="Tasks to schedule">
          <h3 className="sched__label">Dates</h3>
          <div className="sched__dates">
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
                Monday to Friday are working days.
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
                {dayOffNote ?? 'Holidays and other days nobody works.'}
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
          </div>

          <h3 className="sched__label">Tasks</h3>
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
          <div className="sched__under">
            <button type="button" className="sched__add" disabled={draft.tasks.length >= MAX_TASKS} onClick={add}>
              <Icon name="plus" />
              Add a task
            </button>
            <p className="composer__help">“Comes after” takes the letters of the tasks that must finish first, such as “A, B”.</p>
          </div>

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
                  setKept({ id: null, name: '' });
                  setSaveSaid(null);
                  setSaveProblem(null);
                  setDrafted(null);
                  change(blankDraft());
                }}
              >
                Start over
              </button>
            )}
          </div>

          {list !== null && (
            <div className="plan__save" role="group" aria-label="Save this schedule">
              <div className="plan__field">
                <label className="composer__label" htmlFor={`${id}-save-name`}>
                  Save as
                </label>
                <input
                  id={`${id}-save-name`}
                  className="sign-in__field"
                  type="text"
                  value={kept.name}
                  maxLength={MAX_SAVED_NAME_CHARS}
                  placeholder="A name for this schedule"
                  autoComplete="off"
                  onChange={(event) => {
                    setKept({ ...kept, name: event.target.value });
                    setSaveProblem(null);
                  }}
                />
              </div>
              <button type="button" className="button button--quiet" disabled={working !== null} onClick={() => void save(false)}>
                {working === 'save' ? 'Saving…' : kept.id !== null ? 'Save changes' : 'Save'}
              </button>
              {kept.id !== null && (
                <button type="button" className="button button--quiet" disabled={working !== null} onClick={() => void save(true)}>
                  Save as new
                </button>
              )}
            </div>
          )}
          {list !== null && (
            <p className="composer__help">Kept in your account. The dates are worked out again each time you open it.</p>
          )}
          <p role="status" className="plan__saved-note">
            {saveSaid}
          </p>
          {saveProblem && (
            <p role="alert" className="plan__problems">
              {saveProblem}
            </p>
          )}
        </form>
      </section>

      {drawn && (
        <section className="listing plan__result sched__result" aria-label="The schedule">
          {stale && (
            <p role="status" className="plan__stale">
              You have changed the tasks since this was drawn. Draw it again to bring it up to date.
            </p>
          )}
          {drafted?.target != null && drawn.schedule.duration_days > drafted.target && (
            <p role="status" className="plan__stale">
              This plan takes {drawn.schedule.duration_days} working days; your description gave {drafted.target}. Shorten
              tasks, or let more of them run side by side, and draw it again.
            </p>
          )}
          <Gantt schedule={drawn.schedule} />
          {/* Only what is on the chart is sent: an edit has to be drawn first. */}
          {onAsk && !stale && <ToJira client={client} schedule={drawn.schedule} onAsk={onAsk} />}
        </section>
      )}

      {list !== null && (
        <section className="listing sched__saved" aria-labelledby={`${id}-saved-heading`}>
          <h3 id={`${id}-saved-heading`} className="listing__sub">
            Saved schedules
          </h3>
          {list.length === 0 ? (
            <p className="listing__intro">None yet. Name a schedule and press Save.</p>
          ) : (
            <ul className="saved">
              {list.map((item) => (
                <li key={item.id} className={item.id === kept.id ? 'saved__item saved__item--open' : 'saved__item'}>
                  <div className="saved__main">
                    <span className="saved__name">{item.name}</span>
                    <span className="muted">
                      {plural(item.task_count, 'task', 'tasks')} · starts {longDate(item.start_date)} · saved {formatWhen(item.updated_at)}
                      {item.id === kept.id && ' · open now'}
                    </span>
                  </div>
                  {deleting === item.id ? (
                    <div className="saved__buttons">
                      <button
                        type="button"
                        className="button button--danger button--small"
                        disabled={working !== null}
                        onClick={() => void removeSaved(item)}
                      >
                        Delete for good
                      </button>
                      <button type="button" className="button button--quiet button--small" onClick={() => setDeleting(null)}>
                        Keep
                      </button>
                    </div>
                  ) : (
                    <div className="saved__buttons">
                      <button
                        type="button"
                        className="button button--quiet button--small"
                        disabled={working !== null}
                        onClick={() => void openSaved(item)}
                      >
                        {working === item.id ? 'Opening…' : 'Open'}
                        <span className="visually-hidden"> {item.name}</span>
                      </button>
                      <button type="button" className="button button--quiet button--small" onClick={() => setDeleting(item.id)}>
                        Delete<span className="visually-hidden"> {item.name}</span>
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </main>
  );
}
