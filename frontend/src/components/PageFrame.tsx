import type { ReactNode } from 'react';
import { Mark } from './Mark';

interface PageFrameProps {
  /** Shown in the side panel: the way between pages, recent conversations, and who is signed in. */
  account?: ReactNode;
  children: ReactNode;
}

/** What every page shares: the side panel, and the note at the foot. */
export function PageFrame({ account, children }: PageFrameProps) {
  return (
    <div className="page">
      <header className="masthead">
        <div className="masthead__brand">
          <Mark />
          <h1 className="masthead__title">PM Assistant</h1>
          <p className="masthead__sub">Project-management answers from approved documents, with sources</p>
        </div>
        {account}
      </header>

      <div className="page__body">
        {children}

        <footer className="colophon">
          <p>
            Answers are written by a language model from approved documents only. Read the sources before relying on an
            answer.
          </p>
        </footer>
      </div>
    </div>
  );
}
