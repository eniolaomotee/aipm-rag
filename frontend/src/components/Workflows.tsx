import { useId } from 'react';
import type { AssistantApiError, Workflow, WorkflowState } from '../api/types';
import { errorCopy, plural } from '../lib/format';
import { Icon } from './Icon';

interface PickerProps {
  workflows: Workflow[];
  onStart: (workflow: Workflow) => void;
  disabled?: boolean;
  /** In a conversation already under way: a quieter row, not the opening cards. */
  compact?: boolean;
}

/** The guided activities on offer. One press starts one. */
export function WorkflowPicker({ workflows, onStart, disabled = false, compact = false }: PickerProps) {
  const headingId = useId();
  if (workflows.length === 0) return null;

  return (
    <section className={compact ? 'guides guides--compact' : 'guides'} aria-labelledby={headingId}>
      <p id={headingId} className="eyebrow">
        {compact ? 'Start a guided activity' : 'Guided activities'}
      </p>
      <ul className="guides__list">
        {workflows.map((workflow) => (
          <li key={workflow.name}>
            <button type="button" className="guide" disabled={disabled} onClick={() => onStart(workflow)}>
              <span className="guide__title">{workflow.title}</span>
              {!compact && <span className="guide__text">{workflow.description}</span>}
              {!compact && (
                <span className="guide__foot">
                  {plural(workflow.steps, 'question', 'questions')}
                  <Icon name="arrow" />
                </span>
              )}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

interface StripProps {
  workflow: WorkflowState;
  onLeave: () => void;
  /** While a reply is being answered, leaving waits. */
  busy?: boolean;
  /** Set when leaving could not be done. */
  error?: AssistantApiError | null;
}

/** Where a guided activity stands: which step, the question waiting, and the way out. */
export function WorkflowStrip({ workflow, onLeave, busy = false, error = null }: StripProps) {
  const headingId = useId();
  const { title, step, steps, question } = workflow;

  return (
    <section className="guiding" aria-labelledby={headingId}>
      <div className="guiding__head">
        <p id={headingId} className="guiding__title">
          <strong>{title}</strong>
          <span>
            Step {step} of {steps}
          </span>
        </p>
        <button type="button" className="button button--quiet button--small" disabled={busy} onClick={onLeave}>
          Leave
        </button>
      </div>

      <ol className="guiding__steps" aria-hidden="true">
        {Array.from({ length: steps }, (_, index) => (
          <li
            key={index}
            className={index + 1 < step ? 'is-done' : index + 1 === step ? 'is-now' : undefined}
          />
        ))}
      </ol>

      {question && <p className="guiding__question">{question}</p>}
      <p className="guiding__help">
        Your next message is taken as your reply. You can also ask a question of your own; the activity waits.
      </p>

      {error && (
        <p className="guiding__error" role="alert">
          The activity could not be left. {errorCopy(error.code).title}.
        </p>
      )}
    </section>
  );
}
