import { useEffect, useId, useRef, useState } from 'react';
import { AssistantApiError, type ConnectorAction, type ConnectorRead, type WorkspaceClient } from '../api/types';
import { errorCopy, plural } from '../lib/format';
import { Icon } from './Icon';

/** What the card needs from a backend. Left out when the backend has no such routes. */
export type ActionClient = Pick<WorkspaceClient, 'getAction' | 'confirmAction' | 'cancelAction'>;

const SERVICE_NAMES: Record<string, string> = { jira: 'Jira', slack: 'Slack', google_calendar: 'Google Calendar', teams: 'Teams', fake: 'the test service' };

/** How a connector is named in a sentence. */
export function serviceName(connector: string): string {
  return SERVICE_NAMES[connector] ?? connector.charAt(0).toUpperCase() + connector.slice(1);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const words = (key: string) => {
  const spaced = key.replace(/_/g, ' ');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
};

interface Item {
  title: string;
  kind: string | null;
  /** When it happens, for a calendar event: "Mon 21 Dec 2026, 10:00 to 11:00 (1 hour)". */
  when: string | null;
  note: string | null;
}

/** Names for arguments whose own names would not tell a reader what they are. */
function label(key: string, details: Record<string, unknown>): string {
  if (key === 'channel_name') return 'Channel';
  // An ID beside a name is shown as an ID; alone, it is all there is to name the channel.
  if (key === 'channel') return typeof details.channel_name === 'string' ? 'Channel ID' : 'Channel';
  if (key === 'team') return 'Team ID';
  return words(key);
}

const DAY = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });

function span(minutes: number): string {
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return [hours ? plural(hours, 'hour', 'hours') : '', rest ? plural(rest, 'minute', 'minutes') : ''].filter(Boolean).join(' ');
}

/**
 * A calendar event's date, start and length as one line, with the end worked
 * out. No time zone is applied: the times are the calendar's own. Null when
 * the three are not in the form the server documents, so they are shown as given.
 */
export function eventWhen(date: unknown, start: unknown, minutes: unknown): string | null {
  if (typeof date !== 'string' || typeof start !== 'string' || typeof minutes !== 'number') return null;
  const day = /^\d{4}-\d{2}-\d{2}$/.test(date) ? Date.parse(`${date}T00:00:00Z`) : NaN;
  const clockTime = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(start);
  if (Number.isNaN(day) || !clockTime || !Number.isInteger(minutes) || minutes <= 0) return null;

  const ends = Number(clockTime[1]) * 60 + Number(clockTime[2]) + minutes;
  const two = (n: number) => String(n).padStart(2, '0');
  const end = `${two(Math.floor(ends / 60) % 24)}:${two(ends % 60)}${ends >= 24 * 60 ? ' the next day' : ''}`;
  return `${DAY.format(day)}, ${start} to ${end} (${span(minutes)})`;
}

/**
 * The arguments as something to read: the single values as "Project: DEMO",
 * and the list (the issues to create) one to a line. Nothing is left out, so
 * what is confirmed is what was shown.
 */
function readDetails(details: Record<string, unknown>): {
  facts: Array<[string, string]>;
  items: Item[];
  message: string | null;
  events: boolean;
} {
  const facts: Array<[string, string]> = [];
  const items: Item[] = [];
  // The text of a message to post is read as a message, whole, not as one fact among others.
  const message = typeof details.text === 'string' && details.text ? details.text : null;
  let events = false;

  // The channel's name before its IDs, whatever order the server sent them in.
  const entries = Object.entries(details).sort(([a], [b]) => Number(b === 'channel_name') - Number(a === 'channel_name'));

  for (const [key, value] of entries) {
    if (key === 'text' && message !== null) continue;
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      facts.push([label(key, details), String(value)]);
    } else if (Array.isArray(value)) {
      for (const entry of value) {
        if (!isRecord(entry)) {
          items.push({ title: typeof entry === 'string' ? entry : JSON.stringify(entry), kind: null, when: null, note: null });
          continue;
        }
        const { summary, title, name, type, description, ...all } = entry;
        const heading = [summary, title, name].find((candidate) => typeof candidate === 'string' && candidate.trim());
        // A calendar event: its date, start and length read as one line. Otherwise they are listed as given.
        const when = eventWhen(all.date, all.start, all.minutes);
        const { date: _date, start: _start, minutes: _minutes, ...others } = all;
        const rest = when ? others : all;
        if (when) events = true;
        const more = Object.entries(rest)
          .filter(([, extra]) => extra !== null && extra !== '')
          .map(([extraKey, extra]) => `${words(extraKey)}: ${typeof extra === 'string' ? extra : JSON.stringify(extra)}`);
        const note = [typeof description === 'string' ? description.trim() : '', ...more].filter(Boolean).join(' · ');
        items.push({
          title: typeof heading === 'string' ? heading : JSON.stringify(entry),
          kind: typeof type === 'string' && type ? type : null,
          when,
          note: note || null,
        });
      }
    } else if (value !== null && value !== undefined) {
      facts.push([words(key), JSON.stringify(value)]);
    }
  }
  return { facts, items, message, events };
}

