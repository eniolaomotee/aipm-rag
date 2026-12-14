import { useId } from 'react';
import type { Schedule, ScheduledTask } from '../api/types';
import { plural } from '../lib/format';

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

// Written out here, not left to the browser's locale data, so that a date reads the same everywhere.
const at = (date: string) => new Date(`${date}T00:00:00Z`);
const short = (date: string) => `${at(date).getUTCDate()} ${MONTHS[at(date).getUTCMonth()].slice(0, 3)}`;
const full = (date: string) =>
  `${WEEKDAYS[at(date).getUTCDay()]} ${at(date).getUTCDate()} ${MONTHS[at(date).getUTCMonth()]} ${at(date).getUTCFullYear()}`;

/** The calendar date of each working day of the project, day 1 first. Weekends are skipped, as the server skips them. */
function workingDates(start: string, days: number): string[] {
  const date = at(start);
  const dates: string[] = [];
  while (dates.length < days) {
    const weekday = date.getUTCDay();
    if (weekday !== 0 && weekday !== 6) dates.push(date.toISOString().slice(0, 10));
    date.setUTCDate(date.getUTCDate() + 1);
  }
  return dates;
}

/** As a share of the chart's width. Day numbers start at 1 and a task covers both its ends. */
const share = (days: number, total: number) => `${(days / total) * 100}%`;

function Bar({ task, total }: { task: ScheduledTask; total: number }) {
  const when = `${task.name}: ${short(task.start_date)} to ${short(task.finish_date)}, ${plural(task.duration_days, 'working day', 'working days')}`;
  return (
    // The row's other cells say all of this in words; the drawing is for the eye.
    <div className="gantt__track" aria-hidden="true">
      <span
        className={task.critical ? 'gantt__bar gantt__bar--critical' : 'gantt__bar'}
        style={{ left: share(task.earliest_start - 1, total), width: share(task.duration_days, total) }}
        title={`${when}${task.critical ? '. Critical: it cannot slip.' : ''}`}
      />
      {task.slack_days > 0 && (
        <span
          className="gantt__slack"
          style={{ left: share(task.earliest_finish, total), width: share(task.slack_days, total) }}
          title={`${task.name} can slip ${plural(task.slack_days, 'working day', 'working days')} without delaying the finish`}
        />
      )}
    </div>
  );
}

/**
 * A schedule as a Gantt chart: one row per task, a bar from its earliest
 * start to its earliest finish on an axis of working days, and behind it the
 * room it has to slip. Critical tasks are named as such in words as well as
 * colour. The chart is a table, so it reads the same without the bars.
 */
export function Gantt({ schedule }: { schedule: Schedule }) {
  const heading = useId();
  const total = schedule.duration_days;
  const dates = workingDates(schedule.start_date, total);
  const names = new Map(schedule.tasks.map((task) => [task.id, task.name]));
  const name = (id: string) => names.get(id) ?? id;

  // A tick at the start of each working week; fewer when there are too many to label.
  const weeks = Math.ceil(total / 5);
  const every = Math.ceil(weeks / 8);
  const ticks = Array.from({ length: weeks }, (_unused, week) => week * 5).filter((_day, week) => week % every === 0);

  const anySlack = schedule.tasks.some((task) => task.slack_days > 0);
  const anyOther = schedule.tasks.some((task) => !task.critical);

  return (
    <section className="gantt" aria-labelledby={heading}>
      <h3 className="gantt__title" id={heading}>
        Schedule
      </h3>

      <dl className="gantt__figures">
        <div>
          <dt>Starts</dt>
          <dd>
            <time dateTime={schedule.start_date}>{full(schedule.start_date)}</time>
          </dd>
        </div>
        <div>
          <dt>Finishes</dt>
          <dd>
            <time dateTime={schedule.finish_date}>{full(schedule.finish_date)}</time>
          </dd>
        </div>
        <div>
          <dt>Length</dt>
          <dd>{plural(total, 'working day', 'working days')}</dd>
        </div>
      </dl>

      {schedule.critical_path.length > 0 && (
        <div className="gantt__path">
          <p className="gantt__path-label" id={`${heading}-path`}>
            Critical path
          </p>
          <ol aria-labelledby={`${heading}-path`}>
            {schedule.critical_path.map((id) => (
              <li key={id}>{name(id)}</li>
            ))}
          </ol>
          <p className="gantt__path-note">A delay to any of these delays the finish.</p>
        </div>
      )}

      {/* The table is wider than a phone: it scrolls sideways inside its frame, and can be reached by keyboard. */}
      <div className="gantt__scroll" tabIndex={0} role="group" aria-label="Schedule chart, scrolls sideways">
        <table className="gantt__table">
          <caption className="visually-hidden">Each task with its dates, its room to slip and its bar on the chart</caption>
          <thead>
            <tr>
              <th scope="col">Task</th>
              <th scope="col">Dates</th>
              <th scope="col">Can slip</th>
              <th scope="col" className="gantt__axis-cell">
                <span className="visually-hidden">Chart</span>
                <div className="gantt__axis" aria-hidden="true">
                  {ticks.map((day) => (
                    <span key={day} style={{ left: share(day, total) }}>
                      {short(dates[day])}
                    </span>
                  ))}
                </div>
              </th>
            </tr>
          </thead>
          <tbody>
            {schedule.tasks.map((task) => (
              <tr key={task.id} className={task.critical ? 'gantt__row gantt__row--critical' : 'gantt__row'}>
                <th scope="row">
                  <span className="gantt__name">{task.name}</span>
                  {task.critical && <span className="gantt__tag">Critical</span>}
                  {task.depends_on.length > 0 && (
                    <span className="gantt__after">after {task.depends_on.map(name).join(', ')}</span>
                  )}
                </th>
                <td className="gantt__dates">
                  <time dateTime={task.start_date}>{short(task.start_date)}</time>
                  {task.finish_date !== task.start_date && (
                    <>
                      {' – '}
                      <time dateTime={task.finish_date}>{short(task.finish_date)}</time>
                    </>
                  )}
                  <span className="gantt__days">{plural(task.duration_days, 'day', 'days')}</span>
                </td>
                <td className="gantt__slip">{task.slack_days === 0 ? 'No' : plural(task.slack_days, 'day', 'days')}</td>
                <td className="gantt__chart-cell" style={{ ['--weeks' as string]: String(total / 5) }}>
                  <Bar task={task} total={total} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <ul className="gantt__legend" aria-label="Key">
        <li>
          <span className="gantt__swatch gantt__swatch--critical" aria-hidden="true" />
          Critical: cannot slip
        </li>
        {anyOther && (
          <li>
            <span className="gantt__swatch" aria-hidden="true" />
            Has room to slip
          </li>
        )}
        {anySlack && (
          <li>
            <span className="gantt__swatch gantt__swatch--slack" aria-hidden="true" />
            The room it has
          </li>
        )}
      </ul>
      <p className="gantt__note">Days are working days, Monday to Friday. Holidays are not taken into account.</p>
    </section>
  );
}
