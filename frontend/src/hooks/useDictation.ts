import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Speaking instead of typing, with the browser's own speech recognition
 * (the Web Speech API). Nothing goes to this app's server: the browser sends
 * the audio to its vendor's speech service and hands back text. The text only
 * ever fills a field; sending it stays the person's own step.
 */

interface SpeechAlternative {
  transcript: string;
}
interface SpeechResult {
  isFinal: boolean;
  0: SpeechAlternative;
}
interface SpeechResultEvent {
  results: ArrayLike<SpeechResult>;
}
interface SpeechErrorEvent {
  error: string;
}
interface Recognition {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: SpeechResultEvent) => void) | null;
  onerror: ((event: SpeechErrorEvent) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type RecognitionClass = new () => Recognition;

function recognitionClass(): RecognitionClass | null {
  if (typeof window === 'undefined') return null;
  const scope = window as unknown as {
    SpeechRecognition?: RecognitionClass;
    webkitSpeechRecognition?: RecognitionClass;
  };
  return scope.SpeechRecognition ?? scope.webkitSpeechRecognition ?? null;
}

/** Whether this browser can turn speech into text at all (Firefox cannot). */
export function dictationSupported(): boolean {
  return recognitionClass() !== null;
}

const PROBLEMS: Record<string, string> = {
  'not-allowed': 'The microphone is blocked for this site. Allow it in the browser’s settings, then try again.',
  'service-not-allowed':
    'The microphone is blocked for this site. Allow it in the browser’s settings, then try again.',
  'audio-capture': 'No microphone was found.',
  'no-speech': 'Nothing was heard. Try again, a little closer to the microphone.',
  network: 'The browser’s speech service could not be reached. Type instead, or try again.',
  'language-not-supported': 'The browser cannot transcribe this language.',
};

/** What was already in the field, then what was said, with one space between. */
export function joinSpoken(before: string, spoken: string): string {
  const said = spoken.replace(/\s+/g, ' ').trim();
  if (said === '') return before;
  if (before.trim() === '') return said;
  return /\s$/.test(before) ? before + said : `${before} ${said}`;
}

interface Dictation {
  supported: boolean;
  listening: boolean;
  /** Why listening stopped without being asked to, in words for the page. */
  problem: string | null;
  /** Start listening; what is heard is added after `before`. */
  start: (before: string) => void;
  stop: () => void;
}

export function useDictation(onText: (text: string) => void): Dictation {
  const [supported] = useState(dictationSupported);
  const [listening, setListening] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const running = useRef<Recognition | null>(null);
  const deliver = useRef(onText);
  deliver.current = onText;

  const stop = useCallback(() => {
    running.current?.stop();
  }, []);

  const start = useCallback((before: string) => {
    const Class = recognitionClass();
    if (!Class || running.current) return;

    const recognition = new Class();
    recognition.lang = navigator.language || 'en-GB';
    recognition.continuous = true;
    recognition.interimResults = true;

    recognition.onresult = (event) => {
      // Not this session's any more: a late result must not rewrite the field.
      if (running.current !== recognition) return;
      let spoken = '';
      for (let at = 0; at < event.results.length; at += 1) {
        spoken += event.results[at]?.[0]?.transcript ?? '';
      }
      deliver.current(joinSpoken(before, spoken));
    };
    recognition.onerror = (event) => {
      if (running.current !== recognition) return;
      // "aborted" is this page stopping it; there is nothing to say.
      if (event.error !== 'aborted') {
        setProblem(PROBLEMS[event.error] ?? 'Speech could not be transcribed. Type instead, or try again.');
      }
    };
    recognition.onend = () => {
      if (running.current !== recognition) return;
      running.current = null;
      setListening(false);
    };

    setProblem(null);
    running.current = recognition;
    try {
      recognition.start();
      setListening(true);
    } catch {
      running.current = null;
      setProblem('Speech could not be started. Type instead, or try again.');
    }
  }, []);

  // A page that goes away stops listening, and hears nothing further.
  useEffect(
    () => () => {
      const recognition = running.current;
      running.current = null;
      recognition?.abort();
    },
    [],
  );

  return { supported, listening, problem, start, stop };
}
