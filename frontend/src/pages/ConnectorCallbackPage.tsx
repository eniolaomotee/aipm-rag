import { useEffect, useId, useState } from 'react';
import { AssistantApiError, type ConnectionResult, type Connector, type ConnectorSite, type WorkspaceClient } from '../api/types';
import { errorCopy } from '../lib/format';
import { Link, navigate, ownPath, PATHS } from '../router';

type CallbackClient = Pick<WorkspaceClient, 'finishConnection' | 'listConnectors' | 'listConnectorSites' | 'chooseConnectorSite'>;

const TITLES: Record<string, string> = { jira: 'Jira', slack: 'Slack', google_calendar: 'Google Calendar', teams: 'Microsoft Teams' };

/**
 * One hand-over per approval, however often this page is drawn: the code works
 * once, and a second post of it would be refused.
 */
const handedOver = new WeakMap<object, Map<string, Promise<ConnectionResult>>>();

const toError = (caught: unknown) =>
  caught instanceof AssistantApiError ? caught : new AssistantApiError('unknown', caught instanceof Error ? caught.message : '');

type View =
  | { kind: 'working' }
  | { kind: 'cancelled' }
  | { kind: 'failed'; title: string; advice: string }
  | { kind: 'sites'; sites: ConnectorSite[]; returnTo: string | null }
  | { kind: 'done'; connector: Connector; returnTo: string | null };

/**
 * Where a connected service sends the browser back after the user approves or
 * declines. Hands what came back to the server, asks which site when the
 * account has several, then returns the user to where they started.
 */
export function ConnectorCallbackPage({ client, name, search }: { client: CallbackClient; name: string; search: string }) {
  const id = useId();
  const title = TITLES[name] ?? 'The tool';
  const [view, setView] = useState<View>({ kind: 'working' });
  const [chosen, setChosen] = useState('');
  const [choosing, setChoosing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(search);
    const code = params.get('code');
    const state = params.get('state');
    // Declined on the service's page, or the address carries nothing to hand over: nothing is called.
    if (params.get('error') || !code || !state) {
      setView({ kind: 'cancelled' });
      return;
    }

    let live = true;
    const key = `${name}\n${state}\n${code}`;
    const mine = handedOver.get(client) ?? new Map<string, Promise<ConnectionResult>>();
    handedOver.set(client, mine);
    let handing = mine.get(key);
    if (!handing) {
      handing = client.finishConnection(name, code, state);
      mine.set(key, handing);
    }

    handing
      .then(async (result) => {
        if (!live) return;
        if (result.connector.connected) return setView({ kind: 'done', connector: result.connector, returnTo: result.return_to });
        // Approved, but the account reaches several sites: ask which.
        const sites = await client.listConnectorSites(name);
        if (!live) return;
        setChosen(sites[0]?.id ?? '');
        setView({ kind: 'sites', sites, returnTo: result.return_to });
      })
      .catch(async (caught) => {
        if (!live) return;
        const error = toError(caught);
        if (error.code === 'oauth_state_invalid') {
          // This page reloaded after it had already worked: the server says whether it did.
          try {
            const connector = (await client.listConnectors()).find((one) => one.name === name);
            if (!live) return;
            if (connector?.connected) return setView({ kind: 'done', connector, returnTo: null });
          } catch {
            // Not known: say what is known, below.
          }
          if (!live) return;
        }
        setView({
          kind: 'failed',
          title:
            error.code === 'connector_rejected_credentials'
              ? `${title} did not accept the approval`
              : error.code === 'connector_unavailable'
                ? `${title} could not be reached`
                : errorCopy(error.code).title,
          advice:
            error.code === 'connector_rejected_credentials'
              ? name === 'jira'
                ? `The account may have no ${title} site. Nothing was connected.`
                : 'A permission may have been left out, or the approval was not finished. Nothing was connected: start again and approve everything asked.'
              : 'Nothing was connected. Start again from the Account page.',
        });
      });

    return () => {
      live = false;
    };
  }, [client, name, search, title]);

  // Connected: go back to where the user started, as a path on this site only.
  useEffect(() => {
    if (view.kind === 'done') navigate(ownPath(view.returnTo) ?? PATHS.account, { replace: true });
  }, [view]);

  async function choose() {
    if (view.kind !== 'sites' || !chosen || choosing) return;
    setChoosing(true);
    setProblem(null);
    try {
      const connector = await client.chooseConnectorSite(name, chosen);
      setView({ kind: 'done', connector, returnTo: view.returnTo });
    } catch (caught) {
      const error = toError(caught);
      setProblem(
        error.code === 'connector_unavailable'
          ? 'That site could not be reached, so nothing changed. Try again, or pick another.'
          : `${errorCopy(error.code).title}. Nothing changed.`,
      );
      setChoosing(false);
    }
  }

  return (
    <main className="main">
      <section className="listing callback" aria-labelledby={`${id}-heading`}>
        <h2 id={`${id}-heading`} className="listing__title">
          {view.kind === 'cancelled'
            ? `${title} was not connected`
            : view.kind === 'failed'
              ? view.title
              : view.kind === 'sites'
                ? `Which ${title} site?`
                : view.kind === 'done'
                  ? `${title} is connected`
                  : `Connecting ${title}…`}
        </h2>

        {view.kind === 'working' && (
          <p role="status" className="listing__intro">
            Finishing the connection. This takes a moment.
          </p>
        )}

        {view.kind === 'cancelled' && (
          <p className="listing__intro">
            The connection was cancelled, so nothing was connected. <Link to={PATHS.account}>Back to Account</Link>
          </p>
        )}

        {view.kind === 'failed' && (
          <p role="alert" className="listing__intro">
            {view.advice} <Link to={PATHS.account}>Back to Account</Link>
          </p>
        )}

        {view.kind === 'sites' && (
          <form
            className="account-form"
            onSubmit={(event) => {
              event.preventDefault();
              void choose();
            }}
          >
            <p className="listing__intro">Your account reaches more than one. The assistant uses the one you pick; nothing is read until you do.</p>
            <fieldset className="callback__sites">
              <legend className="visually-hidden">{title} site</legend>
              {view.sites.map((site) => (
                <label key={site.id} className="callback__site">
                  <input type="radio" name={`${id}-site`} value={site.id} checked={chosen === site.id} onChange={() => setChosen(site.id)} />
                  <span>
                    <span className="callback__site-name">{site.name}</span>
                    <span className="callback__site-url">{site.url.replace(/^https:\/\//, '')}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <div className="connection__buttons">
              <button type="submit" className="button button--primary" disabled={choosing || !chosen}>
                {choosing ? 'Saving…' : 'Use this site'}
              </button>
            </div>
            {problem && (
              <p role="alert" className="connection__problem">
                {problem}
              </p>
            )}
          </form>
        )}
      </section>
    </main>
  );
}
