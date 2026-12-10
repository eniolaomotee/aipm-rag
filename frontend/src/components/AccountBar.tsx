import type { User } from '../api/types';
import { Link } from '../router';

export interface NavItem {
  to: string;
  label: string;
}

interface AccountBarProps {
  /** Null for a backend without sign-in: nobody is named and there is nothing to sign out of. */
  user: User | null;
  items: NavItem[];
  current: string;
  onSignOut: () => void;
}

/** The way between pages, and who is signed in. */
export function AccountBar({ user, items, current, onSignOut }: AccountBarProps) {
  return (
    <div className="account">
      {items.length > 1 && (
        <nav aria-label="Pages">
          <ul className="account__nav">
            {items.map((item) => (
              <li key={item.to}>
                <Link to={item.to} className="account__link" aria-current={item.to === current ? 'page' : undefined}>
                  {item.label}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      )}

      {user && (
        <div className="account__who">
          <span className="account__email">
            <span className="visually-hidden">Signed in as </span>
            {user.email}
            {user.role === 'admin' && <span className="account__role"> · admin</span>}
          </span>
          <button type="button" className="button button--quiet button--small" onClick={onSignOut}>
            Sign out
          </button>
        </div>
      )}
    </div>
  );
}