interface Made {
  key: string;
  url: string | null;
}

/**
 * What the service says it made or changed: a list for an operation on
 * several things, one object for an operation on one. A link is kept only
 * when it is an https address.
 */
function madeFrom(value: unknown): Made[] {
  const entries = Array.isArray(value) ? value : isRecord(value) ? [value] : [];
  return entries.flatMap((entry) => {
    if (!isRecord(entry) || typeof entry.key !== 'string' || !entry.key) return [];
    const url = typeof entry.url === 'string' && /^https:\/\//i.test(entry.url) ? entry.url : null;
    return [{ key: entry.key, url }];
  });
}

function MadeList({ made, label }: { made: Made[]; label: string }) {
  if (made.length === 0) return null;
  return (
    <ul className="action__made" aria-label={label}>
      {made.map((item) => (
        <li key={item.key}>
          {item.url ? (
            <a href={item.url} target="_blank" rel="noopener noreferrer">
              {item.key}
              <span className="visually-hidden"> (opens in a new tab)</span>
            </a>
          ) : (
            item.key
          )}
        </li>
      ))}
    </ul>
  );
}

const clock = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

/**
 * A change to a connected service, waiting for the user. Nothing runs until
 * Confirm is pressed; afterwards the card says what the service did. The
 * answer carries the action as it was proposed, so the card asks the backend
 * where it stands now.
 */
