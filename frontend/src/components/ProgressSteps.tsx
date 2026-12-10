import type { Progress, Stage } from '../api/types';

/** The stages in the order the backend goes through them, and what each is called here. */
export const STAGE_LABELS: Array<[Stage, string]> = [
  ['searching', 'Searching the documents'],
  ['reading', 'Reading the passages found'],
  ['writing', 'Writing the answer'],
  ['checking_citations', 'Checking the sources'],
];

type StepState = 'done' | 'current' | 'waiting';

const STATE_WORDS: Record<StepState, string> = { done: 'done', current: 'in progress', waiting: 'not started' };

/**
 * What the backend is doing with the question: its place in the queue, then
 * the stage it has reached. Nothing of the answer is shown here; it arrives
 * whole once its sources have been checked.
 */
export function ProgressSteps({ progress }: { progress: Progress }) {
  const queued = progress.kind === 'queued';
  const reached = queued ? -1 : STAGE_LABELS.findIndex(([stage]) => stage === progress.stage);
  const attempt = queued ? 1 : progress.attempt;

  return (
    <div className="progress">
      {queued && (
        <p className="progress__queue">
          {progress.position === 1
            ? 'You are next in line.'
            : `Waiting for a free slot. ${progress.position - 1} ${progress.position === 2 ? 'question is' : 'questions are'} ahead of yours.`}
        </p>
      )}

      <ol className="progress__steps">
        {STAGE_LABELS.map(([stage, label], index) => {
          const state: StepState = index < reached ? 'done' : index === reached ? 'current' : 'waiting';

          return (
            <li key={stage} className={`progress__step progress__step--${state}`} aria-current={state === 'current' ? 'step' : undefined}>
              <span className="progress__mark" aria-hidden="true" />
              {label}
              <span className="visually-hidden"> ({STATE_WORDS[state]})</span>
            </li>
          );
        })}
      </ol>

      {attempt > 1 && (
        <p className="muted">
          The model’s {attempt === 2 ? 'first' : 'earlier'} attempt could not be used, so it is being asked again. This
          is attempt {attempt}.
        </p>
      )}
    </div>
  );
}
