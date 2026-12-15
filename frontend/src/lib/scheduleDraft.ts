import { MAX_HOLIDAYS, type ScheduleTask } from '../api/types';

/**
 * The task list being typed on the Schedule page.
 *
 * Kept for the life of the tab, so a look at another page does not lose it,
 * and dropped at sign-out. It is never sent anywhere but to the scheduler.
 */

/** A task as typed: every field is text until it is checked. */
export interface DraftTask {
  id: string;
  name: string;
  days: string;
  /** The ids of the tasks it comes after, as typed: "A, B". */
  after: string;
}

export interface Draft {
  start: string;
  tasks: DraftTask[];
  /** Days nobody works besides weekends, `YYYY-MM-DD`, in date order. */
  holidays: string[];
}

export const MAX_TASKS = 60;
export const MAX_NAME_CHARS = 120;
export const MAX_DAYS = 365;
export const MAX_AFTER = 20;

const KEY = 'aipm.schedule.draft';
const KEPT_KEY = 'aipm.schedule.kept';
const DRAFTED_KEY = 'aipm.schedule.drafted';
const DATE = /^\d{4}-\d{2}-\d{2}$/;

/** A day off added to a list, kept unique and in date order. */
export function withHoliday(holidays: string[], date: string): string[] {
  return DATE.test(date) && !holidays.includes(date) ? [...holidays, date].sort() : holidays;
}

/** Whether a date falls on a Saturday or Sunday, which is never a working day anyway. */
export function isWeekend(date: string): boolean {
  const weekday = new Date(`${date}T00:00:00Z`).getUTCDay();
  return weekday === 0 || weekday === 6;
}
const LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';

function storage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

/** Today in the user's own time zone, as the date field writes it. */
export function today(now: Date = new Date()): string {
  const two = (value: number) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

/** The next id not in use: A to Z, then T27, T28 and so on. */
export function nextId(tasks: Array<Pick<DraftTask, 'id'>>): string {
  const used = new Set(tasks.map((task) => task.id.toUpperCase()));
  for (const letter of LETTERS) if (!used.has(letter)) return letter;
  for (let number = LETTERS.length + 1; ; number += 1) if (!used.has(`T${number}`)) return `T${number}`;
}

export function blankTask(tasks: DraftTask[]): DraftTask {
  return { id: nextId(tasks), name: '', days: '', after: '' };
}

/** A small project to look at before typing one's own. */
export const EXAMPLE_TASKS: DraftTask[] = [
  { id: 'A', name: 'Agree the scope', days: '3', after: '' },
  { id: 'B', name: 'Design the solution', days: '5', after: 'A' },
  { id: 'C', name: 'Build it', days: '8', after: 'B' },
  { id: 'D', name: 'Write the user guide', days: '2', after: 'A' },
  { id: 'E', name: 'Test', days: '4', after: 'C' },
  { id: 'F', name: 'Train the users', days: '2', after: 'D' },
  { id: 'G', name: 'Go live', days: '1', after: 'E, F' },
];

export function blankDraft(): Draft {
  return { start: today(), tasks: [blankTask([])], holidays: [] };
}

/** The ids named in an "after" field. Commas and spaces both separate. */
export function idsIn(after: string): string[] {
  return after.split(/[\s,;]+/).filter(Boolean);
}

/** A task removed, and with it every mention of it in the others. */
export function without(tasks: DraftTask[], id: string): DraftTask[] {
  return tasks
    .filter((task) => task.id !== id)
    .map((task) => ({
      ...task,
      after: idsIn(task.after)
        .filter((named) => named.toUpperCase() !== id.toUpperCase())
        .join(', '),
    }));
}

export interface Problem {
  /** The task and field at fault, for marking it. Absent for the start date. */
  at?: { id: string; field: 'name' | 'days' | 'after' };
  message: string;
}

/**
 * The draft as the scheduler takes it, or what stops it being sent. These are
 * the checks the server makes too; making them here names the field.
 */
export function readDraft(draft: Draft): { tasks: ScheduleTask[] } | { problems: Problem[] } {
  const problems: Problem[] = [];
  if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.start)) problems.push({ message: 'Choose the date the project starts.' });
  const known = new Map(draft.tasks.map((task) => [task.id.toUpperCase(), task.id]));
  const tasks: ScheduleTask[] = [];

  for (const task of draft.tasks) {
    const name = task.name.trim();
    if (!name) problems.push({ at: { id: task.id, field: 'name' }, message: `Task ${task.id} needs a name.` });

    const days = Number(task.days.trim());
    const whole = /^\d+$/.test(task.days.trim()) && days >= 1 && days <= MAX_DAYS;
    if (!whole) {
      problems.push({
        at: { id: task.id, field: 'days' },
        message: `Task ${task.id} needs a length in whole working days, from 1 to ${MAX_DAYS}.`,
      });
    }

    const after: string[] = [];
    for (const named of idsIn(task.after)) {
      const id = known.get(named.toUpperCase());
      if (id === undefined) {
        problems.push({ at: { id: task.id, field: 'after' }, message: `Task ${task.id} comes after “${named}”, which is not in the list.` });
      } else if (id === task.id) {
        problems.push({ at: { id: task.id, field: 'after' }, message: `Task ${task.id} cannot come after itself.` });
      } else if (!after.includes(id)) {
        after.push(id);
      }
    }
    if (after.length > MAX_AFTER) {
      problems.push({ at: { id: task.id, field: 'after' }, message: `Task ${task.id} can come after at most ${MAX_AFTER} tasks.` });
    }

    tasks.push({ id: task.id, name, duration_days: days, depends_on: after });
  }
  return problems.length > 0 ? { problems } : { tasks };
}

