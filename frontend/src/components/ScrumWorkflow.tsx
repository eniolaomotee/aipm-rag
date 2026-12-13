
import { useState } from 'react';

interface ScrumWorkflowProps {
  onSend: (question: string) => void;
  disabled?: boolean;
}

const workflows = [
  {
    id: 'planning',
    title: 'Sprint Planning',
    description: 'Define the sprint goal, tasks and priorities.',
    prompt: 'Help me conduct sprint planning. Guide me through the sprint goal, capacity, backlog selection, task breakdown and sprint commitment.',
  },
  {
    id: 'standup',
    title: 'Daily Stand-up',
    description: 'Review progress, plans and blockers.',
    prompt: 'Help me prepare for a daily Scrum stand-up. Guide me through what I completed, what I will do next and any blockers.',
  },
  {
    id: 'review',
    title: 'Sprint Review',
    description: 'Review completed work and collect feedback.',
    prompt: 'Help me conduct a sprint review. Guide me through completed work, the sprint goal, stakeholder feedback and next steps.',
  },
  {
    id: 'retro',
    title: 'Sprint Retrospective',
    description: 'Identify improvements for the next sprint.',
    prompt: 'Help me conduct a sprint retrospective. Guide me through what went well, what did not go well and what we should improve.',
  },
  {
    id: 'user-story',
    title: 'User Stories',
    description: 'Create user stories with clear acceptance criteria.',
    prompt: 'Help me write a user story with acceptance criteria. Guide me through the user role, goal, benefit and testable acceptance criteria.',
  },
];

export function ScrumWorkflow({ onSend, disabled = false }: ScrumWorkflowProps) {
  const [selected, setSelected] = useState('');

  function startWorkflow() {
    const workflow = workflows.find((item) => item.id === selected);
    if (!workflow || disabled) return;
    onSend(workflow.prompt);
  }

  return (
    <section className="scrum-workflow" aria-labelledby="scrum-heading">
      <div>
        <h2 id="scrum-heading">Scrum workflows</h2>
        <p>Choose a guided Scrum activity to begin in chat.</p>
      </div>

      <div className="scrum-workflow__options">
        {workflows.map((workflow) => (
          <button
            key={workflow.id}
            type="button"
            className={`scrum-workflow__option ${
              selected === workflow.id ? 'is-selected' : ''
            }`}
            onClick={() => setSelected(workflow.id)}
            disabled={disabled}
            aria-pressed={selected === workflow.id}
          >
            <strong>{workflow.title}</strong>
            <span>{workflow.description}</span>
          </button>
        ))}
      </div>

      <button
        type="button"
        className="button button--primary"
        onClick={startWorkflow}
        disabled={!selected || disabled}
      >
        Start Scrum workflow
      </button>
    </section>
  );
}
