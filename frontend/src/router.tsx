import { type AnchorHTMLAttributes, type MouseEvent, useSyncExternalStore } from 'react';

/**
 * The few pages of this interface, by path. No routing library: a path is
 * read from the address bar, and a link changes it without reloading.
 *
 * Whatever serves the built page must answer every one of these paths with
 * index.html (see the README), or a reload on a page other than "/" fails.
 */

export const PATHS = {
  ask: '/',
  history: '/history',
  library: '/library',
  /** A task list scheduled into a Gantt chart. */
  schedule: '/schedule',
  admin: '/admin',
  /** Drafts written by the scheduled jobs, for an admin to review. */
  digests: '/digests',
  /** Setting or changing a password. */
  account: '/account',
  signIn: '/sign-in',
  /** Where an emailed sign-in link lands, with its token in the fragment. */
  verify: '/sign-in/verify',
} as const;

/** Where a connected service sends the browser back after the user approves or declines: "/connectors/jira/callback". */
export function connectorCallbackName(path: string): string | null {
  return /^\/connectors\/([a-z0-9_-]+)\/callback$/.exec(path)?.[1] ?? null;
}

/**
 * A path on this site, or null. Used before going anywhere a server or an
 * address named: one leading "/", no "//", no backslash, nothing that could
 * be read as another site.
 */
export function ownPath(value: string | null | undefined): string | null {
  if (!value || value.length > 200 || !value.startsWith('/') || value.includes('//') || value.includes('\\')) return null;
  // eslint-disable-next-line no-control-regex
  return /[\u0000-\u001f]/.test(value) ? null : value;
}

const CHANGED = 'aipm:navigate';

function subscribe(onChange: () => void): () => void {
  window.addEventListener('popstate', onChange);
  window.addEventListener(CHANGED, onChange);
  return () => {
    window.removeEventListener('popstate', onChange);
    window.removeEventListener(CHANGED, onChange);
  };
}

/** A path without a trailing slash, so "/history/" and "/history" are one page. */
export function normalise(path: string): string {
  return path.length > 1 ? path.replace(/\/+$/, '') : '/';
}

/** The current path. The component re-renders when it changes. */
export function usePath(): string {
  return useSyncExternalStore(subscribe, () => normalise(window.location.pathname));
}

/**
 * Go to a page of this interface. `replace` leaves no entry to go back to,
 * for a move the user did not make (after signing in, say).
 */
export function navigate(path: string, options: { replace?: boolean } = {}): void {
  if (options.replace) window.history.replaceState(null, '', path);
  else window.history.pushState(null, '', path);
  window.dispatchEvent(new Event(CHANGED));
}

/** The token of a sign-in link: `#token=...`. Null when the fragment carries none. */
export function linkTokenFrom(hash: string): string | null {
  const token = new URLSearchParams(hash.replace(/^#/, '')).get('token');
  return token ? token : null;
}

interface LinkProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'href'> {
  to: string;
}

/** A link to a page of this interface. Opens in a new tab as any link does. */
export function Link({ to, onClick, children, ...rest }: LinkProps) {
  function follow(event: MouseEvent<HTMLAnchorElement>) {
    onClick?.(event);
    // Leave modified clicks to the browser: new tab, new window, download.
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    navigate(to);
  }

  return (
    <a href={to} onClick={follow} {...rest}>
      {children}
    </a>
  );
}
