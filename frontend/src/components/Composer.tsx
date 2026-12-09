import { type FormEvent, type KeyboardEvent, useId } from 'react';
import { MAX_QUESTION_CHARS } from '../api/types';

interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onAsk: (question: string) => void;
  busy: boolean;
  /** The next question continues a conversation: it is read with the earlier ones. */
  followUp?: boolean;
  /** Whether questions asked after the first will be read that way at all. */
  followUps?: boolean;
}

// The count appears only when it starts to matter.
const SHOW_COUNT_FROM = MAX_QUESTION_CHARS - 500;

export function Composer({ value, onChange, onAsk, busy, followUp = false, followUps = false }: ComposerProps) {
  const fieldId = useId();
  const helpId = useId();

  const tooLong = value.length > MAX_QUESTION_CHARS;
  const canAsk = !busy && !tooLong && value.trim().length > 0;

  function submit(event?: FormEvent) {
    event?.preventDefault();
    if (canAsk) onAsk(value);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter asks; Shift+Enter starts a new line. Leave Enter alone while an
    // input method is still composing a character.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  }

  return (
    <form className="composer" onSubmit={submit}>
      <label className="composer__label" htmlFor={fieldId}>
        {followUp ? 'Your follow-up question' : 'Your question'}
      </label>

      <textarea
        id={fieldId}
        className="composer__field"
        value={value}
        rows={3}
        placeholder={
          followUp ? 'For example: Explain that more simply' : 'For example: What does a project charter contain?'
        }
        aria-describedby={helpId}
        aria-invalid={tooLong || undefined}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={onKeyDown}
      />

      <div className="composer__foot">
        <p id={helpId} className={tooLong ? 'composer__help composer__help--error' : 'composer__help'}>
          {tooLong
            ? `Questions can be at most ${MAX_QUESTION_CHARS.toLocaleString('en')} characters. This one has ${value.length.toLocaleString('en')}.`
            : value.length >= SHOW_COUNT_FROM
              ? `${value.length.toLocaleString('en')} of ${MAX_QUESTION_CHARS.toLocaleString('en')} characters`
              : followUp
                ? 'Enter to ask, Shift+Enter for a new line. Read together with your earlier questions; answered from the documents only.'
                : followUps
                  ? 'Enter to ask, Shift+Enter for a new line. You can ask follow-up questions afterwards.'
                  : 'Enter to ask, Shift+Enter for a new line. Each question is answered on its own.'}
        </p>

        <button type="submit" className="button button--primary" disabled={!canAsk}>
          {busy ? 'Answering…' : 'Ask'}
        </button>
      </div>
    </form>
  );
}
