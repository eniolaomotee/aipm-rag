import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Composer } from './components/Composer';
import { joinSpoken } from './hooks/useDictation';

/** A stand-in for the browser's speech recognition, driven by the test. */
class FakeRecognition {
  static made: FakeRecognition[] = [];
  lang = '';
  continuous = false;
  interimResults = false;
  onresult: ((event: unknown) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onend: (() => void) | null = null;
  started = false;
  constructor() {
    FakeRecognition.made.push(this);
  }
  start() {
    this.started = true;
  }
  stop() {
    this.started = false;
    this.onend?.();
  }
  abort() {
    this.started = false;
    this.onend?.();
  }
  hear(...parts: string[]) {
    this.onresult?.({ results: parts.map((transcript) => ({ isFinal: true, 0: { transcript } })) });
  }
  fail(error: string) {
    this.onerror?.({ error });
    this.onend?.();
  }
}

function withSpeech() {
  FakeRecognition.made = [];
  vi.stubGlobal('webkitSpeechRecognition', FakeRecognition);
}

function latest(): FakeRecognition {
  const one = FakeRecognition.made.at(-1);
  if (!one) throw new Error('nothing is listening');
  return one;
}

function Box({ onAsk = () => {}, busy = false, start = '' }: { onAsk?: (q: string) => void; busy?: boolean; start?: string }) {
  const [value, setValue] = useState(start);
  return <Composer value={value} onChange={setValue} onAsk={onAsk} busy={busy} />;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('speaking a question', () => {
  it('offers no microphone where the browser cannot transcribe', () => {
    render(<Box />);
    expect(screen.queryByRole('button', { name: /speak your question/i })).not.toBeInTheDocument();
  });

  it('puts what was said in the box and does not ask', async () => {
    withSpeech();
    const onAsk = vi.fn();
    const user = userEvent.setup();
    render(<Box onAsk={onAsk} />);

    await user.click(screen.getByRole('button', { name: 'Speak your question' }));
    expect(latest().started).toBe(true);
    expect(latest().continuous).toBe(true);
    expect(screen.getByRole('status')).toHaveTextContent(/nothing is sent until you press Ask/i);

    act(() => latest().hear('what is a ', 'project charter'));
    expect(screen.getByLabelText('Your question')).toHaveValue('what is a project charter');

    await user.click(screen.getByRole('button', { name: 'Stop listening' }));
    expect(screen.getByRole('button', { name: 'Speak your question' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(onAsk).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Ask' }));
    expect(onAsk).toHaveBeenCalledWith('what is a project charter');
  });

  it('adds speech after what was already typed', async () => {
    withSpeech();
    const user = userEvent.setup();
    render(<Box start="Explain" />);

    await user.click(screen.getByRole('button', { name: 'Speak your question' }));
    act(() => latest().hear(' the critical path '));
    expect(screen.getByLabelText('Your question')).toHaveValue('Explain the critical path');
  });

  it('stops listening when the person types, and keeps their typing', async () => {
    withSpeech();
    const user = userEvent.setup();
    render(<Box />);

    await user.click(screen.getByRole('button', { name: 'Speak your question' }));
    const heard = latest();
    act(() => heard.hear('what is scope'));
    await user.type(screen.getByLabelText('Your question'), ' creep');

    expect(heard.started).toBe(false);
    act(() => heard.hear('something said late'));
    expect(screen.getByLabelText('Your question')).toHaveValue('what is scope creep');
  });

  it('says why when the microphone is blocked', async () => {
    withSpeech();
    const user = userEvent.setup();
    render(<Box />);

    await user.click(screen.getByRole('button', { name: 'Speak your question' }));
    act(() => latest().fail('not-allowed'));

    expect(screen.getByRole('alert')).toHaveTextContent(/microphone is blocked/i);
    expect(screen.getByRole('button', { name: 'Speak your question' })).toBeInTheDocument();
  });

  it('cannot be started while an answer is being written', () => {
    withSpeech();
    render(<Box busy />);
    expect(screen.getByRole('button', { name: 'Speak your question' })).toBeDisabled();
  });

  it('stops listening when the page goes away', async () => {
    withSpeech();
    const user = userEvent.setup();
    const { unmount } = render(<Box />);

    await user.click(screen.getByRole('button', { name: 'Speak your question' }));
    const heard = latest();
    unmount();
    expect(heard.started).toBe(false);
  });
});

describe('joinSpoken', () => {
  it('joins with one space and tidies what was heard', () => {
    expect(joinSpoken('', '  hello   there ')).toBe('hello there');
    expect(joinSpoken('Hi', 'there')).toBe('Hi there');
    expect(joinSpoken('Hi ', 'there')).toBe('Hi there');
    expect(joinSpoken('Hi', '   ')).toBe('Hi');
  });
});
