import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import type { MockClient } from '../api/mock/mockClient';
import {
  AssistantApiError,
  looksLikeEmail,
  MAX_PASSWORD_CHARS,
  MIN_PASSWORD_CHARS,
  passwordLength,
  type WorkspaceClient,
} from '../api/types';
import { Icon } from '../components/Icon';
import { Mark } from '../components/Mark';
import { RotatingHeadline } from '../components/RotatingHeadline';
import { saysNoSuchRoute, type SignedOutReason } from '../hooks/useSession';
import { errorCopy, plural } from '../lib/format';

const REASONS: Record<SignedOutReason, string> = {
  expired: 'Your sign-in has ended. Sign in again to carry on.',
  signed_out: 'You are signed out.',
  invalid_link: 'That sign-in link can’t be used. A link works once and for a short time. Ask for a new one.',
  forbidden: 'This account is no longer allowed to use the assistant.',
};

/** The ways in. "forgot" asks for a link too, and leads to choosing a new password. */
type Mode = 'password' | 'link' | 'register' | 'forgot';

type Sent =
  | { status: 'idle' }
  | { status: 'sending' }
  | { status: 'sent'; email: string; mode: Exclude<Mode, 'password'> }
  | { status: 'failed'; error: AssistantApiError };

/** Set when a reset link is asked for, so that the link's arrival leads to choosing a password. */
export const RESET_FLAG = 'aipm.reset-password';

const TITLES: Record<Mode, string> = {
  password: 'Sign in',
  link: 'Sign in',
  register: 'Create an account',
  forgot: 'Reset your password',
};

const INTROS: Record<Mode, string> = {
  password: 'Enter your email address and password.',
  link: 'Enter your email address and a sign-in link will be sent to it. No password is needed.',
  register: 'Choose a password. A link is then sent to your address to confirm it is yours.',
  forgot: 'A link will be sent to your address. Open it to sign in, then choose a new password.',
};

const SUBMIT: Record<Mode, [string, string]> = {
  password: ['Sign in', 'Signing in…'],
  link: ['Email me a sign-in link', 'Sending…'],
  register: ['Create account', 'Creating…'],
  forgot: ['Email me a reset link', 'Sending…'],
};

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
  /** Sign in with a password; a refusal is thrown. Without it the page offers links only. */
  onSignIn?: (email: string, password: string, signal: AbortSignal) => Promise<void>;
}

/**
 * Two ways in: a password, or a link sent to the email address. The link
 * also serves a forgotten password, and confirms the address at sign-up.
 *
 * The page says the same thing for every address. Whether an address has an
 * account, or may sign in at all, is for its owner to learn from their inbox,
 * not for anyone who types it here.
 */
/** The panel's headlines, in turn. The second, third and fourth each go with one of the points below. */
export const HEADLINES = [
  'Project-management answers you can check.',
  'Grounded in your course material, nothing else.',
  'Every answer shows the pages it rests on.',
  'Not in the documents? It says so.',
] as const;

