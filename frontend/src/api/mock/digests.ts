import type { Digest } from '../types';

const DRAFT = 'DRAFT — a person reviews this before it is sent.';

/**
 * Drafts as the scheduled jobs would hand them in, newest first. One holds
 * what a Jira ticket's author might have typed, to show it stays text.
 */
export const MOCK_DIGESTS: Digest[] = [
  {
    id: 'd-standup-2',
    kind: 'standup',
    created_at: '2026-12-17T09:00:04Z',
    text: `${DRAFT}\n\nStand-up, Thursday 17 December\n\nDone yesterday\n- DEMO-12 Sign-in by emailed link (Ada)\n- DEMO-15 Sprint backlog view (Ben)\n\nIn progress\n- DEMO-18 Risk register export (Ada)\n- DEMO-21 "Fix <b>bold</b> titles, see https://example.atlassian.net/browse/DEMO-21" (Chi)\n\nBlocked\n- DEMO-19 Waiting for the stakeholder list`,
  },
  {
    id: 'd-critical-1',
    kind: 'critical',
    created_at: '2026-12-14T08:30:00Z',
    text: `${DRAFT}\n\nThis week's critical tasks, from the saved schedule "Course project"\n\n- B Build the prototype: 14 to 18 December, no slack\n- D User testing: starts 21 December, no slack\n\nThe project finishes on 29 January 2026 if these hold.`,
  },
  {
    id: 'd-overdue-1',
    kind: 'overdue',
    created_at: '2026-12-17T09:05:10Z',
    text: `${DRAFT}\n\nOverdue\n- DEMO-9 Project charter sign-off, due 12 December (Ben)\n\nDue in the next 3 days\n- DEMO-18 Risk register export, due 18 December (Ada)\n- DEMO-22 Sprint 2 review slides, due 19 December (Chi)`,
  },
  {
    id: 'd-standup-1',
    kind: 'standup',
    created_at: '2026-12-16T09:00:03Z',
    text: `${DRAFT}\n\nStand-up, Wednesday 16 December\n\nDone yesterday\n- DEMO-11 Project board set up (Chi)\n\nIn progress\n- DEMO-12 Sign-in by emailed link (Ada)\n- DEMO-15 Sprint backlog view (Ben)\n\nBlocked\n- Nothing reported`,
  },
  {
    id: 'd-weekly-1',
    kind: 'weekly',
    created_at: '2026-12-11T16:00:07Z',
    text: `${DRAFT}\n\nWeek of 7 December\n\n6 issues closed, 4 opened, 9 open at the end of the week.\nSprint 1 goal met: students can sign in and see their backlog.\n\nCarried over\n- DEMO-9 Project charter sign-off\n- DEMO-18 Risk register export`,
  },
];
