import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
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
function workingDates(start: string, days: number, off: ReadonlySet<string>): string[] {
  const date = at(start);
  const dates: string[] = [];
  // Bounded, so a schedule whose holidays leave no working day cannot hang the page.
  for (let looked = 0; dates.length < days && looked < days * 7 + off.size + 7; looked += 1) {
    const weekday = date.getUTCDay();
    const iso = date.toISOString().slice(0, 10);
    if (weekday !== 0 && weekday !== 6 && !off.has(iso)) dates.push(iso);
    date.setUTCDate(date.getUTCDate() + 1);
  }
  return dates;
}

const THEME_KEY = 'aipm.chart.theme';

function storedDark(): boolean {
  try {
    return window.localStorage.getItem(THEME_KEY) === 'dark';
  } catch {
    return false;
  }
}

interface Arrow {
  from: string;
  to: string;
  critical: boolean;
  /** The line, in the frame's own pixels. Empty until the bars have been measured. */
  d: string;
  /** Where the head points, at the top of the later task's bar. */
  tip: { x: number; y: number } | null;
}

/** How far into the later bar the line comes down, so the head sits on the bar and not on its corner. */
const INSET = 7;

/**
 * One arrow per dependency, from the end of the earlier bar to the top of the
 * later one. The rows are table rows of differing heights, so the bars are
 * measured where the browser put them, and again whenever the frame changes size.
 */
function useArrows(schedule: Schedule, frame: React.RefObject<HTMLDivElement | null>): Arrow[] {
  const [boxes, setBoxes] = useState<Map<string, { left: number; right: number; top: number; middle: number }>>(new Map());

  useLayoutEffect(() => {
    const node = frame.current;
    if (!node) return;
    const measure = () => {
      const origin = node.getBoundingClientRect();
      const next = new Map<string, { left: number; right: number; top: number; middle: number }>();
      node.querySelectorAll<HTMLElement>('[data-bar]').forEach((bar) => {
        const box = bar.getBoundingClientRect();
        if (box.width === 0) return;
        next.set(bar.dataset.bar ?? '', {
          left: box.left - origin.left + node.scrollLeft,
          right: box.right - origin.left + node.scrollLeft,
          top: box.top - origin.top + node.scrollTop,
          middle: box.top - origin.top + node.scrollTop + box.height / 2,
        });
      });
      setBoxes(next);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const watcher = new ResizeObserver(measure);
    watcher.observe(node);
    const table = node.querySelector('table');
    if (table) watcher.observe(table);
    return () => watcher.disconnect();
  }, [schedule, frame]);

  const critical = new Set(schedule.tasks.filter((task) => task.critical).map((task) => task.id));
  return schedule.tasks.flatMap((task) =>
    task.depends_on.map((needed): Arrow => {
      const from = boxes.get(needed);
      const to = boxes.get(task.id);
      // Critical when the later task starts the working day after the earlier one ends, and neither can slip.
      const earlier = schedule.tasks.find((other) => other.id === needed);
      const tight =
        critical.has(needed) && critical.has(task.id) && earlier !== undefined && earlier.earliest_finish + 1 === task.earliest_start;
      if (!from || !to) return { from: needed, to: task.id, critical: tight, d: '', tip: null };
      const x = to.left + Math.min(INSET, (to.right - to.left) / 2);
      const y = to.top - 1;
      return { from: needed, to: task.id, critical: tight, d: `M${from.right} ${from.middle}H${x}V${y - 4}`, tip: { x, y } };
    }),
  );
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
        data-bar={task.id}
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
  const off = new Set(schedule.holidays ?? []);
  const dates = workingDates(schedule.start_date, total, off);
  // The server lists only the days off that fell on a working day of the project.
  const skipped = [...off].filter((date) => date >= schedule.start_date && date <= schedule.finish_date).sort();
  const names = new Map(schedule.tasks.map((task) => [task.id, task.name]));
  const name = (id: string) => names.get(id) ?? id;

  // A tick at the start of each working week; fewer when there are too many to label.
  const weeks = Math.ceil(total / 5);
  const every = Math.ceil(weeks / 8);
  const ticks = Array.from({ length: weeks }, (_unused, week) => week * 5).filter((_day, week) => week % every === 0);

  const frame = useRef<HTMLDivElement>(null);
  const arrows = useArrows(schedule, frame);
  const [dark, setDark] = useState(storedDark);
  useEffect(() => {
    try {
      window.localStorage.setItem(THEME_KEY, dark ? 'dark' : 'light');
    } catch {
      // The choice then lasts only while the page is open.
    }
  }, [dark]);

  const anySlack = schedule.tasks.some((task) => task.slack_days > 0);
  const anyOther = schedule.tasks.some((task) => !task.critical);

  return (
    <section className={dark ? 'gantt gantt--dark' : 'gantt'} aria-labelledby={heading}>
      <div className="gantt__head">
        <h3 className="gantt__title" id={heading}>
          Schedule
        </h3>
        <button type="button" className="gantt__theme" aria-pressed={dark} onClick={() => setDark((now) => !now)}>
          Dark chart
        </button>
      </div>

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
      <div className="gantt__scroll" ref={frame} tabIndex={0} role="group" aria-label="Schedule chart, scrolls sideways">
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
                      {dates[day] ? short(dates[day]) : ''}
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
        {/* Each "after ..." under a task's name says the same in words. */}
        {arrows.length > 0 && (
          <svg className="gantt__arrows" aria-hidden="true" focusable="false">
            {arrows.map((arrow) => (
              <g
                key={`${arrow.from}>${arrow.to}`}
                className={arrow.critical ? 'gantt__arrow gantt__arrow--critical' : 'gantt__arrow'}
                data-from={arrow.from}
                data-to={arrow.to}
              >
                {arrow.tip && (
                  <>
                    <path d={arrow.d} />
                    <polygon
                      points={`${arrow.tip.x - 3.5},${arrow.tip.y - 5} ${arrow.tip.x + 3.5},${arrow.tip.y - 5} ${arrow.tip.x},${arrow.tip.y}`}
                    />
                  </>
                )}
              </g>
            ))}
          </svg>
        )}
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
        {arrows.length > 0 && (
          <li>
            <svg className="gantt__swatch gantt__swatch--arrow" viewBox="0 0 24 12" aria-hidden="true" focusable="false">
              <path d="M1 3H18V6" />
              <polygon points="14.5,6 21.5,6 18,11" />
            </svg>
            Must finish first
          </li>
        )}
      </ul>
      <p className="gantt__note">
        Days are working days, Monday to Friday.{' '}
        {skipped.length > 0 ? (
          <>
            {plural(skipped.length, 'day off is', 'days off are')} left out: {skipped.map(short).join(', ')}.
          </>
        ) : (
          'Holidays are not taken into account.'
        )}
      </p>
    </section>
  );
}