export function SignInPage({ client, reason, onSignIn }: SignInPageProps) {
  const fieldId = useId();
  const helpId = useId();
  const passwordId = useId();
  const passwordHelpId = useId();
  // A backend that signs in by link only answers "no such route" to the password ones.
  const [turn, setTurn] = useState(0);
  const [linkOnly, setLinkOnly] = useState(!onSignIn);
  const [mode, setMode] = useState<Mode>(onSignIn ? 'password' : 'link');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [shown, setShown] = useState(false);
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
  const withPassword = mode === 'password' || mode === 'register';
  // Signing in takes whatever was set; only a new password is held to the rule.
  const typed = passwordLength(password);
  const passwordProblem =
    mode === 'register' && passwordLength(password) < MIN_PASSWORD_CHARS
      ? `Use at least ${MIN_PASSWORD_CHARS} characters.`
      : mode === 'password' && password === ''
        ? 'Enter your password.'
        : null;

  function change(to: Mode) {
    request.current?.abort();
    setMode(to);
    setPassword('');
    setShown(false);
    setTouched(false);
    setSent({ status: 'idle' });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid || sending || (withPassword && passwordProblem)) return;

    const address = email.trim();
    const controller = new AbortController();
    request.current = controller;
    setSent({ status: 'sending' });

    try {
      if (mode === 'password') {
        // Signed in: this page is taken away by whoever holds the session.
        await onSignIn?.(address, password, controller.signal);
        return;
      }

      if (mode === 'register') await client.register(address, password, controller.signal);
      else await client.requestSignInLink(address, controller.signal);
      if (controller.signal.aborted) return;

      try {
        if (mode === 'forgot') window.localStorage.setItem(RESET_FLAG, '1');
      } catch {
        // Without storage the link still signs in; the password is then changed from the Account page.
      }
      setPassword('');
      setSent({ status: 'sent', email: address, mode });
    } catch (caught) {
      if (controller.signal.aborted) return;
      const error = toApiError(caught);

      if (withPassword && saysNoSuchRoute(error)) {
        setLinkOnly(true);
        setMode('link');
        setPassword('');
        setSent({ status: 'idle' });
        return;
      }
      setSent({ status: 'failed', error });
    }
  }

  // There is no mailbox behind the mock, so the page hands the link over itself.
  const mockLink = client.kind === 'mock' && sent.status === 'sent' ? (client as MockClient).lastSignInLink() : null;

  const failure =
    sent.status !== 'failed'
      ? null
      : sent.error.code === 'rate_limited'
        ? {
            title: mode === 'link' || mode === 'forgot' ? 'Too many links have been asked for' : 'Too many attempts',
            text: `Wait ${waitWords(sent.error.retryAfterS ?? 60)} and try again.${mode === 'link' || mode === 'forgot' ? ' A link already sent still works.' : ''}`,
          }
        : sent.error.code === 'invalid_credentials'
          ? {
              title: 'That address and password don’t match',
              text: 'Check both and try again. If you have not set a password, or have forgotten it, use an emailed link.',
            }
          : sent.error.code === 'weak_password'
            ? {
                title: 'That password can’t be used',
                text: `Use between ${MIN_PASSWORD_CHARS} and ${MAX_PASSWORD_CHARS} characters.`,
              }
            : {
                title:
                  mode === 'password'
                    ? 'You could not be signed in'
                    : mode === 'register'
                      ? 'The account could not be created'
                      : 'The link could not be sent',
                text: `${errorCopy(sent.error.code).title}. ${mode === 'password' ? 'Try again in a moment.' : 'Nothing was sent. Try again in a moment.'}`,
              };

  return (
    <div className="gate">
      <aside className="gate__hero">
        <div className="gate__brand">
          <Mark />
          <h1 className="gate__name">PM Assistant</h1>
        </div>

        <RotatingHeadline lines={HEADLINES} onTurn={setTurn} />
        <p className="gate__lede">
          Ask a project-management question. The assistant answers from the approved course documents only, and shows
          the passages each answer rests on.
        </p>

        <ul className="gate__points">
          <li className={turn === 1 ? 'is-on' : undefined}>
            <Icon name="check" />
            <span>
              <strong>Grounded in the course material.</strong> Answers come from the approved documents only.
            </span>
          </li>
          <li className={turn === 2 ? 'is-on' : undefined}>
            <Icon name="check" />
            <span>
              <strong>Every answer cites its sources.</strong> See the document and page each one rests on.
            </span>
          </li>
          <li className={turn === 3 ? 'is-on' : undefined}>
            <Icon name="check" />
            <span>
              <strong>Honest about gaps.</strong> When the documents don’t cover a question, it says so.
            </span>
          </li>
        </ul>
      </aside>

      <main className="gate__main sign-in">
        {client.kind === 'mock' && (
          <div className="banner banner--mock" role="note">
            <div>
              <strong>Mock data.</strong> No backend is connected and no email is sent. student@example.edu and
              admin@example.edu can sign in by link; any other address can create an account.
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
            {sent.mode === 'register' ? (
              <p>
                A link is on its way to <strong>{sent.email}</strong>, if it can have an account. Open it on this device
                to confirm the address and sign in. Your password works from then on. If the address already had an
                account, the link signs you in and its password stays as it was.
              </p>
            ) : sent.mode === 'forgot' ? (
              <p>
                If <strong>{sent.email}</strong> can sign in, a link is on its way to it. Open it on this device to sign
                in, and you will be asked for a new password.
              </p>
            ) : (
              <p>
                If <strong>{sent.email}</strong> can sign in, a link is on its way to it. Open the link on this device.
              </p>
            )}
            <p className="muted">
              The link works once and for a short time. If nothing arrives in a few minutes, check the address and your
              spam folder, or ask whoever runs the assistant.
            </p>
            {client.kind === 'mock' && (
              <p className="sign-in__mock">
                {mockLink ? (
                  <a href={mockLink}>Mock: open the link that would have been emailed</a>
                ) : (
                  'Mock: that address cannot sign in, so no link was made.'
                )}
              </p>
            )}
            <button
              type="button"
              className="button button--quiet"
              onClick={() => {
                setEmail('');
                change(linkOnly ? 'link' : 'password');
              }}
            >
              {sent.mode === 'link' ? 'Use a different address' : 'Back to sign in'}
            </button>
          </section>
        ) : (
          <form key={mode} className="sign-in__panel" onSubmit={(event) => void submit(event)} noValidate>
            <header className="sign-in__head">
              <h2 className="sign-in__title">{TITLES[mode]}</h2>
              <p>{INTROS[mode]}</p>
            </header>

            <label className="composer__label" htmlFor={fieldId}>
              Email address
            </label>
            <div className="field">
              <Icon name="mail" />
              <input
                id={fieldId}
                className="sign-in__field"
                type="email"
                name="email"
                autoComplete={mode === 'password' ? 'username' : 'email'}
                inputMode="email"
                value={email}
                aria-describedby={helpId}
                aria-invalid={(touched && !valid) || undefined}
                onChange={(event) => setEmail(event.target.value)}
                onBlur={() => setTouched((was) => was || email !== '')}
              />
            </div>
            <p id={helpId} className={touched && !valid ? 'composer__help composer__help--error' : 'composer__help'}>
              {touched && !valid
                ? 'Enter an email address, such as name@example.edu.'
                : mode === 'password'
                  ? 'The address you signed up with.'
                  : 'The link is sent to this address.'}
            </p>

            {withPassword && (
              <>
                <div className="sign-in__row">
                  <label className="composer__label" htmlFor={passwordId}>
                    Password
                  </label>
                  {mode === 'password' && !linkOnly && (
                    <button type="button" className="sign-in__switch" onClick={() => change('forgot')}>
                      Forgot password?
                    </button>
                  )}
                </div>
                <div className="field">
                  <Icon name="lock" />
                  <input
                    id={passwordId}
                    className="sign-in__field"
                    type={shown ? 'text' : 'password'}
                    name="password"
                    autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                    maxLength={MAX_PASSWORD_CHARS}
                    value={password}
                    aria-describedby={passwordHelpId}
                    aria-invalid={(touched && passwordProblem !== null) || undefined}
                    onChange={(event) => setPassword(event.target.value)}
                  />
                  <button
                    type="button"
                    className="field__toggle"
                    aria-pressed={shown}
                    onClick={() => setShown((was) => !was)}
                  >
                    <Icon name={shown ? 'eyeOff' : 'eye'} />
                    <span className="visually-hidden">{shown ? 'Hide' : 'Show'} password</span>
                  </button>
                </div>
                {mode === 'register' && (
                  <div className="meter" aria-hidden="true">
                    <span
                      className={typed >= MIN_PASSWORD_CHARS ? 'meter__fill is-full' : 'meter__fill'}
                      style={{
                        transform: `scaleX(${Math.min(typed / MIN_PASSWORD_CHARS, 1)})`,
                      }}
                    />
                  </div>
                )}
                <p
                  id={passwordHelpId}
                  className={touched && passwordProblem ? 'composer__help composer__help--error' : 'composer__help'}
                >
                  {touched && passwordProblem
                    ? passwordProblem
                    : mode === 'register'
                      ? typed === 0
                        ? `At least ${MIN_PASSWORD_CHARS} characters. A few unrelated words work well.`
                        : typed < MIN_PASSWORD_CHARS
                          ? `${typed} of ${MIN_PASSWORD_CHARS} characters so far.`
                          : 'Long enough.'
                      : ' '}
                </p>
              </>
            )}

            {failure && (
              <div className="note note--error" role="alert">
                <h3 className="note__title" tabIndex={-1} ref={heading}>
                  {failure.title}
                </h3>
                <p>{failure.text}</p>
              </div>
            )}

            <button type="submit" className="button button--primary button--large sign-in__submit" disabled={sending}>
              <span>{SUBMIT[mode][sending ? 1 : 0]}</span>
              {sending ? <span className="spinner" aria-hidden="true" /> : <Icon name="arrow" />}
            </button>

            {linkOnly ? (
              onSignIn && (
                <p className="composer__help" role="status">
                  This server signs in by emailed link only.
                </p>
              )
            ) : (
              <div className="sign-in__ways" role="group" aria-label="Other ways in">
                {mode !== 'link' && mode !== 'register' && (
                  <>
                    <p className="sign-in__or" aria-hidden="true">
                      <span>or</span>
                    </p>
                    <button type="button" className="button button--quiet sign-in__alt" onClick={() => change('link')}>
                      <Icon name="mail" />
                      Email me a link instead
                    </button>
                  </>
                )}
                <p className="sign-in__turn">
                  {mode === 'register' ? (
                    <button type="button" className="sign-in__switch" onClick={() => change('password')}>
                      I already have an account
                    </button>
                  ) : (
                    <>
                      {mode !== 'password' && (
                        <button type="button" className="sign-in__switch" onClick={() => change('password')}>
                          Sign in with a password
                        </button>
                      )}
                      <span>
                        New here?{' '}
                        <button type="button" className="sign-in__switch" onClick={() => change('register')}>
                          Create an account
                        </button>
                      </span>
                    </>
                  )}
                </p>
              </div>
            )}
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
