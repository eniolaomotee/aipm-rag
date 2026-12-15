import { useEffect, useState } from 'react';

/** How long each headline stays before the next one takes its place. */
export const HEADLINE_HOLD_MS = 4200;

function wantsLessMotion(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Counts through `count` turns, one every few seconds, and starts again after the last.
 * It stays on the first for anyone who asked for less motion, and waits while the tab is in the background.
 */
export function useRotation(count: number): number {
  const [index, setIndex] = useState(0);

  useEffect(() => {
    if (count < 2 || wantsLessMotion()) return;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      setIndex((current) => (current + 1) % count);
    }, HEADLINE_HOLD_MS);
    return () => window.clearInterval(timer);
  }, [count]);

  return index;
}

type Props = {
  /** The headlines, in turn. The first is the one read out and the one shown when motion is off. */
  lines: readonly string[];
  /** Told which headline is showing, so the page can mark what goes with it. */
  onTurn?: (index: number) => void;
};

/**
 * A headline that changes every few seconds, each new one arriving word by word.
 * Screen readers get the first headline once; the moving copies are hidden from them.
 * It holds still for anyone who asked for less motion, and while the tab is in the background.
 */
export function RotatingHeadline({ lines, onTurn }: Props) {
  const index = useRotation(lines.length);

  useEffect(() => {
    onTurn?.(index);
  }, [index, onTurn]);

  return (
    <p className="gate__headline headline">
      <span className="visually-hidden">{lines[0]}</span>
      {lines.map((line, at) => (
        <span key={line} className={`headline__line${at === index ? ' is-on' : ''}`} aria-hidden="true">
          {line.split(' ').map((word, n) => (
            <span key={n} className="headline__word" style={{ animationDelay: `${n * 70}ms` }}>
              {word}{' '}
            </span>
          ))}
        </span>
      ))}
    </p>
  );
}
