import { Mark } from './Mark';

/**
 * The assistant's side of the conversation, named: the counterpart of "You asked".
 * While an answer is on its way it says so, and its mark turns.
 */
export function AssistantLabel({ working = false }: { working?: boolean }) {
  return (
    <p className={working ? 'speaker speaker--working' : 'speaker'}>
      <Mark />
      <span>
        <strong className="speaker__name">PM Assistant</strong> {working ? 'is answering' : 'replied'}
      </span>
    </p>
  );
}
