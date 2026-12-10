import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import type { MockClient } from '../api/mock/mockClient';
import { AssistantApiError, looksLikeEmail, type WorkspaceClient } from '../api/types';
import { Mark } from '../components/Mark';
import type { SignedOutReason } from '../hooks/useSession';
import { errorCopy, plural } from '../lib/format';

const REASONS: Record<SignedOutReason, string> = {
  expired: 'Your sign-in has ended. Ask for a new link to carry on.',
  signed_out: 'You are signed out.',
  invalid_link: 'That sign-in link can’t be used. A link works once and for a short time. Ask for a new one.',
  forbidden: 'This account is no longer allowed to use the assistant.',
};

type Sent =
  | { status: 'idle' }
  | { status: 'sending' }
  | { status: 'sent'; email: string }
  | { status: 'failed'; error: AssistantApiError };

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

/** A wait in words: seconds while short, minutes once it is long. */
function waitWords(seconds: number): string {
  if (seconds < 120) return plural(seconds, 'second', 'seconds');
  return `about ${plural(Math.ceil(seconds / 60), 'minute', 'minutes')}`;
}

/** A letter leaving its envelope: the link is on its way. Decorative. */
function Envelope() {
  return (
    <svg className="envelope" viewBox="0 0 96 72" aria-hidden="true" focusable="false">
      <rect className="envelope__letter" x="18" y="6" width="60" height="44" rx="3" />
      <path className="envelope__lines" d="M28 18h40M28 27h40M28 36h24" />
      <path className="envelope__body" d="M6 26l42 28 42-28v40H6z" />
      <path className="envelope__fold" d="M6 66l30-22M90 66L60 44" />
    </svg>
  );
}

interface SignInPageProps {
  client: WorkspaceClient;
  reason?: SignedOutReason;
}

/**
 * Sign-in is by a link sent to an email address. There is no password.
 *
 * Whether any address may sign in, or only invited ones, is the server's
 * setting, and the page cannot tell. So it says the same thing for every
 * address: whether a link was sent is for the address's owner to learn from
 * their inbox, not for anyone who types it here.
 */
