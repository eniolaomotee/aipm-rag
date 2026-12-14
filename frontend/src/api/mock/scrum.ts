/**
 * The mock's guided workflows, in the shapes of docs/api.md, "Guided workflows".
 *
 * A workflow is started by name in a conversation. It asks its fixed
 * questions in order; each reply moves it on, and the last reply is answered
 * with the result. A message that is itself a question ("what is a sprint
 * goal?") is answered the ordinary way and the workflow stays where it was.
 *
 * The real backend has a model write the notes and the result. The mock
 * writes them from the replies with fixed wording, enough to build the page.
 */
import type { AssistantAnswer, Schedule, Workflow, WorkflowState } from '../types';
import { computeSchedule, describeSchedule, SAMPLE_TASKS, tasksFromReplies } from './schedule';

/** Carried by every workflow answer the model would have written part of. */
export const WORKFLOW_NOTICE =
  'This is built from your own answers and general practice. It does not come from your course documents.';

interface Script extends Workflow {
  questions: string[];
  /** The result, written from the replies in the order the questions were asked. */
  result: (replies: string[]) => string;
  /** For a workflow that ends with a schedule: computed from the replies, and described by `result`. */
  schedule?: (replies: string[]) => Schedule;
}

const listed = (label: string, value: string) => `${label}: ${value.trim()}`;

const SCRIPTS: Script[] = [
  {
    name: 'sprint_planning',
    title: 'Sprint planning',
    description: 'Ends with a sprint plan: the goal, the capacity and the work taken on.',
    starter: 'Help me plan a sprint.',
    steps: 4,
    questions: [
      'What is the sprint goal? Say in a sentence what the team wants to have achieved by the end of the sprint.',
      'How many people are on the team, how long is the sprint, and roughly how much time can each person give?',
      'Which backlog items do you want to bring into this sprint? List them, one per line.',
      'Is anything likely to get in the way: dependencies, absences, unknowns?',
    ],
    result: ([goal, capacity, items, risks]) =>
      [
        'Here is your sprint plan.',
        listed('Sprint goal', goal),
        listed('Capacity', capacity),
        `Work taken on:\n${items.trim()}`,
        listed('Risks to watch', risks),
        'To put these into Jira, ask "create these in Jira".',
      ].join('\n\n'),
  },
  {
    name: 'daily_standup',
    title: 'Daily stand-up',
    description: 'Ends with a stand-up update you can read out or post.',
    starter: 'Help me prepare my stand-up update.',
    steps: 3,
    questions: [
      'What did you finish since the last stand-up?',
      'What will you work on next?',
      'Is anything blocking you, or likely to?',
    ],
    result: ([done, next, blockers]) =>
      ['Here is your stand-up update.', listed('Done', done), listed('Next', next), listed('Blockers', blockers)].join(
        '\n\n',
      ),
  },
  {
    name: 'sprint_review',
    title: 'Sprint review',
    description: 'Ends with a summary of the sprint for stakeholders.',
    starter: 'Help me run a sprint review.',
    steps: 3,
    questions: [
      'What did the team complete this sprint? List the finished work.',
      'Was the sprint goal met? Say what was left out, if anything.',
      'What feedback did stakeholders give, and what should change in the backlog because of it?',
    ],
    result: ([completed, goal, feedback]) =>
      [
        'Here is your sprint review summary.',
        `Completed:\n${completed.trim()}`,
        listed('Sprint goal', goal),
        listed('Feedback and backlog changes', feedback),
      ].join('\n\n'),
  },
  {
    name: 'sprint_retrospective',
    title: 'Sprint retrospective',
    description: 'Ends with what to keep, what to change and one action to take.',
    starter: 'Help me run a sprint retrospective.',
    steps: 3,
    questions: [
      'What went well this sprint?',
      'What did not go well?',
      'What is one concrete thing the team will do differently next sprint, and who will see to it?',
    ],
    result: ([well, badly, action]) =>
      [
        'Here is your retrospective summary.',
        listed('Keep doing', well),
        listed('Change', badly),
        listed('Action for next sprint', action),
      ].join('\n\n'),
  },
  {
    name: 'user_story',
    title: 'User story',
    description: 'Ends with a user story and acceptance criteria to adapt.',
    starter: 'Help me write a user story.',
    steps: 3,
    questions: [
      'Who is the user that needs this? For example, a student, a project manager or a team member.',
      'What does this user want to do? Describe the feature or goal.',
      'Why does it matter to them? What do they gain from it?',
    ],
    result: userStory,
  },
  {
    name: 'project_schedule',
    title: 'Schedule and critical path',
    description: 'Ends with a Gantt chart, the finish date and the critical path.',
    starter: 'Help me schedule my project.',
    steps: 3,
    questions: [
      'When does the project start? Give a date, for example 2026-01-05.',
      'List the tasks, one per line, each with how many working days it takes. For example: Design, 4 days.',
      'Which tasks must wait for others? For example: Build after Design. Write "none" if they can all start at once.',
    ],
    result: (replies) => describeSchedule(scheduleFrom(replies)),
    schedule: scheduleFrom,
  },
];

