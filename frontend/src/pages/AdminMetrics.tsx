import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { AssistantApiError, type AdminMetrics, type RatingTotals, type WorkspaceClient } from '../api/types';
import { ListError } from '../components/ListStates';
import { formatDuration, formatShare, formatUptime, plural } from '../lib/format';

type State =
  | { status: 'loading' }
  | { status: 'ready'; metrics: AdminMetrics; at: Date; refreshing: boolean; stale: AssistantApiError | null }
  | { status: 'failed'; error: AssistantApiError };

function toApiError(error: unknown): AssistantApiError {
  if (error instanceof AssistantApiError) return error;
  return new AssistantApiError('unknown', error instanceof Error ? error.message : '');
}

const NUMBER = new Intl.NumberFormat('en');
const CLOCK = new Intl.DateTimeFormat('en-GB', { timeStyle: 'medium' });

/** The stages in the order an answer goes through them, and what each is called here. */
const STAGES: Array<[string, string]> = [
  ['total', 'Whole answer'],
  ['queue', 'Waiting in the queue'],
  ['search', 'Searching the documents'],
  ['generate', 'Writing the answer (the model)'],
  ['from_cache', 'Answers given from the cache'],
];

/** What the error codes that turn a student away mean, in a few words. */
const ERROR_WORDS: Record<string, string> = {
  busy: 'turned away because the queue was full',
  rate_limited: 'turned away for asking too often',
  question_in_progress: 'asked while their last question was still being answered',
  model_unavailable: 'failed because the model could not be reached',
  generation_failed: 'failed because the model gave nothing usable',
  retrieval_failed: 'failed because the documents could not be searched',
  storage_unavailable: 'failed because the application database could not be reached',
  timeout: 'took too long',
};

/** A wait in the queue this long, for the slowest 1 in 20, is worth pointing out. */
const LONG_QUEUE_MS = 10_000;

function Figure({ label, value, detail }: { label: string; value: ReactNode; detail?: ReactNode }) {
  return (
    <div className="figure">
      <dt className="figure__label">{label}</dt>
      <dd className="figure__value">{value}</dd>
      {detail && <dd className="figure__detail">{detail}</dd>}
    </div>
  );
}

const NOT_REPORTED = <span className="figure__none">Not reported</span>;

function ratingWords(totals: RatingTotals): string {
  const all = totals.up + totals.down;
  if (all === 0) return 'No ratings yet';
  const share = totals.down_share ?? totals.down / all;
  return `${formatShare(share)} not helpful`;
}

function Figures({ metrics }: { metrics: AdminMetrics }) {
  const { answers, queue, feedback, cache, errors } = metrics;
  const turnedAway = (errors.busy ?? 0) + (errors.rate_limited ?? 0);
  const looked = cache ? cache.hit + cache.miss : 0;

  return (
    <dl className="figures">
      <Figure
        label="Answers given"
        value={answers ? NUMBER.format(answers.total) : NOT_REPORTED}
        detail={answers && `${NUMBER.format(answers.follow_ups)} of them to follow-up questions`}
      />
      <Figure
        label="Declined"
        value={answers ? NUMBER.format(answers.declined) : NOT_REPORTED}
        detail={
          answers &&
          (answers.total > 0
            ? `${formatShare(answers.declined / answers.total)} of answers: the documents did not cover the question`
            : 'The documents did not cover the question')
        }
      />
      <Figure
        label="Answering now"
        value={queue ? NUMBER.format(queue.answering) : NOT_REPORTED}
        detail={
          queue &&
          `${queue.max_concurrent !== null ? `of ${queue.max_concurrent} at once` : 'at this moment'} · ${NUMBER.format(queue.waiting)} waiting${queue.max_waiting !== null ? ` of ${queue.max_waiting} places` : ''}`
        }
      />
      <Figure
        label="Students turned away"
        value={NUMBER.format(turnedAway)}
        detail={
          turnedAway === 0
            ? 'Nobody met a full queue or their own limit'
            : `${NUMBER.format(errors.busy ?? 0)} by a full queue, ${NUMBER.format(errors.rate_limited ?? 0)} by their own limit`
        }
      />
      <Figure
        label="Ratings, all time"
        value={feedback ? `${NUMBER.format(feedback.up)} helpful · ${NUMBER.format(feedback.down)} not` : NOT_REPORTED}
        detail={
          feedback
            ? `${ratingWords(feedback)}${feedback.last_7_days ? ` · last 7 days: ${feedback.last_7_days.up} helpful, ${feedback.last_7_days.down} not` : ''}`
            : 'The application database could not be read'
        }
      />
      <Figure
        label="Answers from the cache"
        value={cache ? (looked > 0 ? formatShare(cache.hit / looked) : 'None yet') : NOT_REPORTED}
        detail={
          cache &&
          `${NUMBER.format(cache.hit)} of ${NUMBER.format(looked)} questions that could use it${cache.entries !== null ? ` · ${NUMBER.format(cache.entries)} answers kept` : ''}`
        }
      />
    </dl>
  );
}

