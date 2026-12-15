import { Icon } from './Icon';

interface MicButtonProps {
  listening: boolean;
  onStart: () => void;
  onStop: () => void;
  disabled?: boolean;
  /** What speaking fills in, for the button's name: "question", "reply", "description". */
  what: string;
}

/** Starts and stops speaking into a field. Rendered only where the browser can transcribe. */
export function MicButton({ listening, onStart, onStop, disabled = false, what }: MicButtonProps) {
  return (
    <button
      type="button"
      className={listening ? 'mic mic--on' : 'mic'}
      aria-pressed={listening}
      disabled={disabled && !listening}
      title="Speech is turned into text by your browser’s speech service."
      onClick={listening ? onStop : onStart}
    >
      <Icon name={listening ? 'stop' : 'mic'} />
      <span className="mic__label">{listening ? 'Stop listening' : `Speak your ${what}`}</span>
    </button>
  );
}
