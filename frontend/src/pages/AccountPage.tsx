import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { AssistantApiError, MAX_PASSWORD_CHARS, MIN_PASSWORD_CHARS, passwordLength, type User, type WorkspaceClient } from '../api/types';
import { Connections } from '../components/Connections';
import { saysNoSuchRoute } from '../hooks/useSession';
import { errorCopy, plural } from '../lib/format';

type Saved =
  | { status: 'idle' }
  | { status: 'saving' }
  | { status: 'saved' }
  | { status: 'failed'; error: AssistantApiError };

interface AccountPageProps {
  client: WorkspaceClient;
  user: User;
  /** This visit began from an emailed link, which stands in for the current password. */
  viaLink: boolean;
  /** Told once a password is set, so the rest of the page knows the account has one. */
  onSet: () => void;
}

/** Set a first password, or change the one there is. */
export function AccountPage({ client, user, viaLink, onSet }: AccountPageProps) {
  const currentId = useId();
  const nextId = useId();
  const helpId = useId();
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [shown, setShown] = useState(false);
  const [touched, setTouched] = useState(false);
  const [saved, setSaved] = useState<Saved>({ status: 'idle' });
  // The server has the last word on whether the current password is needed.
  const [askedForCurrent, setAskedForCurrent] = useState(false);
  const outcome = useRef<HTMLHeadingElement>(null);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  const done = saved.status === 'saved' || saved.status === 'failed' ? saved.status : null;
  useEffect(() => {
    if (done) outcome.current?.focus();
  }, [done]);

  const has = user.has_password === true;
  const needsCurrent = (has && !viaLink) || askedForCurrent;
  const tooShort = passwordLength(next) < MIN_PASSWORD_CHARS;
  const saving = saved.status === 'saving';

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (tooShort || saving || (needsCurrent && current === '')) return;

    const controller = new AbortController();
    request.current = controller;
    setSaved({ status: 'saving' });

    try {
      await client.setPassword(next, needsCurrent ? current : undefined, controller.signal);
      if (controller.signal.aborted) return;
      setCurrent('');
      setNext('');
      setShown(false);
      setTouched(false);
      setSaved({ status: 'saved' });
      onSet();
    } catch (caught) {
      if (controller.signal.aborted) return;
      const error =
        caught instanceof AssistantApiError
          ? caught
          : new AssistantApiError('unknown', caught instanceof Error ? caught.message : '');
      if (error.code === 'invalid_credentials') setAskedForCurrent(true);
      setSaved({ status: 'failed', error });
    }
  }

  const failure =
    saved.status !== 'failed'
      ? null
      : saved.error.code === 'invalid_credentials'
        ? 'The current password is not right. If you have forgotten it, sign out and use “Forgot password?”.'
        : saved.error.code === 'weak_password'
          ? `Use between ${MIN_PASSWORD_CHARS} and ${MAX_PASSWORD_CHARS} characters.`
          : saved.error.code === 'rate_limited'
            ? `Too many attempts. Wait ${plural(Math.ceil((saved.error.retryAfterS ?? 60) / 60), 'minute', 'minutes')} and try again.`
            : saysNoSuchRoute(saved.error)
              ? 'This server has sign-in switched off, so there is no password to set.'
              : `${errorCopy(saved.error.code).title}. Nothing was changed.`;

  return (
    <main className="main">
      <section className="listing" aria-labelledby="account-heading">
        <h2 id="account-heading" className="listing__title">
          Account
        </h2>
        <p className="listing__intro">
          Signed in as <strong>{user.email}</strong>.{' '}
          {has
            ? 'You can sign in with your password or with a link sent to this address.'
            : 'You sign in with a link sent to this address. Set a password to sign in without waiting for an email.'}
        </p>

        <form className="account-form" onSubmit={(event) => void submit(event)} noValidate>
          <h3 className="listing__sub">{has ? 'Change your password' : 'Set a password'}</h3>

          {saved.status === 'saved' && (
            <div className="note" role="status">
              <h4 className="note__title" tabIndex={-1} ref={outcome}>
                Your password is set
              </h4>
              <p>Use it with {user.email} the next time you sign in.</p>
            </div>
          )}

          {needsCurrent && (
            <>
              <label className="composer__label" htmlFor={currentId}>
                Current password
              </label>
              <input
                id={currentId}
                className="sign-in__field"
                type={shown ? 'text' : 'password'}
                name="current-password"
                autoComplete="current-password"
                maxLength={MAX_PASSWORD_CHARS}
                value={current}
                aria-invalid={(touched && current === '') || undefined}
                onChange={(event) => setCurrent(event.target.value)}
              />
            </>
          )}

          <div className="sign-in__row">
            <label className="composer__label" htmlFor={nextId}>
              New password
            </label>
            <button type="button" className="sign-in__switch" aria-pressed={shown} onClick={() => setShown((was) => !was)}>
              {shown ? 'Hide' : 'Show'}
              <span className="visually-hidden"> password</span>
            </button>
          </div>
          <input
            id={nextId}
            className="sign-in__field"
            type={shown ? 'text' : 'password'}
            name="new-password"
            autoComplete="new-password"
            maxLength={MAX_PASSWORD_CHARS}
            value={next}
            aria-describedby={helpId}
            aria-invalid={(touched && tooShort) || undefined}
            onChange={(event) => setNext(event.target.value)}
          />
          <p id={helpId} className={touched && tooShort ? 'composer__help composer__help--error' : 'composer__help'}>
            {touched && tooShort
              ? `Use at least ${MIN_PASSWORD_CHARS} characters.`
              : `At least ${MIN_PASSWORD_CHARS} characters. A few unrelated words work well.`}
          </p>

          {failure && (
            <div className="note note--error" role="alert">
              <h4 className="note__title" tabIndex={-1} ref={outcome}>
                The password was not changed
              </h4>
              <p>{failure}</p>
            </div>
          )}

          <button type="submit" className="button button--primary" disabled={saving}>
            {saving ? 'Saving…' : has ? 'Change password' : 'Set password'}
          </button>
        </form>

        <Connections client={client} />
      </section>
    </main>
  );
}
