import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import type { MockClient } from '../api/mock/mockClient';
import { AssistantApiError, looksLikeEmail, type WorkspaceClient } from '../api/types';
import { PageFrame } from '../components/PageFrame';
import type { SignedOutReason } from '../hooks/useSession';
import { errorCopy, plural } from '../lib/format';

const REASONS: Record<SignedOutReason, string> = {
  expired: 'Your sign-in has ended. Ask for a new link to carry on.',
  signed_out: 'You are signed out.',
  invalid_link: 'That sign-in link can’t be used. A link works once and for a short time. Ask for a new one.',
  forbidden: 'This account is no longer allowed to use the assistant.',
};

type Sent = { status: 'idle' } | { status: 'sending' } | { status: 'sent'; email: string } | { status: 'failed'; error: AssistantApiError };

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

/** A wait in words: seconds while short, minutes once it is long. */
function waitWords(seconds: number): string {
  if (seconds < 120) return plural(seconds, 'second', 'seconds');
  return `about ${plural(Math.ceil(seconds / 60), 'minute', 'minutes')}`;
}

interface SignInPageProps {
  client: WorkspaceClient;
  reason?: SignedOutReason;
}

/**
 * Sign-in is by invitation: an address that has been invited is emailed a
 * link, and the link signs it in. There is no password.
 *
 * The page says the same thing for every address. Whether one is invited is
 * for its owner to learn from their inbox, not for anyone who types it here.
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
    <PageFrame>
      <main className="main sign-in">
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
            <h2 id="sent-heading" className="sign-in__title" tabIndex={-1} ref={heading}>
              Check your inbox
            </h2>
            <p>
              If <strong>{sent.email}</strong> has been invited, a sign-in link is on its way to it. Open the link on
              this device to sign in.
            </p>
            <p className="muted">
              The link works once and for a short time. Nothing arrives for an address that has not been invited; ask
              whoever runs the assistant to invite you.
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
            <h2 className="sign-in__title">Sign in</h2>
            <p>
              The assistant is open to people who have been invited. Enter your email address and a sign-in link will
              be sent to it. There is no password.
            </p>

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
              {touched && !valid ? 'Enter an email address, such as name@example.edu.' : 'Use the address you were invited with.'}
            </p>

            {sent.status === 'failed' && (
              <div className="note note--error" role="alert">
                <h3 className="note__title" tabIndex={-1} ref={heading}>
                  {sent.error.code === 'rate_limited' ? 'Too many links have been asked for' : 'The link could not be sent'}
                </h3>
                <p>
                  {sent.error.code === 'rate_limited'
                    ? `Wait ${waitWords(sent.error.retryAfterS ?? 60)} and try again. A link already sent still works.`
                    : `${errorCopy(sent.error.code).title}. Nothing was sent. Try again in a moment.`}
                </p>
              </div>
            )}

            <button type="submit" className="button button--primary" disabled={sending}>
              {sending ? 'Sending…' : 'Email me a sign-in link'}
            </button>
          </form>
        )}
      </main>
    </PageFrame>
  );
}
