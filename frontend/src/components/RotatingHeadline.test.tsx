import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HEADLINE_HOLD_MS, RotatingHeadline } from './RotatingHeadline';

const LINES = ['First line here.', 'Second line here.', 'Third line here.'];

function showing(container: HTMLElement): string {
  return container.querySelector('.headline__line.is-on')?.textContent?.trim() ?? '';
}

function lessMotion(matches: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches, media: query, addEventListener() {}, removeEventListener() {} }));
}

describe('the rotating headline', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    lessMotion(false);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('shows each headline in turn and starts again after the last', () => {
    const onTurn = vi.fn();
    const { container } = render(<RotatingHeadline lines={LINES} onTurn={onTurn} />);
    expect(showing(container)).toBe('First line here.');

    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS));
    expect(showing(container)).toBe('Second line here.');
    expect(onTurn).toHaveBeenLastCalledWith(1);

    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS * 2));
    expect(showing(container)).toBe('First line here.');
    expect(onTurn).toHaveBeenLastCalledWith(0);
  });

  it('reads out the first headline once and hides the moving copies from screen readers', () => {
    const { container } = render(<RotatingHeadline lines={LINES} />);
    expect(screen.getByText('First line here.')).toHaveClass('visually-hidden');
    for (const line of container.querySelectorAll('.headline__line')) {
      expect(line).toHaveAttribute('aria-hidden', 'true');
    }
  });

  it('holds still for someone who asked for less motion', () => {
    lessMotion(true);
    const { container } = render(<RotatingHeadline lines={LINES} />);
    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS * 3));
    expect(showing(container)).toBe('First line here.');
  });

  it('waits while the tab is in the background', () => {
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    const { container } = render(<RotatingHeadline lines={LINES} />);
    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS * 2));
    expect(showing(container)).toBe('First line here.');
    hidden.mockRestore();
  });
});