export function SignInPage({ client, reason }: SignInPageProps) {
  const fieldId = useId();
  const helpId = useId();
  const [email, setEmail] = useState('');
  const [touched, setTouched] = useState(false);
  const [sent, setSent] = useState<Sent>({ status: 'idle' });
  const heading = useRef<HTMLHeadingElement>(null);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  // What changed is announced by moving to it.
  const outcome = sent.status === 'sent' || sent.status === 'failed' ? sent.status : null;
  useEffect(() => {
    if (outcome) heading.current?.focus();
  }, [outcome]);

  const valid = looksLikeEmail(email);
  const sending = sent.status === 'sending';

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid || sending) return;

    const address = email.trim();
    const controller = new AbortController();
    request.current = controller;
    setSent({ status: 'sending' });

    try {
      await client.requestSignInLink(address, controller.signal);
      if (!controller.signal.aborted) setSent({ status: 'sent', email: address });
    } catch (error) {
      if (!controller.signal.aborted) setSent({ status: 'failed', error: toApiError(error) });
    }
  }

  // There is no mailbox behind the mock, so the page hands the link over itself.
  const mockLink = client.kind === 'mock' && sent.status === 'sent' ? (client as MockClient).lastSignInLink() : null;

  return (
    <div className="gate">
      <aside className="gate__hero">
        <div className="gate__brand">
          <Mark />
          <h1 className="gate__name">PM Assistant</h1>
        </div>

        <p className="gate__headline">
          Answers you can <em>check</em>.
        </p>
        <p className="gate__lede">
          Ask a project-management question. The assistant answers from the approved course documents only, and shows
          the passages each answer rests on.
        </p>

        {/* An illustration of what an answer looks like, not a real one. */}
        <figure className="specimen" aria-hidden="true">
          <figcaption className="specimen__label">What an answer looks like</figcaption>
          <p className="specimen__question">What does a project charter contain?</p>
          <p className="specimen__answer">
            It names the sponsor, states the objectives, and gives the project manager the authority to begin.
            <sup>1</sup>
          </p>
          <p className="specimen__source">
            <span className="specimen__number">1</span>
            <span>
              <strong>Course handbook</strong>
              <br />
              Page 4 · School collection
            </span>
          </p>
        </figure>
      </aside>

      <main className="gate__main sign-in">
        {client.kind === 'mock' && (
          <div className="banner banner--mock" role="note">
            <div>
              <strong>Mock data.</strong> No backend is connected and no email is sent. Two addresses are invited:
              student@example.edu and admin@example.edu.
            </div>
          </div>
        )}

        {reason && sent.status === 'idle' && (
          <div className={reason === 'signed_out' ? 'note' : 'note note--partial'} role="status">
            <p>{REASONS[reason]}</p>
          </div>
        )}

        {sent.status === 'sent' ? (
          <section className="sign-in__panel" aria-labelledby="sent-heading">
            <Envelope />
            <h2 id="sent-heading" className="sign-in__title" tabIndex={-1} ref={heading}>
              Check your inbox
            </h2>
            <p>
              If <strong>{sent.email}</strong> can sign in, a link is on its way to it. Open the link on this device.
            </p>
            <p className="muted">
              The link works once and for a short time. If nothing arrives in a few minutes, check the address and your
              spam folder, or ask whoever runs the assistant.
            </p>

            {client.kind === 'mock' && (
              <p className="sign-in__mock">
                {mockLink ? (
                  <a href={mockLink}>Mock: open the link that would have been emailed</a>
                ) : (
                  'Mock: that address is not invited, so no link was made.'
                )}
              </p>
            )}

            <button
              type="button"
              className="button button--quiet"
              onClick={() => {
                setEmail('');
                setTouched(false);
                setSent({ status: 'idle' });
              }}
            >
              Use a different address
            </button>
          </section>
        ) : (
          <form className="sign-in__panel" onSubmit={(event) => void submit(event)} noValidate>
            <p className="eyebrow">No password needed</p>
            <h2 className="sign-in__title">Sign in</h2>
            <p>Enter your email address and a sign-in link will be sent to it. There is no password to remember.</p>

            <label className="composer__label" htmlFor={fieldId}>
              Email address
            </label>
            <input
              id={fieldId}
              className="sign-in__field"
              type="email"
              name="email"
              autoComplete="email"
              inputMode="email"
              value={email}
              aria-describedby={helpId}
              aria-invalid={(touched && !valid) || undefined}
              onChange={(event) => setEmail(event.target.value)}
              onBlur={() => setTouched(email !== '')}
            />
            <p id={helpId} className={touched && !valid ? 'composer__help composer__help--error' : 'composer__help'}>
              {touched && !valid
                ? 'Enter an email address, such as name@example.edu.'
                : 'The link is sent to this address.'}
            </p>

            {sent.status === 'failed' && (
              <div className="note note--error" role="alert">
                <h3 className="note__title" tabIndex={-1} ref={heading}>
                  {sent.error.code === 'rate_limited'
                    ? 'Too many links have been asked for'
                    : 'The link could not be sent'}
                </h3>
                <p>
                  {sent.error.code === 'rate_limited'
                    ? `Wait ${waitWords(sent.error.retryAfterS ?? 60)} and try again. A link already sent still works.`
                    : `${errorCopy(sent.error.code).title}. Nothing was sent. Try again in a moment.`}
                </p>
              </div>
            )}

            <button type="submit" className="button button--primary button--large" disabled={sending}>
              {sending ? 'Sending…' : 'Email me a sign-in link'}
            </button>
          </form>
        )}
        <p className="gate__foot">
          Answers are written by a language model from approved documents only. Read the sources before relying on an
          answer.
        </p>
      </main>
    </div>
  );
}