function isDraft(value: unknown): value is Draft {
  if (typeof value !== 'object' || value === null) return false;
  const { start, tasks, holidays } = value as Record<string, unknown>;
  return (
    typeof start === 'string' &&
    Array.isArray(holidays) &&
    holidays.length <= MAX_HOLIDAYS &&
    holidays.every((date) => typeof date === 'string' && DATE.test(date)) &&
    Array.isArray(tasks) &&
    tasks.length >= 1 &&
    tasks.length <= MAX_TASKS &&
    tasks.every(
      (task) =>
        typeof task === 'object' &&
        task !== null &&
        ['id', 'name', 'days', 'after'].every((field) => typeof (task as Record<string, unknown>)[field] === 'string'),
    )
  );
}

export function loadDraft(): Draft | null {
  try {
    const raw = storage()?.getItem(KEY);
    const value: unknown = raw ? JSON.parse(raw) : null;
    // A draft from before days off could be given has none.
    if (typeof value === 'object' && value !== null && !('holidays' in value)) (value as Draft).holidays = [];
    return isDraft(value) ? value : null;
  } catch {
    return null;
  }
}

export function saveDraft(draft: Draft): void {
  try {
    storage()?.setItem(KEY, JSON.stringify(draft));
  } catch {
    // The draft then lasts only while the page is open.
  }
}

/** Which saved schedule the draft came from, if any, and the name it goes by. */
export interface Kept {
  id: string | null;
  name: string;
}

export function loadKept(): Kept {
  try {
    const value: unknown = JSON.parse(storage()?.getItem(KEPT_KEY) ?? 'null');
    if (typeof value === 'object' && value !== null) {
      const { id, name } = value as Record<string, unknown>;
      if ((typeof id === 'string' || id === null) && typeof name === 'string') return { id, name };
    }
  } catch {
    // Nothing kept that can be read.
  }
  return { id: null, name: '' };
}

export function saveKept(kept: Kept): void {
  try {
    storage()?.setItem(KEPT_KEY, JSON.stringify(kept));
  } catch {
    // It then lasts only while the page is open.
  }
}

/** A saved schedule's tasks as the page's fields hold them. */
export function draftFrom(saved: { start_date: string; tasks: ScheduleTask[]; holidays: string[] }): Draft {
  return {
    start: saved.start_date,
    tasks: saved.tasks.map((task) => ({
      id: task.id,
      name: task.name,
      days: String(task.duration_days),
      after: task.depends_on.join(', '),
    })),
    holidays: [...saved.holidays].sort(),
  };
}

export function clearDraft(): void {
  try {
    storage()?.removeItem(DRAFTED_KEY);
    storage()?.removeItem(KEPT_KEY);
    storage()?.removeItem(KEY);
  } catch {
    // Nothing to remove from.
  }
}

/**
 * What came with a plan the assistant drafted: the server's notice and the
 * model's assumptions. Kept beside the tasks for as long as they are the
 * drafted ones, so the label does not come off on a reload.
 */
export interface Drafted {
  notice: string;
  assumptions: string[];
  /** The working days the description allowed, if it said. */
  target: number | null;
}

export function loadDrafted(): Drafted | null {
  try {
    const value: unknown = JSON.parse(storage()?.getItem(DRAFTED_KEY) ?? 'null');
    if (typeof value === 'object' && value !== null) {
      const { notice, assumptions, target } = value as Record<string, unknown>;
      if (typeof notice === 'string' && Array.isArray(assumptions) && assumptions.every((item) => typeof item === 'string')) {
        return { notice, assumptions: assumptions as string[], target: typeof target === 'number' ? target : null };
      }
    }
  } catch {
    // Nothing kept that can be read.
  }
  return null;
}

export function saveDrafted(drafted: Drafted | null): void {
  try {
    if (drafted) storage()?.setItem(DRAFTED_KEY, JSON.stringify(drafted));
    else storage()?.removeItem(DRAFTED_KEY);
  } catch {
    // It then lasts only while the page is open.
  }
}
