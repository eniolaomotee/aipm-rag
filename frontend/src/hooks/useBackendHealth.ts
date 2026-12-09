import { useCallback, useEffect, useRef, useState } from 'react';
import type { AssistantClient, BackendHealth, HealthProblem, HealthReport } from '../api/types';

export type HealthState = BackendHealth | 'checking';

/** How long after one check ends the next begins, while unavailable. */
export const RECHECK_MS = 15_000;

interface State {
  health: HealthState;
  problem?: HealthProblem;
  /** The backend's own reason, when it is one we have no wording for. */
  detail?: string;
  /** A check is in flight. True during the first one and during rechecks. */
  checking: boolean;
  /**
   * The check in flight has heard from the backend and is now waiting for
   * it to load its model. False while it is still finding out whether
   * anything is there.
   */
  alive: boolean;
}

/**
 * Whether the backend can answer. Checked when the page opens, on request,
 * and, for as long as it is unavailable, 15 seconds after each check ends.
 *
 * A check is not quick by nature: the backend loads its language model
 * before it answers, which can take from a few seconds to a few minutes.
 * So only one check runs at a time. Asking for another while one is in
 * flight joins the one in flight, and the next poll is scheduled only when
 * a check has finished. Nothing says the backend copes well with two
 * readiness requests at once, so it is never sent two.
 */
export function useBackendHealth(client: AssistantClient) {
  const [state, setState] = useState<State>({ health: 'checking', checking: true, alive: false });
  const inFlight = useRef<Promise<void> | null>(null);
  // Aborted when the page goes, so a check in flight is dropped with it.
  const page = useRef(new AbortController());

  const check = useCallback((): Promise<void> => {
    if (inFlight.current) return inFlight.current;

    const { signal } = page.current;
    setState((current) => ({ ...current, checking: true, alive: false }));

    const run = (async () => {
      let report: HealthReport;

      try {
        report = await client.health(signal, () => {
          if (!signal.aborted) setState((current) => ({ ...current, alive: true }));
        });
      } catch {
        report = { status: 'unavailable', problem: 'unreachable' };
      }

      // A check from a page that has gone must not clear its successor's.
      if (signal.aborted) return;
      inFlight.current = null;
      setState({
        health: report.status,
        problem: report.problem,
        detail: report.detail,
        checking: false,
        alive: false,
      });
    })();

    inFlight.current = run;
    return run;
  }, [client]);

  useEffect(() => {
    page.current = new AbortController();
    void check();

    return () => {
      page.current.abort();
      inFlight.current = null;
    };
  }, [check]);

  // Poll while unavailable. The timer starts when a check has finished, not
  // on a fixed beat, so a check that takes minutes is never overtaken.
  useEffect(() => {
    if (state.health !== 'unavailable' || state.checking) return;
    const timer = setTimeout(() => void check(), RECHECK_MS);
    return () => clearTimeout(timer);
  }, [state.health, state.checking, check]);

  return {
    health: state.health,
    problem: state.problem,
    detail: state.detail,
    checking: state.checking,
    alive: state.alive,
    check,
  };
}
