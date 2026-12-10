import { Mark } from './Mark';
import type { ReactNode } from 'react';

interface PageFrameProps {
  /** Shown at the end of the masthead: who is signed in, and the way between pages. */
  account?: ReactNode;
  children: ReactNode;
}

/** What every page shares: the masthead and the note at the foot. */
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

      {children}

      <footer className="colophon">
        <p>
          Answers are written by a language model from approved documents only. Read the sources before relying on an
          answer.
        </p>
      </footer>
    </div>
  );
}