function Timings({ metrics }: { metrics: AdminMetrics }) {
  const known = STAGES.filter(([stage]) => metrics.timings[stage]);
  const others = Object.keys(metrics.timings)
    .filter((stage) => !STAGES.some(([name]) => name === stage))
    .map((stage): [string, string] => [stage, stage]);
  const rows = [...known, ...others];

  if (rows.length === 0) {
    return <p className="listing__empty">No answer has been timed since the server started.</p>;
  }

  // Bars are drawn against the slowest "slow" figure, so the stages can be compared at a glance.
  const longest = Math.max(...rows.map(([stage]) => metrics.timings[stage].p95_ms), 1);

  return (
    <div className="timings">
      <table className="timings__table">
        <caption className="visually-hidden">How long answers take, by stage</caption>
        <thead>
          <tr>
            <th scope="col">Stage</th>
            <th scope="col">Typical</th>
            <th scope="col">Slow (1 in 20)</th>
            <th scope="col">Slowest</th>
            <th scope="col">Answers</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([stage, label]) => {
            const timing = metrics.timings[stage];

            return (
              <tr key={stage}>
                <th scope="row">
                  {label}
                  <span className="timings__bar" aria-hidden="true">
                    <span className="timings__typical" style={{ width: `${(timing.median_ms / longest) * 100}%` }} />
                    <span className="timings__slow" style={{ width: `${(timing.p95_ms / longest) * 100}%` }} />
                  </span>
                </th>
                <td>{formatDuration(timing.median_ms)}</td>
                <td>{formatDuration(timing.p95_ms)}</td>
                <td>{formatDuration(timing.max_ms)}</td>
                <td>{NUMBER.format(timing.count)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted">
        Typical is the median; slow is the 95th percentile. Of the most recent answers that were not given from the
        cache.
      </p>
    </div>
  );
}

function Problems({ metrics }: { metrics: AdminMetrics }) {
  const errors = Object.entries(metrics.errors).filter(([, count]) => count > 0);
  const failures = Object.entries(metrics.model_failures).filter(([, count]) => count > 0);
  const queueSlow = (metrics.timings.queue?.p95_ms ?? 0) >= LONG_QUEUE_MS;
  const left = metrics.left_the_queue ?? 0;

  if (errors.length === 0 && failures.length === 0 && !queueSlow && left === 0) {
    return <p className="listing__empty">No request has failed or been turned away since the server started.</p>;
  }

  return (
    <ul className="problems">
      {queueSlow && (
        <li>
          <strong>Waiting is long.</strong> The slowest 1 in 20 waited {formatDuration(metrics.timings.queue.p95_ms)} in
          the queue: more people are asking than the server answers at once.
        </li>
      )}
      {errors.map(([code, count]) => (
        <li key={code}>
          <strong>{plural(count, 'request', 'requests')}</strong> {ERROR_WORDS[code] ?? 'ended with this error'}{' '}
          <code>{code}</code>
        </li>
      ))}
      {failures.map(([kind, count]) => (
        <li key={kind}>
          <strong>{plural(count, 'time', 'times')}</strong> the model provider failed with <code>{kind}</code>
        </li>
      ))}
      {left > 0 && (
        <li>
          <strong>{plural(left, 'person', 'people')}</strong> closed the page while waiting in the queue
        </li>
      )}
    </ul>
  );
}

/**
 * How the server is doing, for an admin: `GET /admin/metrics`, set out to be
 * read. A snapshot taken when the page opens and again on request; there is
 * no history behind it.
 */
export function AdminMetricsPanel({ client }: { client: WorkspaceClient }) {
  const [state, setState] = useState<State>({ status: 'loading' });
  const request = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;

    // Figures already on screen stay there while newer ones are fetched.
    setState((current) => (current.status === 'ready' ? { ...current, refreshing: true } : { status: 'loading' }));

    try {
      const metrics = await client.getAdminMetrics(controller.signal);
      if (!controller.signal.aborted) setState({ status: 'ready', metrics, at: new Date(), refreshing: false, stale: null });
    } catch (caught) {
      if (controller.signal.aborted) return;
      const error = toApiError(caught);
      // Old figures are still true of their moment: keep them, and say they are old.
      setState((current) =>
        current.status === 'ready' ? { ...current, refreshing: false, stale: error } : { status: 'failed', error },
      );
    }
  }, [client]);

  useEffect(() => {
    void load();
    return () => request.current?.abort();
  }, [load]);

  return (
    <section className="listing" aria-labelledby="metrics-heading">
      <div className="listing__head">
        <h2 id="metrics-heading" className="listing__title">
          How the assistant is doing
        </h2>
        <button
          type="button"
          className="button button--quiet button--small"
          onClick={() => void load()}
          disabled={state.status === 'loading' || (state.status === 'ready' && state.refreshing)}
        >
          {state.status === 'ready' && state.refreshing ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {state.status === 'loading' && (
        <p className="loading__text" role="status">
          Loading…
        </p>
      )}

      {state.status === 'failed' && <ListError error={state.error} what="The figures" onRetry={() => void load()} />}

      {state.status === 'ready' && (
        <>
          <p className="listing__intro" role="status">
            {state.metrics.uptime_s !== null
              ? `Counted since the server last started, ${formatUptime(state.metrics.uptime_s)} ago. `
              : 'Counted since the server last started. '}
            As of {CLOCK.format(state.at)}. The counts start again from nothing when the server restarts; the ratings
            do not.
          </p>

          {state.stale && (
            <div className="note note--partial" role="alert">
              <p>These figures could not be refreshed and are from {CLOCK.format(state.at)}.</p>
            </div>
          )}

          <Figures metrics={state.metrics} />

          <h3 className="listing__sub">How long answers take</h3>
          <Timings metrics={state.metrics} />

          <h3 className="listing__sub">What went wrong</h3>
          <Problems metrics={state.metrics} />
        </>
      )}
    </section>
  );
}
