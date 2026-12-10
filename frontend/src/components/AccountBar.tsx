import type { Conversation, User } from '../api/types';
import { Link } from '../router';
import { Icon, type IconName } from './Icon';

export interface NavItem {
  to: string;
  label: string;
  icon?: IconName;
}

interface AccountBarProps {
  /** Null for a backend without sign-in: nobody is named and there is nothing to sign out of. */
  user: User | null;
  items: NavItem[];
  current: string;
  onSignOut: () => void;
  /** Leave the conversation on the Ask page and begin another. */
  onNew?: () => void;
  /** The user's most recently used stored conversations, newest first. */
  recent?: Conversation[];
  /** The stored conversation open on the Ask page. */
  openId?: string | null;
  onOpenRecent?: (conversation: Conversation) => void;
}

/** The side panel: the way between pages, recent conversations, and who is signed in. */
export function AccountBar({ user, items, current, onSignOut, onNew, recent = [], openId, onOpenRecent }: AccountBarProps) {
  const titled = recent.filter((conversation) => conversation.title?.trim());

  return (
    <div className="account">
      {onNew && (
        <button type="button" className="account__new" onClick={onNew}>
          <Icon name="plus" />
          New conversation
        </button>
      )}

      {items.length > 1 && (
        <nav aria-label="Pages">
          <ul className="account__nav">
            {items.map((item) => (
              <li key={item.to}>
                <Link to={item.to} className="account__link" aria-current={item.to === current ? 'page' : undefined}>
                  {item.icon && <Icon name={item.icon} />}
                  {item.label}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      )}

      {onOpenRecent && titled.length > 0 && (
        <nav className="account__recent" aria-label="Recent conversations">
          <p className="account__heading">Recent</p>
          <ul>
            {titled.map((conversation) => (
              <li key={conversation.id}>
                <button
                  type="button"
                  className="account__conversation"
                  aria-current={conversation.id === openId ? 'true' : undefined}
                  aria-label={`Recent: ${conversation.title}`}
                  title={conversation.title ?? undefined}
                  onClick={() => onOpenRecent(conversation)}
                >
                  {conversation.title}
                </button>
              </li>
            ))}
          </ul>
        </nav>
      )}

      {user && (
        <div className="account__who">
          <span className="account__avatar" aria-hidden="true">
            {user.email.charAt(0).toUpperCase()}
          </span>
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