export function ActionCard({ action: proposed, client }: { action: ConnectorAction; client?: ActionClient }) {
  const [action, setAction] = useState(proposed);
  const [doing, setDoing] = useState<'confirming' | 'cancelling' | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const heading = useId();
  const alive = useRef(true);
  const service = serviceName(action.connector);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // A stored answer shows the action as proposed; it may since have run, been cancelled or expired.
  useEffect(() => {
    if (!client) return;
    const stop = new AbortController();
    client
      .getAction(proposed.id, stop.signal)
      .then((now) => !stop.signal.aborted && setAction(now))
      .catch(() => {
        // Not known: the card stays as proposed, and Confirm will say if it is too late.
      });
    return () => stop.abort();
  }, [client, proposed.id]);

  // Expiry is the server's to decide; this only stops the page offering what will be refused.
  const pending = action.status === 'pending';
  useEffect(() => {
    if (!pending) return;
    const left = Date.parse(action.expires_at) - Date.now();
    if (!Number.isFinite(left)) return;
    const timer = setTimeout(() => setAction((now) => (now.status === 'pending' ? { ...now, status: 'expired' } : now)), Math.max(left, 0));
    return () => clearTimeout(timer);
  }, [pending, action.expires_at]);

  async function act(doingNow: 'confirming' | 'cancelling') {
    if (!client || doing) return;
    setDoing(doingNow);
    setProblem(null);
    try {
      const after = await (doingNow === 'confirming' ? client.confirmAction(action.id) : client.cancelAction(action.id));
      if (alive.current) setAction(after);
    } catch (error) {
      // The request may have failed after the server acted on it: ask where the action stands.
      let stands: ConnectorAction | null = null;
      try {
        stands = await client.getAction(action.id);
      } catch {
        // Still not known.
      }
      if (!alive.current) return;
      if (stands) setAction(stands);
      if (!stands || stands.status === 'pending') {
        const code = error instanceof AssistantApiError ? error.code : 'unknown';
        setProblem(
          `${doingNow === 'confirming' ? 'It could not be confirmed' : 'It could not be cancelled'}: ${errorCopy(code).title.toLowerCase()}.` +
            (stands ? '' : ` Check ${service} before trying again.`),
        );
      }
    } finally {
      if (alive.current) setDoing(null);
    }
  }

  const { facts, items, message, events } = readDetails(action.details);
  const result = action.result ?? {};
  const failedCode = typeof result.code === 'string' ? result.code : null;

  return (
    <section className={`action action--${action.status}`} aria-labelledby={heading}>
      <p className="action__eyebrow">
        {pending ? `Waiting for you · ${service}` : service}
      </p>
      <h3 className="action__summary" id={heading}>
        {action.summary}
      </h3>

      {facts.length > 0 && (
        <dl className="action__facts">
          {facts.map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}

      {message !== null && (
        <figure className="action__message">
          <figcaption>The message, word for word</figcaption>
          <blockquote>{message}</blockquote>
          {pending && <p className="action__hint">It is posted as plain text under your name, so nothing in it becomes a mention or a link.</p>}
        </figure>
      )}

      {items.length > 0 && (
        <ol className="action__items" aria-label="What will be sent">
          {items.map((item, index) => (
            <li key={index}>
              {item.kind && <span className="action__kind">{item.kind}</span>}
              <span className="action__title">{item.title}</span>
              {item.when && <span className="action__when">{item.when}</span>}
              {item.note && <span className="action__note">{item.note}</span>}
            </li>
          ))}
        </ol>
      )}

      {events && pending && (
        <p className="action__hint">Times are in your calendar’s own time zone. No guests are added and nobody is notified.</p>
      )}

      {pending && (
        <>
          <div className="action__buttons">
            <button
              type="button"
              className="button button--primary"
              disabled={!client || doing !== null}
              onClick={() => void act('confirming')}
            >
              {doing === 'confirming' ? 'Working…' : 'Confirm'}
            </button>
            <button
              type="button"
              className="button button--quiet"
              disabled={!client || doing !== null}
              onClick={() => void act('cancelling')}
            >
              {doing === 'cancelling' ? 'Cancelling…' : 'Cancel'}
            </button>
          </div>
          <p className="action__hint">
            Nothing is changed in {service} until you confirm. This offer ends at{' '}
            <time dateTime={action.expires_at}>{clock(action.expires_at)}</time>.
          </p>
        </>
      )}

      <div role="status" className="action__outcome">
        {action.status === 'running' && <p>{service} is still working on this. Open the conversation again shortly to see the result.</p>}

        {action.status === 'done' && (
          <>
            <p className="action__done">
              <Icon name="check" />
              <span>{typeof result.summary === 'string' ? result.summary : 'Done.'}</span>
            </p>
            <MadeList made={madeFrom(result.data)} label="What was changed" />
          </>
        )}

        {action.status === 'failed' && (
          <>
            <p className="action__failed">
              {failedCode === 'outcome_unknown'
                ? `It is not known whether this was done. Check ${service} before asking again, so nothing is created twice.`
                : `This was not completed. ${typeof result.message === 'string' ? result.message : ''}`.trim()}
            </p>
            {madeFrom(result.partial).length > 0 && (
              <>
                <p>
                  {plural(madeFrom(result.partial).length, 'item was', 'items were')} created before it stopped, so do not
                  ask for {madeFrom(result.partial).length === 1 ? 'it' : 'them'} again:
                </p>
                <MadeList made={madeFrom(result.partial)} label="What was created before it stopped" />
              </>
            )}
          </>
        )}

        {action.status === 'cancelled' && <p>Cancelled. Nothing was changed in {service}.</p>}
        {action.status === 'expired' && <p>This offer ended without being confirmed. Nothing was changed. Ask again to get a new one.</p>}
      </div>

      {problem && (
        <p className="action__problem" role="alert">
          {problem}
        </p>
      )}
    </section>
  );
}

/** What was read from connected services to write the answer. */
export function ConnectorReads({ reads }: { reads: ConnectorRead[] }) {
  if (reads.length === 0) return null;
  return (
    <ul className="reads" aria-label="Read from your connected tools">
      {reads.map((read, index) => (
        <li key={index}>
          <span className="reads__from">Read from {serviceName(read.connector)}</span>
          {read.summary}
        </li>
      ))}
    </ul>
  );
}
