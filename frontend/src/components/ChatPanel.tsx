import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState, type FormEvent } from "react";
import Markdown from "react-markdown";
import { api, sse } from "../api";
import type { ChatEvent, Pending, Preview, Profile, Suggestions, ToolCall, TurnStats } from "../types";
import PreviewCard from "./PreviewCard";
import ToolTrace from "./ToolTrace";
import { speak, useVoiceInput } from "./useVoice";

type Item =
  | { kind: "user"; text: string }
  | { kind: "assistant"; text: string }
  | { kind: "tools"; calls: ToolCall[]; stats?: TurnStats }
  | { kind: "preview"; preview: Preview }
  | { kind: "status"; text: string }
  | { kind: "error"; text: string };

export interface ChatHandle {
  send: (text: string) => void;
  addStatus: (text: string) => void;
}

const threadKey = (userId: number) => `twiggy_thread_${userId}`;
const newThreadId = () => `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

const ChatPanel = forwardRef<ChatHandle, { profile: Profile; onDataChange: () => void }>(function ChatPanel(
  { profile, onDataChange },
  ref,
) {
  const [threadId, setThreadId] = useState(() => {
    const saved = localStorage.getItem(threadKey(profile.id));
    if (saved) return saved;
    const id = newThreadId();
    localStorage.setItem(threadKey(profile.id), id);
    return id;
  });
  const [items, setItems] = useState<Item[]>([]);
  const [pending, setPending] = useState<Pending | null>(null);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [voiceReplies, setVoiceReplies] = useState(false);
  const [suggestions, setSuggestions] = useState<Suggestions | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const busyRef = useRef(false);

  useEffect(() => {
    api<{ messages: { role: string; content: string }[]; pending: Pending | null }>(
      `/api/chat/history?thread_id=${threadId}`,
    )
      .then((h) => {
        setItems(h.messages.map((m) => ({ kind: m.role === "user" ? "user" : "assistant", text: m.content })));
        setPending(h.pending);
      })
      .catch(() => setItems([]));
  }, [threadId]);

  useEffect(() => {
    api<Suggestions>("/api/suggestions").then(setSuggestions).catch(() => setSuggestions(null));
  }, [profile]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [items, pending]);

  const send = useCallback(
    async (text: string, action?: { type: "confirm" | "decline"; confirmation_id: string }) => {
      const message = text.trim();
      if (!message || busyRef.current) return;
      busyRef.current = true;
      setBusy(true);
      setPending(null);
      setInput("");
      setItems((prev) => [...prev, { kind: "user", text: message }]);

      let streaming = false; // whether the last item is the model's still-growing reply
      let skipText = false; // the preview card replaces its own text version
      let spoken = "";
      const handle = (raw: unknown) => {
        const event = raw as ChatEvent;
        if (event.type === "token") {
          spoken += event.content;
          const append = streaming;
          streaming = true;
          setItems((prev) => {
            const last = prev.at(-1);
            return append && last?.kind === "assistant"
              ? [...prev.slice(0, -1), { ...last, text: last.text + event.content }]
              : [...prev, { kind: "assistant", text: event.content }];
          });
          return;
        }
        streaming = false;
        if (event.type === "text") {
          spoken += ` ${event.content}`;
          if (skipText) skipText = false;
          else setItems((prev) => [...prev, { kind: "assistant", text: event.content }]);
        } else if (event.type === "tool_start") {
          const call = { id: event.id, name: event.name, args: event.args };
          setItems((prev) => {
            const last = prev.at(-1);
            return last?.kind === "tools"
              ? [...prev.slice(0, -1), { ...last, calls: [...last.calls, call] }]
              : [...prev, { kind: "tools", calls: [call] }];
          });
        } else if (event.type === "tool_end") {
          setItems((prev) =>
            prev.map((item) =>
              item.kind === "tools"
                ? {
                    ...item,
                    calls: item.calls.map((c) =>
                      c.id === event.id && c.ok === undefined ? { ...c, ok: event.ok, summary: event.summary } : c,
                    ),
                  }
                : item,
            ),
          );
        } else if (event.type === "preview") {
          skipText = true;
          setItems((prev) => [...prev, { kind: "preview", preview: event.preview }]);
        } else if (event.type === "cart" || event.type === "order") {
          onDataChange();
        } else if (event.type === "error") {
          setItems((prev) => [...prev, { kind: "error", text: event.message }]);
        } else if (event.type === "done") {
          setPending(event.pending);
          setItems((prev) => {
            const index = prev.map((i) => i.kind).lastIndexOf("tools");
            const lastUser = prev.map((i) => i.kind).lastIndexOf("user");
            return index > lastUser
              ? prev.map((item, i) => (i === index ? { ...(item as Item & { kind: "tools" }), stats: event.stats } : item))
              : prev;
          });
          onDataChange();
        }
      };

      try {
        await sse("/api/chat", handle, { body: { message, thread_id: threadId, action } });
        if (voiceReplies && spoken) speak(spoken);
      } catch (err) {
        setItems((prev) => [...prev, { kind: "error", text: (err as Error).message }]);
      } finally {
        busyRef.current = false;
        setBusy(false);
      }
    },
    [threadId, voiceReplies, onDataChange],
  );

  useImperativeHandle(
    ref,
    () => ({
      send: (text) => void send(text),
      addStatus: (text) => {
        setItems((prev) => [...prev, { kind: "status", text }]);
        if (voiceReplies) speak(text);
      },
    }),
    [send, voiceReplies],
  );

  const voice = useVoiceInput(
    useCallback((text: string) => void send(text), [send]),
    setInput,
  );

  function submit(event: FormEvent) {
    event.preventDefault();
    void send(input);
  }

  function newChat() {
    const id = newThreadId();
    localStorage.setItem(threadKey(profile.id), id);
    setItems([]);
    setPending(null);
    setThreadId(id);
  }

  return (
    <section className="flex h-[75vh] shrink-0 flex-col rounded-xl border border-stone-200 bg-white lg:h-auto lg:min-h-0 lg:flex-1 lg:shrink">
      <div className="flex items-center justify-between border-b border-stone-200 px-4 py-2">
        <div className="text-sm text-stone-500">
          {suggestions && (
            <>
              Good time for <b>{suggestions.meal}</b>
              {suggestions.weather && ` · ${Math.round(suggestions.weather.temperature_c)}°C, ${suggestions.weather.condition}`}
            </>
          )}
        </div>
        <div className="flex gap-2">
          <button
            className="btn-ghost py-1"
            aria-pressed={voiceReplies}
            onClick={() => {
              window.speechSynthesis?.cancel();
              setVoiceReplies(!voiceReplies);
            }}
          >
            {voiceReplies ? "🔊 Voice on" : "🔈 Voice off"}
          </button>
          <button className="btn-ghost py-1" onClick={newChat} disabled={busy}>
            New chat
          </button>
        </div>
      </div>

      <div className="flex-1 space-y-3 overflow-auto p-4" aria-live="polite">
        {items.length === 0 && (
          <div className="mt-8 text-center text-stone-500">
            <div className="text-4xl">🧞</div>
            <p className="mt-2 font-medium text-stone-700">Hi {profile.name.split(" ")[0]}, what are you craving?</p>
            <p className="text-sm">Try “something spicy under ₹300 in 30 minutes, no peanuts”.</p>
          </div>
        )}
        {items.map((item, i) => {
          if (item.kind === "user")
            return (
              <div key={i} className="ml-auto w-fit max-w-[80%] rounded-2xl rounded-br-sm bg-brand-500 px-4 py-2 text-white">
                {item.text}
              </div>
            );
          if (item.kind === "assistant")
            return (
              <div key={i} className="markdown w-fit max-w-[85%] rounded-2xl rounded-bl-sm bg-stone-100 px-4 py-2">
                <Markdown>{item.text}</Markdown>
              </div>
            );
          if (item.kind === "tools") return <ToolTrace key={i} calls={item.calls} stats={item.stats} />;
          if (item.kind === "preview") return <PreviewCard key={i} preview={item.preview} />;
          if (item.kind === "status")
            return (
              <div key={i} className="mx-auto w-fit rounded-full bg-emerald-50 px-4 py-1 text-sm text-emerald-800">
                🛵 {item.text}
              </div>
            );
          return (
            <div key={i} className="w-fit rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
              {item.text}
            </div>
          );
        })}
        {busy && <div className="animate-pulse text-sm text-stone-400">Genie is thinking…</div>}
        {pending && !busy && (
          <div className="flex flex-wrap gap-2">
            <button
              className="btn-primary"
              onClick={() => send("Yes, place the order", { type: "confirm", confirmation_id: pending.confirmation_id })}
            >
              {pending.stage === "awaiting_high_value" ? "Yes, I'm sure" : "Yes, place order"} · ₹{pending.total}
            </button>
            <button
              className="btn-ghost"
              onClick={() => send("No, don't place it", { type: "decline", confirmation_id: pending.confirmation_id })}
            >
              Not yet
            </button>
          </div>
        )}
        <div ref={bottom} />
      </div>

      <div className="border-t border-stone-200 p-3">
        {suggestions && items.length === 0 && (
          <div className="mb-2 flex flex-wrap gap-2">
            {suggestions.chips.map((chip) => (
              <button key={chip} className="btn-ghost rounded-full py-1 text-xs" onClick={() => send(chip)}>
                {chip}
              </button>
            ))}
          </div>
        )}
        <form onSubmit={submit} className="flex gap-2">
          {voice.supported && (
            <button
              type="button"
              className={`btn-ghost ${voice.listening ? "animate-pulse border-red-400 text-red-600" : ""}`}
              onClick={voice.toggle}
              aria-label={voice.listening ? "Stop listening" : "Speak your order"}
            >
              🎤
            </button>
          )}
          <input
            className="input"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Type in English or Hinglish…"
            aria-label="Message Genie"
          />
          <button className="btn-primary" disabled={busy || !input.trim()}>
            Send
          </button>
        </form>
      </div>
    </section>
  );
});

export default ChatPanel;
