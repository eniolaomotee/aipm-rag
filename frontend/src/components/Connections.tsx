import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { AssistantApiError, MAX_CREDENTIAL_CHARS, type Connector, type WorkspaceClient } from '../api/types';
import { errorCopy, formatWhen, plural } from '../lib/format';
import { navigate, normalise, ownPath } from '../router';

type ConnectionsClient = Pick<WorkspaceClient, 'listConnectors' | 'connect' | 'disconnect' | 'startConnection'>;

/**
 * Send the browser to where the user approves access. Only to an https
 * address, or to a path on this site (which is what the mock gives).
 */
export function leaveToApprove(address: string): boolean {
  let url: URL;
  try {
    url = new URL(address, window.location.origin);
  } catch {
    return false;
  }
  if (url.origin === window.location.origin) {
    navigate(url.pathname + url.search);
    return true;
  }
  if (url.protocol !== 'https:') return false;
  window.location.assign(url.href);
  return true;
}

/** What to type in each connector's fields, in the server's own terms (docs/api.md). */
const HINTS: Record<string, Record<string, { placeholder?: string; help: string }>> = {
  jira: {
    site: { placeholder: 'https://your-team.atlassian.net', help: 'Your Jira Cloud address, with nothing after .atlassian.net.' },
    email: { help: 'The email address of your Atlassian account.' },
    token: { help: 'An API token, not your password. Make one in your Atlassian account under Security, API tokens.' },
  },
  google_calendar: {
    client_id: {
      placeholder: '….apps.googleusercontent.com',
      help: 'The client ID of an OAuth client you made in your own Google Cloud project, with the Calendar API turned on.',
    },
    client_secret: { help: 'The secret of that same OAuth client.' },
    refresh_token: {
      help: 'A refresh token for the scope https://www.googleapis.com/auth/calendar.events, for example from the OAuth 2.0 Playground using your own client.',
    },
  },
  teams: {
    webhook: {
      placeholder: 'https://….logic.azure.com:443/workflows/…',
      help: 'In the Teams channel, open Workflows and add "Post to a channel when a webhook request is received". Paste the whole address it gives you. Connecting only checks its form: the first message you confirm shows whether Teams accepts it.',
    },
  },
};

/** Where a user withdraws an approval given on the service's own page: this site cannot do it for them. */
const WITHDRAW: Record<string, string> = {
  jira: 'remove the app under connected apps in your Atlassian account',
  slack: "remove the app under Manage apps in your Slack workspace's settings",
};

const toError = (caught: unknown) =>
  caught instanceof AssistantApiError ? caught : new AssistantApiError('unknown', caught instanceof Error ? caught.message : '');

