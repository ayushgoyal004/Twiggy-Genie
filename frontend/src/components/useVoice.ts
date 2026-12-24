import { useCallback, useRef, useState } from "react";

// The Web Speech API is not in the standard TypeScript DOM types.
interface Recognition {
  lang: string;
  interimResults: boolean;
  onresult: (event: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void;
  onend: () => void;
  onerror: () => void;
  start: () => void;
  stop: () => void;
}

const Ctor: (new () => Recognition) | undefined =
  (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition;

export function speak(text: string) {
  if (!("speechSynthesis" in window)) return;
  const plain = text.replace(/[*_#`⚠]/g, "").replace(/₹\s?/g, "rupees ").replace(/ORD-[A-F0-9]+/g, "");
  const utterance = new SpeechSynthesisUtterance(plain);
  utterance.lang = "en-IN";
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}

export function useVoiceInput(onTranscript: (text: string) => void, onInterim: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const recognition = useRef<Recognition | null>(null);

  const toggle = useCallback(() => {
    if (!Ctor) return;
    if (listening) {
      recognition.current?.stop();
      return;
    }
    window.speechSynthesis?.cancel();
    const r = new Ctor();
    r.lang = "en-IN"; // handles Indian English and most Hinglish
    r.interimResults = true;
    r.onresult = (event) => {
      const result = event.results[event.results.length - 1];
      const text = result[0].transcript;
      if (result.isFinal) onTranscript(text);
      else onInterim(text);
    };
    r.onend = () => setListening(false);
    r.onerror = () => setListening(false);
    recognition.current = r;
    r.start();
    setListening(true);
  }, [listening, onTranscript, onInterim]);

  return { supported: Boolean(Ctor), listening, toggle };
}