function scheduleFrom([start, listed, dependencies]: string[]): Schedule {
  const date = /\d{4}-\d{2}-\d{2}/.exec(start)?.[0] ?? '2026-01-05';
  try {
    return computeSchedule(date, tasksFromReplies(listed, dependencies));
  } catch {
    // The real backend asks again; the mock falls back to its sample.
    return computeSchedule(date, structuredClone(SAMPLE_TASKS));
  }
}

function userStory(replies: string[]): string {
  const role = replies[0]
    .trim()
    .replace(/^(a|an|the)\s+/i, '')
    .toLowerCase();
  const article = /^[aeiou]/.test(role) ? 'an' : 'a';
  // What the user does, without a leading "to" or "be able to".
  const action = lowerFirst(
    replies[1]
      .trim()
      .replace(/[.!?]+$/, '')
      .replace(/^(i want )?(to )?(be able to )?/i, ''),
  );
  const benefit = lowerFirst(
    replies[2]
      .trim()
      .replace(/[.!?]+$/, '')
      .replace(/^(it|this feature|this)\s+helps?\s+(me|the user)\s+/i, '')
      .replace(/^(so that )?i can\s+/i, '')
      .replace(/^to\s+/i, ''),
  );

  return (
    'Here is your user story.\n\n' +
    `As ${article} ${role}, I want to ${action}, so that I can ${benefit}.\n\n` +
    'Acceptance criteria to adapt:\n\n' +
    `1. Given ${article} ${role} is signed in, when they choose to ${theirs(action)}, then it completes and they see a confirmation.\n\n` +
    `2. Given it has completed, then the ${role} can ${theirs(benefit)}.\n\n` +
    `3. Given it cannot be completed, when the ${role} tries, then they see what went wrong and what to do next.`
  );
}

function lowerFirst(text: string): string {
  // "I" stays a capital.
  return /^I\b/.test(text) ? text : text.charAt(0).toLowerCase() + text.slice(1);
}

/** "my answers" as said about the user: "their answers". */
function theirs(text: string): string {
  return text
    .replace(/\bmy\b/gi, 'their')
    .replace(/\bme\b/gi, 'them')
    .replace(/\bI\b/g, 'they');
}

/** What `GET /workflows` returns. */
export const MOCK_WORKFLOWS: Workflow[] = SCRIPTS.map(({ name, title, description, starter, steps }) => ({
  name,
  title,
  description,
  starter,
  steps,
}));

/** A workflow in progress in one conversation: which one, and the replies so far. */
export interface WorkflowRun {
  name: string;
  replies: string[];
}

const scriptOf = (name: string) => SCRIPTS.find((script) => script.name === name);

/** Whether the mock offers a workflow of this name. */
export function hasWorkflow(name: string): boolean {
  return scriptOf(name) !== undefined;
}

/** Where a run stands, as every answer given during it says. Null for a run of an unknown workflow. */
export function stateOf(run: WorkflowRun): WorkflowState | null {
  const script = scriptOf(run.name);
  if (!script) return null;
  const done = run.replies.length >= script.steps;
  return {
    name: script.name,
    title: script.title,
    step: Math.min(run.replies.length + 1, script.steps),
    steps: script.steps,
    question: done ? null : script.questions[run.replies.length],
    done,
  };
}

function workflowAnswer(answer: string, run: WorkflowRun, written: boolean): AssistantAnswer {
  return {
    basis: 'workflow',
    answer,
    sources: [],
    insufficient_context: false,
    evidence_level: 'none',
    // The first question is fixed text; everything after it the model had a hand in.
    limitation: written ? WORKFLOW_NOTICE : null,
    retrieved_chunk_ids: [],
    rejected_citations: [],
    workflow: stateOf(run)!,
  };
}

/** Start a workflow: the run, and the answer that asks its first question. */
export function startWorkflow(name: string): { run: WorkflowRun; answer: AssistantAnswer } {
  const run: WorkflowRun = { name, replies: [] };
  return { run, answer: workflowAnswer(scriptOf(name)!.questions[0], run, false) };
}

/**
 * A message that is the user's own question and not a reply. The backend has
 * a model judge this; the mock goes by the question mark.
 */
export function isOwnQuestion(message: string): boolean {
  return message.trim().endsWith('?');
}

/** Take a reply: the run moved on, and the note with the next question, or the result. */
export function replyToWorkflow(run: WorkflowRun, reply: string): { run: WorkflowRun; answer: AssistantAnswer } {
  const script = scriptOf(run.name)!;
  const next: WorkflowRun = { name: run.name, replies: [...run.replies, reply] };
  const answer =
    next.replies.length >= script.steps
      ? script.result(next.replies)
      : `Noted.\n\n${script.questions[next.replies.length]}`;
  const built = workflowAnswer(answer, next, true);
  if (next.replies.length >= script.steps && script.schedule) built.schedule = script.schedule(next.replies);
  return { run: next, answer: built };
}
