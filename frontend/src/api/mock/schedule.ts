import type { Schedule, ScheduledTask, ScheduleTask } from '../types';

/**
 * The mock's stand-in for the backend's scheduler: the critical path method
 * over working days (Monday to Friday), finish-to-start with no lag. Day
 * numbers start at 1 and both ends of a task are inclusive, as in
 * docs/api.md, "Schedules and the critical path".
 */

const iso = (date: Date) => date.toISOString().slice(0, 10);

/** The date of working day `number`, the first working day on or after `start` being day 1. */
function workingDay(start: string, number: number, off: ReadonlySet<string> = new Set()): string {
  const date = new Date(`${start}T00:00:00Z`);
  const weekend = () => date.getUTCDay() === 0 || date.getUTCDay() === 6 || off.has(iso(date));
  while (weekend()) date.setUTCDate(date.getUTCDate() + 1);
  for (let day = 1; day < number; day++) {
    do date.setUTCDate(date.getUTCDate() + 1);
    while (weekend());
  }
  return iso(date);
}

export class InvalidSchedule extends Error {}

export function computeSchedule(startDate: string, tasks: ScheduleTask[], holidays: string[] = []): Schedule {
  const off = new Set(holidays);
  if (tasks.length < 1 || tasks.length > 60) throw new InvalidSchedule('Give between 1 and 60 tasks.');
  const byId = new Map<string, ScheduleTask>();
  for (const task of tasks) {
    if (byId.has(task.id)) throw new InvalidSchedule(`Two tasks have the id "${task.id}".`);
    byId.set(task.id, task);
  }
  for (const task of tasks) {
    for (const needed of task.depends_on) {
      if (needed === task.id) throw new InvalidSchedule(`Task "${task.id}" depends on itself.`);
      if (!byId.has(needed)) throw new InvalidSchedule(`Task "${task.id}" depends on "${needed}", which is not in the list.`);
    }
  }

  // Dependency order: a task is placed once everything it depends on has been.
  const ordered: ScheduleTask[] = [];
  const placed = new Set<string>();
  while (ordered.length < tasks.length) {
    const ready = tasks.filter((task) => !placed.has(task.id) && task.depends_on.every((id) => placed.has(id)));
    if (ready.length === 0) {
      const [first, second] = tasks.filter((task) => !placed.has(task.id));
      throw new InvalidSchedule(
        `Tasks "${first.id}" and "${(second ?? first).id}" depend on each other, directly or through other tasks.`,
      );
    }
    for (const task of ready) {
      ordered.push(task);
      placed.add(task.id);
    }
  }

  const earliestFinish = new Map<string, number>();
  for (const task of ordered) {
    const start = Math.max(0, ...task.depends_on.map((id) => earliestFinish.get(id)!)) + 1;
    earliestFinish.set(task.id, start + task.duration_days - 1);
  }
  const duration = Math.max(...earliestFinish.values());

  const latestStart = new Map<string, number>();
  for (const task of [...ordered].reverse()) {
    const followers = ordered.filter((other) => other.depends_on.includes(task.id));
    const finish = Math.min(duration, ...followers.map((other) => latestStart.get(other.id)! - 1));
    latestStart.set(task.id, finish - task.duration_days + 1);
  }

  const start = workingDay(startDate, 1, off);
  const scheduled: ScheduledTask[] = ordered.map((task) => {
    const finish = earliestFinish.get(task.id)!;
    const begin = finish - task.duration_days + 1;
    const late = latestStart.get(task.id)!;
    return {
      ...task,
      start_date: workingDay(start, begin, off),
      finish_date: workingDay(start, finish, off),
      earliest_start: begin,
      earliest_finish: finish,
      latest_start: late,
      latest_finish: late + task.duration_days - 1,
      slack_days: late - begin,
      critical: late === begin,
    };
  });

  // One longest chain: from a critical task that ends the project, back through critical predecessors.
  const path: string[] = [];
  let at = scheduled.find((task) => task.critical && task.earliest_finish === duration);
  while (at) {
    path.unshift(at.id);
    const before = at;
    at = scheduled.find(
      (task) => task.critical && before.depends_on.includes(task.id) && task.earliest_finish === before.earliest_start - 1,
    );
  }

  const finishDate = workingDay(start, duration, off);
  return {
    start_date: start,
    finish_date: finishDate,
    duration_days: duration,
    calendar: 'weekdays',
    critical_path: path,
    tasks: scheduled,
    // Those that changed something: a weekday from the start to the finish.
    holidays: [...off]
      .filter((date) => {
        const weekday = new Date(`${date}T00:00:00Z`).getUTCDay();
        return weekday !== 0 && weekday !== 6 && date >= start && date <= finishDate;
      })
      .sort(),
  };
}