function ConnectorRow({
  connector,
  client,
  onChange,
  leave,
}: {
  connector: Connector;
  client: ConnectionsClient;
  onChange: (next: Connector) => void;
  leave: (address: string) => boolean;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState<'connecting' | 'disconnecting' | 'leaving' | null>(null);
  const oauth = connector.auth === 'oauth';
  const [problem, setProblem] = useState<string | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  const blank = (name: string) => !(values[name] ?? '').trim();
  const hints = HINTS[connector.name] ?? {};

  function close() {
    // Nothing typed is kept once the form is closed, the token least of all.
    setValues({});
    setTouched(false);
    setOpen(false);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (busy || connector.fields.some((field) => blank(field.name))) return;

    const controller = new AbortController();
    request.current = controller;
    setBusy('connecting');
    setProblem(null);
    setSaid(null);

    try {
      const credentials = Object.fromEntries(connector.fields.map((field) => [field.name, values[field.name].trim()]));
      const next = await client.connect(connector.name, credentials, controller.signal);
      if (controller.signal.aborted) return;
      close();
      setSaid(`${connector.title} is connected${next.account ? ` as ${next.account}` : ''}.`);
      onChange(next);
    } catch (caught) {
      if (controller.signal.aborted) return;
      const error = toError(caught);
      setProblem(
        error.code === 'connector_rejected_credentials'
          ? `${connector.title} refused those details. Check each one and try again. Nothing was saved.`
          : error.code === 'invalid_request'
            ? `One of these is not in the form ${connector.title} expects. Check them against the notes under each box.`
            : error.code === 'rate_limited'
              ? `Too many tries. Wait ${plural(Math.ceil((error.retryAfterS ?? 600) / 60), 'minute', 'minutes')} and try again.`
              : error.code === 'connector_unavailable'
                ? `${connector.title} could not be reached. Nothing was saved; try again shortly.`
                : `${errorCopy(error.code).title}. Nothing was saved.`,
      );
    } finally {
      if (!controller.signal.aborted) setBusy(null);
    }
  }

  /** Connect by approving on the service's own page: nothing is typed here. */
  async function approve() {
    if (busy) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy('leaving');
    setProblem(null);
    setSaid(null);
    try {
      const here = ownPath(normalise(window.location.pathname)) ?? undefined;
      const start = await client.startConnection(connector.name, here, controller.signal);
      if (controller.signal.aborted) return;
      if (!leave(start.authorize_url)) {
        setProblem(`${connector.title}'s sign-in page could not be opened. Nothing was connected.`);
        setBusy(null);
      }
      // Otherwise the browser is on its way out; the button stays busy until it goes.
    } catch (caught) {
      if (controller.signal.aborted) return;
      const error = toError(caught);
      setProblem(
        error.code === 'rate_limited'
          ? `Too many tries. Wait ${plural(Math.ceil((error.retryAfterS ?? 600) / 60), 'minute', 'minutes')} and try again.`
          : `${errorCopy(error.code).title}. Nothing was connected.`,
      );
      setBusy(null);
    }
  }

  async function disconnect() {
    if (busy) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy('disconnecting');
    setProblem(null);
    setSaid(null);
    try {
      await client.disconnect(connector.name, controller.signal);
      if (controller.signal.aborted) return;
      setSaid(
        oauth
          ? `${connector.title} is disconnected: this site has forgotten its access. To withdraw the approval itself, ${WITHDRAW[connector.name] ?? `remove the app in your ${connector.title} account`}.`
          : `${connector.title} is disconnected. Nothing was changed in ${connector.title} itself.`,
      );
      onChange({ ...connector, connected: false, account: null, connected_at: null, site: null });
    } catch (caught) {
      if (controller.signal.aborted) return;
      setProblem(`It could not be disconnected: ${errorCopy(toError(caught).code).title.toLowerCase()}.`);
    } finally {
      if (!controller.signal.aborted) setBusy(null);
    }
  }

  return (
    <li className="connection">
      <div className="connection__head">
        <div>
          <h4 className="connection__title">{connector.title}</h4>
          <p className="connection__state">
            {connector.connected ? (
              <>
                <span className="connection__on">Connected</span>
                {connector.account && <> as {connector.account}</>}
                {connector.site && <> · {connector.site.name}</>}
                {connector.connected_at && (
                  <>
                    {' '}
                    · since <time dateTime={connector.connected_at}>{formatWhen(connector.connected_at)}</time>
                  </>
                )}
              </>
            ) : (
              'Not connected'
            )}
          </p>
        </div>

        {!open && (
          <div className="connection__buttons">
            <button
              type="button"
              className={connector.connected ? 'button button--quiet button--small' : 'button button--primary button--small'}
              disabled={busy !== null}
              aria-label={
                oauth
                  ? `${connector.connected ? 'Connect again to' : 'Connect'} ${connector.title}`
                  : `${connector.connected ? 'Change details for' : 'Connect'} ${connector.title}`
              }
              onClick={() => {
                if (oauth) return void approve();
                setProblem(null);
                setSaid(null);
                setOpen(true);
              }}
            >
              {busy === 'leaving' ? 'Opening…' : oauth ? (connector.connected ? 'Connect again' : 'Connect') : connector.connected ? 'Change details' : 'Connect'}
            </button>
            {connector.connected && (
              <button
                type="button"
                className="button button--quiet button--small"
                disabled={busy !== null}
                aria-label={`Disconnect ${connector.title}`}
                onClick={() => void disconnect()}
              >
                {busy === 'disconnecting' ? 'Disconnecting…' : 'Disconnect'}
              </button>
            )}
          </div>
        )}
      </div>

      {oauth && !connector.connected && (
        <p className="composer__help connection__how">
          You approve access on {connector.title}’s own sign-in page and come straight back. No password or token is typed here.
        </p>
      )}

      {open && !oauth && (
        <form className="account-form connection__form" onSubmit={(event) => void submit(event)} noValidate aria-label={`Connect ${connector.title}`}>
          {connector.fields.map((field) => {
            const hint = hints[field.name];
            const missing = touched && blank(field.name);
            return (
              <div key={field.name} className="connection__field">
                <label className="composer__label" htmlFor={`${id}-${field.name}`}>
                  {field.label}
                </label>
                <input
                  id={`${id}-${field.name}`}
                  className="sign-in__field"
                  type={field.secret ? 'password' : 'text'}
                  // Not a sign-in to this site: a password manager must not offer or save the account's own.
                  autoComplete="off"
                  spellCheck={false}
                  autoCapitalize="none"
                  maxLength={MAX_CREDENTIAL_CHARS}
                  placeholder={hint?.placeholder}
                  value={values[field.name] ?? ''}
                  aria-describedby={`${id}-${field.name}-help`}
                  aria-invalid={missing || undefined}
                  onChange={(event) => setValues((was) => ({ ...was, [field.name]: event.target.value }))}
                />
                <p id={`${id}-${field.name}-help`} className={missing ? 'composer__help composer__help--error' : 'composer__help'}>
                  {missing ? `${field.label} is needed.` : (hint?.help ?? '')}
                </p>
              </div>
            );
          })}

          <p className="composer__help">
            These are checked with {connector.title} and stored encrypted on the server. They are never shown again, and
            the assistant sees only what this account may see.
          </p>

          <div className="connection__buttons">
            <button type="submit" className="button button--primary" disabled={busy !== null}>
              {busy === 'connecting' ? 'Checking…' : connector.connected ? 'Save' : 'Connect'}
            </button>
            <button type="button" className="button button--quiet" disabled={busy !== null} onClick={close}>
              Cancel
            </button>
          </div>
        </form>
      )}

      <p role="status" className="connection__said">
        {said}
      </p>
      {problem && (
        <p role="alert" className="connection__problem">
          {problem}
        </p>
      )}
    </li>
  );
}

/**
 * The outside services the signed-in user can connect, such as Jira. Shows
 * nothing when the server has none switched on, or cannot say.
 */
export function Connections({
  client,
  leave = leaveToApprove,
}: {
  client: ConnectionsClient;
  /** Sends the browser to the service's sign-in page. Replaced in tests. */
  leave?: (address: string) => boolean;
}) {
  const [connectors, setConnectors] = useState<Connector[]>([]);

  useEffect(() => {
    const stop = new AbortController();
    client
      .listConnectors(stop.signal)
      .then((found) => !stop.signal.aborted && setConnectors(found))
      .catch(() => {
        // Not known: the section stays out of the way, as when there are none.
      });
    return () => stop.abort();
  }, [client]);

  if (connectors.length === 0) return null;

  return (
    <section className="connections" aria-labelledby="connections-heading">
      <h3 id="connections-heading" className="listing__sub">
        Connected tools
      </h3>
      <p className="listing__intro">
        Connect a tool to let the assistant read from it when you ask, and to prepare changes for you. It never changes
        anything there until you press Confirm on that change.
      </p>
      <ul className="connections__list">
        {connectors.map((connector) => (
          <ConnectorRow
            key={connector.name}
            connector={connector}
            client={client}
            leave={leave}
            onChange={(next) => setConnectors((all) => all.map((one) => (one.name === next.name ? next : one)))}
          />
        ))}
      </ul>
    </section>
  );
}
