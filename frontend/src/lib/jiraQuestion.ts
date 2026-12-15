import { MAX_QUESTION_CHARS, type Schedule } from '../api/types';

/** A Jira project key as Jira writes them: a letter, then letters, digits or underscores. */
export const PROJECT_KEY = /^[A-Z][A-Z0-9_]{1,9}$/;

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const day = (date: string) => {
  const at = new Date(`${date}T00:00:00Z`);
  return `${at.getUTCDate()} ${MONTHS[at.getUTCMonth()]} ${at.getUTCFullYear()}`;
};

/**
 * The question that asks the assistant to put a schedule's tasks into Jira.
 *
 * It is an ordinary question: the backend answers it by proposing an action,
 * which the user confirms on the Ask page before anything is created. Null
 * when the list is too long for one question.
 */
export function jiraQuestion(schedule: Schedule, project: string): string | null {
  const names = new Map(schedule.tasks.map((task) => [task.id, task.name]));
  const lines = schedule.tasks.map((task, at) => {
    const facts = [
      `${task.duration_days} working ${task.duration_days === 1 ? 'day' : 'days'}`,
      task.start_date === task.finish_date ? day(task.start_date) : `${day(task.start_date)} to ${day(task.finish_date)}`,
    ];
    if (task.depends_on.length > 0) facts.push(`after ${task.depends_on.map((id) => names.get(id) ?? id).join(', ')}`);
    if (task.critical) facts.push('on the critical path');
    return `${at + 1}. ${task.name} (${facts.join('; ')})`;
  });
  const question = [
    `Create these ${schedule.tasks.length === 1 ? 'task' : `${schedule.tasks.length} tasks`} as issues in Jira project ${project}, one issue each, with the title as written and the details in brackets as the description:`,
    ...lines,
  ].join('\n');
  return question.length <= MAX_QUESTION_CHARS ? question : null;
}