/** What the mock schedules when the replies name no tasks it can read. */
export const SAMPLE_TASKS: ScheduleTask[] = [
  { id: 'A', name: 'Write the project charter', duration_days: 3, depends_on: [] },
  { id: 'B', name: 'Gather requirements', duration_days: 5, depends_on: ['A'] },
  { id: 'C', name: 'Design the solution', duration_days: 4, depends_on: ['B'] },
  { id: 'D', name: 'Set up the environment', duration_days: 2, depends_on: ['A'] },
  { id: 'E', name: 'Build', duration_days: 8, depends_on: ['C', 'D'] },
  { id: 'F', name: 'Write the user guide', duration_days: 3, depends_on: ['C'] },
  { id: 'G', name: 'Test and hand over', duration_days: 4, depends_on: ['E', 'F'] },
];

/**
 * Tasks from replies such as "Design, 4 days" (one per line) and "Build after
 * Design". The backend has a model read them; the mock reads only these forms
 * and falls back to the sample.
 */
export function tasksFromReplies(listed: string, dependencies: string): ScheduleTask[] {
  const tasks: ScheduleTask[] = [];
  for (const line of listed.split(/\n|;/)) {
    const found = /^\s*(?:[-*\d.)\s]*)(.+?)[\s,:–-]+(\d{1,3})\s*(?:working\s+)?(?:d|days?)?\s*$/i.exec(line);
    if (!found || tasks.length >= 26) continue;
    tasks.push({ id: String.fromCharCode(65 + tasks.length), name: found[1].trim(), duration_days: Math.max(1, Number(found[2])), depends_on: [] });
  }
  if (tasks.length === 0) return structuredClone(SAMPLE_TASKS);

  const named = (text: string) => tasks.find((task) => task.name.toLowerCase() === text.trim().toLowerCase());
  for (const line of dependencies.split(/\n|;|\./)) {
    const found = /^\s*(.+?)\s+(?:after|depends on|needs|follows)\s+(.+?)\s*$/i.exec(line);
    const task = found && named(found[1]);
    if (!task) continue;
    for (const before of found![2].split(/,|\band\b/)) {
      const needed = named(before);
      if (needed && needed !== task && !task.depends_on.includes(needed.id)) task.depends_on.push(needed.id);
    }
  }
  return tasks;
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

function long(date: string): string {
  const day = new Date(`${date}T00:00:00Z`);
  return `${day.getUTCDate()} ${MONTHS[day.getUTCMonth()]} ${day.getUTCFullYear()}`;
}

/** The sentence that goes with a schedule, as the server writes it from the figures. */
export function describeSchedule(schedule: Schedule): string {
  const name = (id: string) => schedule.tasks.find((task) => task.id === id)?.name ?? id;
  const slack = schedule.tasks.filter((task) => !task.critical);
  return [
    `The project finishes on ${long(schedule.finish_date)}, ${schedule.duration_days} working days after it starts on ${long(schedule.start_date)}.`,
    `Critical path: ${schedule.critical_path.map(name).join(', then ')}. A delay to any of these delays the finish.`,
    slack.length > 0
      ? `With room to slip: ${slack.map((task) => `${task.name} (${task.slack_days} ${task.slack_days === 1 ? 'day' : 'days'})`).join(', ')}.`
      : 'No task has room to slip.',
  ].join('\n\n');
}
