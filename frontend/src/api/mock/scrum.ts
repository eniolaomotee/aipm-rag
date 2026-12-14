/**
 * The mock's guided Scrum workflows.
 *
 * A workflow starts only from its own starter prompt, the one its card on the
 * Ask page sends. It then asks its questions in order and ends after the last
 * one. A reply that is itself a question ("What does a charter contain?")
 * leaves the workflow, so the conversation is never trapped in it.
 *
 * This is example behaviour for building the page. The backend does not lead
 * a workflow step by step yet.
 */
import type { AssistantAnswer, Message } from '../types';

/** Shown with every workflow answer, and how a workflow answer is recognised. */
export const SCRUM_NOTICE =
  'This is a guided mock Scrum workflow, not an answer retrieved from course documents.';

interface Workflow {
  /** How the card's prompt begins, in lower case. */
  starter: string;
  /** The answer to the starter, then to each reply in turn. Null ends the workflow. */
  step: (replies: string[]) => string | null;
}

/** A workflow that asks fixed questions in order and then says it is finished. */
function inOrder(name: string, questions: string[]): Workflow['step'] {
  return (replies) => {
    if (replies.length < questions.length) return questions[replies.length];
    if (replies.length === questions.length) {
      return `That completes the ${name} walkthrough. Ask anything else, or start another workflow.`;
    }
    return null;
  };
}

const WORKFLOWS: Workflow[] = [
  {
    starter: 'help me conduct sprint planning',
    step: inOrder('Sprint Planning', [
      'Welcome to Sprint Planning! Let’s build your sprint step by step.\n\nFirst, what is your sprint goal? Describe what your team wants to achieve by the end of this sprint.',
      'Next, identify the team capacity and review the product backlog. Which tasks can your team realistically complete during this sprint?',
    ]),
  },
  {
    starter: 'help me prepare for a daily scrum stand-up',
    step: inOrder('Daily Stand-up', [
      'Welcome to your Daily Stand-up!\n\nFirst: What did you complete since your last stand-up?',
      'What will you work on next, and is anything blocking your progress?',
    ]),
  },
  {
    starter: 'help me conduct a sprint review',
    step: inOrder('Sprint Review', [
      'Welcome to your Sprint Review!\n\nFirst, what work did your team complete during this sprint? Tell me about the completed features or deliverables.',
      'What feedback did stakeholders provide, and what changes should be considered for the product backlog?',
    ]),
  },
  {
    starter: 'help me conduct a sprint retrospective',
    step: inOrder('Sprint Retrospective', [
      'Welcome to your Sprint Retrospective!\n\nFirst, what went well during this sprint? Share the practices or teamwork that helped you succeed.',
      'What is one concrete action the team can take to improve the next sprint?',
    ]),
  },
  { starter: 'help me write a user story', step: userStory },
];

function userStory(replies: string[]): string | null {
  if (replies.length === 0) {
    return (
      'Let’s create your user story!\n\n' +
      'First, who is the user or person who needs this feature? ' +
      'For example, a student, project manager or team member.'
    );
  }
  if (replies.length === 1) {
    return 'What does this user want to achieve? Describe the feature or goal they need.';
  }
  if (replies.length === 2) {
    return 'Why is this feature valuable to the user? What benefit will they get from it?';
  }
  if (replies.length > 3) return null;

  const role = replies[0].trim().replace(/^(a|an|the)\s+/i, '').toLowerCase();
  const article = /^[aeiou]/.test(role) ? 'an' : 'a';
  // What the user does, without a leading "to" or "be able to".
  const action = lowerFirst(
    replies[1].trim().replace(/[.!?]+$/, '').replace(/^(i want )?(to )?(be able to )?/i, ''),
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
    'Here is your completed user story:\n\n' +
    `As ${article} ${role}, I want to ${action}, so that I can ${benefit}.\n\n` +
    'Example acceptance criteria to adapt:\n\n' +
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

function startedBy(question: string): Workflow | undefined {
  const text = question.trim().toLowerCase();
  return WORKFLOWS.find((workflow) => text.startsWith(workflow.starter));
}

/**
 * The workflow's answer to this question, or null when the question is not
 * part of a workflow and the mock should answer as usual.
 *
 * `earlier` is the conversation so far, oldest first, without this question.
 */
export function scrumAnswer(question: string, earlier: Message[]): AssistantAnswer | null {
  let workflow = startedBy(question);
  let replies: string[] = [];

  if (!workflow) {
    // Only a conversation whose last answer was a workflow's is in one, and
    // a question leaves it.
    if (earlier[earlier.length - 1]?.answer?.limitation !== SCRUM_NOTICE) return null;
    if (question.trim().endsWith('?')) return null;

    replies = [question];
    for (let index = earlier.length - 1; index >= 0 && !workflow; index -= 1) {
      const message = earlier[index];
      if (message.role !== 'user') continue;
      workflow = startedBy(message.content);
      if (!workflow) replies.unshift(message.content);
    }
    if (!workflow) return null;
  }

  const answer = workflow.step(replies);
  if (answer === null) return null;
  return {
    basis: 'general_knowledge',
    answer,
    sources: [],
    insufficient_context: true,
    evidence_level: 'none',
    limitation: SCRUM_NOTICE,
    retrieved_chunk_ids: [],
    rejected_citations: [],
  };
}
