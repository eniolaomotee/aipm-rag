import { type FormEvent, type KeyboardEvent, type ReactNode, useEffect, useId, useRef } from 'react';
import { MAX_QUESTION_CHARS } from '../api/types';
import { useDictation } from '../hooks/useDictation';
import { MicButton } from './MicButton';

interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onAsk: (question: string) => void;
  busy: boolean;
  /** The next question continues a conversation: it is read with the earlier ones. */
  followUp?: boolean;
  /** Whether questions asked after the first will be read that way at all. */
  followUps?: boolean;
  /** A guided activity is waiting for an answer: the next message is the reply to its question. */
  reply?: boolean;
  /** Shown at the head of the box, above the field. */
  lead?: ReactNode;
}

// The count appears only when it starts to matter.
const SHOW_COUNT_FROM = MAX_QUESTION_CHARS - 500;

export function Composer({
  value,
  onChange,
  onAsk,
  busy,
  followUp = false,
  followUps = false,
  reply = false,
  lead,
}: ComposerProps) {
  const fieldId = useId();
  const helpId = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  // Speaking fills the field; it never sends. The person reads it, then asks.
  const dictation = useDictation(onChange);

  const tooLong = value.length > MAX_QUESTION_CHARS;
  const canAsk = !busy && !tooLong && value.trim().length > 0;

  function submit(event?: FormEvent) {
    event?.preventDefault();
    if (!canAsk) return;
    dictation.stop();
    onAsk(value);
  }

  // Nothing is heard while an answer is being written.
  const stopListening = dictation.stop;
  useEffect(() => {
    if (busy) stopListening();
  }, [busy, stopListening]);

  // "/" from anywhere on the page goes to the question field, as it does in
  // a search box. Not while something is being typed elsewhere.
  useEffect(() => {
    function onSlash(event: globalThis.KeyboardEvent) {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest('input, textarea, select, [contenteditable="true"]')) return;
      // A hidden page keeps its field; only the one on screen answers.
      if (!field.current || field.current.closest('[hidden]')) return;

      event.preventDefault();
      field.current.focus();
    }

    window.addEventListener('keydown', onSlash);
    return () => window.removeEventListener('keydown', onSlash);
  }, []);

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
      {lead}
      <label className="composer__label" htmlFor={fieldId}>
        {reply ? 'Your reply' : followUp ? 'Your follow-up question' : 'Your question'}
      </label>

      <div className="composer__desk">
        <textarea
          id={fieldId}
          ref={field}
          aria-keyshortcuts="/"
          className="composer__field"
          value={value}
          rows={3}
          placeholder={
            reply
              ? 'Type your reply'
              : followUp
                ? 'For example: Explain that more simply'
                : 'For example: What does a project charter contain?'
          }
          aria-describedby={helpId}
          aria-invalid={tooLong || undefined}
          onChange={(event) => {
            // Typing takes over from speaking, so the two never overwrite each other.
            dictation.stop();
            onChange(event.target.value);
          }}
          onKeyDown={onKeyDown}
        />
        {value === '' && (
          <kbd className="composer__key" aria-hidden="true" title="Press / to write a question">
            /
          </kbd>
        )}
      </div>

      {dictation.listening && (
        <p className="composer__heard" role="status">
          Listening. Your browser’s speech service turns what you say into text; nothing is sent until you
          press {reply ? 'Reply' : 'Ask'}.
        </p>
      )}
      {dictation.problem && !dictation.listening && (
        <p className="composer__heard composer__heard--problem" role="alert">
          {dictation.problem}
        </p>
      )}

      <div className="composer__foot">
        <p id={helpId} className={tooLong ? 'composer__help composer__help--error' : 'composer__help'}>
          {tooLong
            ? `Questions can be at most ${MAX_QUESTION_CHARS.toLocaleString('en')} characters. This one has ${value.length.toLocaleString('en')}.`
            : value.length >= SHOW_COUNT_FROM
              ? `${value.length.toLocaleString('en')} of ${MAX_QUESTION_CHARS.toLocaleString('en')} characters`
              : reply
                ? 'Enter to send, Shift+Enter for a new line.'
                : followUp
                ? 'Enter to ask, Shift+Enter for a new line. Read together with your earlier questions; answered from the documents only.'
                : followUps
                  ? 'Enter to ask, Shift+Enter for a new line. You can ask follow-up questions afterwards.'
                  : 'Enter to ask, Shift+Enter for a new line. Each question is answered on its own.'}
        </p>

        {dictation.supported && (
          <MicButton
            listening={dictation.listening}
            onStart={() => dictation.start(value)}
            onStop={dictation.stop}
            disabled={busy}
            what={reply ? 'reply' : 'question'}
          />
        )}
        <button type="submit" className="button button--primary" disabled={!canAsk}>
          {busy ? 'Answering…' : reply ? 'Reply' : 'Ask'}
        </button>
      </div>
    </form>
  );
}
