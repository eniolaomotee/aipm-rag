/**
 * A real 200 body of `POST /schedules/draft`, from the hosted model on the
 * backend's draft-plan branch (2026-12-15). The description was: "A booking
 * website for a sports club: members reserve courts and pay online. Six
 * weeks, three students.", with start_date 2026-01-05.
 */
const task = (
  id: string,
  name: string,
  duration_days: number,
  depends_on: string[],
  dates: [string, string],
  days: [number, number, number, number],
  slack_days: number,
) => ({
  id,
  name,
  duration_days,
  depends_on,
  start_date: dates[0],
  finish_date: dates[1],
  earliest_start: days[0],
  earliest_finish: days[1],
  latest_start: days[2],
  latest_finish: days[3],
  slack_days,
  critical: slack_days === 0,
});

const scheduled = [
  task('A', 'Gather detailed requirements from the sports club and members', 4, [], ['2026-01-05', '2026-01-08'], [1, 4, 1, 4], 0),
  task('B', 'Design the website architecture and database schema', 5, ['A'], ['2026-01-09', '2026-01-15'], [5, 9, 5, 9], 0),
  task('C', 'Develop user registration and login functionality', 4, ['B'], ['2026-01-16', '2026-01-21'], [10, 13, 11, 14], 1),
  task('D', 'Implement court reservation system with availability calendar', 5, ['B'], ['2026-01-16', '2026-01-22'], [10, 14, 10, 14], 0),
  task('E', 'Integrate online payment gateway for booking payments', 4, ['B'], ['2026-01-16', '2026-01-21'], [10, 13, 11, 14], 1),
  task('F', 'Develop user interface for booking and payment processes', 5, ['C', 'D', 'E'], ['2026-01-23', '2026-01-29'], [15, 19, 15, 19], 0),
  task('G', 'Test the website functionality and fix bugs', 4, ['F'], ['2026-01-30', '2026-02-04'], [20, 23, 20, 23], 0),
  task('H', 'Deploy the website and provide user documentation', 3, ['G'], ['2026-02-05', '2026-02-09'], [24, 26, 24, 26], 0),
];

export const REAL_PLAN_DRAFT = {
  draft: {
    start_date: '2026-01-05',
    tasks: scheduled.map(({ id, name, duration_days, depends_on }) => ({ id, name, duration_days, depends_on })),
    holidays: [],
  },
  schedule: {
    start_date: '2026-01-05',
    finish_date: '2026-02-09',
    duration_days: 26,
    tasks: scheduled,
    critical_path: ['A', 'B', 'D', 'F', 'G', 'H'],
    calendar: 'weekdays',
    holidays: [],
  },
  target_days: 30,
  assumptions: [
    'The team consists of three students working full time.',
    'The project duration is six weeks, equivalent to 30 working days.',
    'Tasks can be shortened moderately to fit the schedule.',
    'Some tasks can be done in parallel where dependencies allow.',
    'Testing includes functional testing and bug fixing only.',
  ],
  notice:
    'This is a draft the assistant wrote from your description and general practice, not from your course documents. Check every task, duration and dependency before you rely on it.',
};
