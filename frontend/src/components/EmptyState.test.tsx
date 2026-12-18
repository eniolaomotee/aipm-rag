import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HEADLINE_HOLD_MS } from './RotatingHeadline';
import { EmptyState, EXAMPLE_QUESTIONS, TITLE_ENDINGS } from './States';

function showing(container: HTMLElement): string {
  return container.querySelector('.empty__ending.is-on')?.textContent?.trim() ?? '';
}

function lessMotion(matches: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches, media: query, addEventListener() {}, removeEventListener() {} }));
}

describe('the Ask home title', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('changes how it ends every few seconds and starts again after the last', () => {
    vi.useFakeTimers();
    lessMotion(false);
    const { container } = render(<EmptyState onPick={() => {}} />);
    expect(showing(container)).toBe(TITLE_ENDINGS[0]);

    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS));
    expect(showing(container)).toBe(TITLE_ENDINGS[1]);

    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS * (TITLE_ENDINGS.length - 1)));
    expect(showing(container)).toBe(TITLE_ENDINGS[0]);
  });

  it('is one unchanging sentence to a screen reader', () => {
    vi.useFakeTimers();
    lessMotion(false);
    render(<EmptyState onPick={() => {}} />);
    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS));

    expect(screen.getByRole('heading', { name: 'Answers come with their sources' })).toBeInTheDocument();
  });

  it('holds still for someone who asked for less motion', () => {
    vi.useFakeTimers();
    lessMotion(true);
    const { container } = render(<EmptyState onPick={() => {}} />);

    act(() => void vi.advanceTimersByTime(HEADLINE_HOLD_MS * 3));
    expect(showing(container)).toBe(TITLE_ENDINGS[0]);
  });
});

describe('the suggested questions', () => {
  it('are plain buttons, and asking one passes on the question', async () => {
    const onPick = vi.fn();
    render(<EmptyState onPick={onPick} />);

    expect(screen.getAllByRole('button')).toHaveLength(EXAMPLE_QUESTIONS.length);
    await userEvent.click(screen.getByRole('button', { name: EXAMPLE_QUESTIONS[1] }));
    expect(onPick).toHaveBeenCalledWith(EXAMPLE_QUESTIONS[1]);
  });
});
