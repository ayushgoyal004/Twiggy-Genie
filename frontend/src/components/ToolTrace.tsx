import { useState } from "react";
import type { ToolCall, TurnStats } from "../types";

const label: Record<string, string> = {
  search_restaurants: "Searching restaurants",
  get_menu: "Reading the menu",
  add_to_cart: "Updating your cart",
  view_cart: "Checking your cart",
  preview_order: "Preparing the preview",
  place_order: "Placing the order",
  track_order: "Tracking your order",
  cancel_order: "Cancelling the order",
};

function describe(args: Record<string, unknown>) {
  return Object.entries(args)
    .filter(([, v]) => v !== null && v !== undefined && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => `${k}=${k === "confirmation_id" ? "…" : Array.isArray(v) ? v.join("|") : String(v)}`)
    .join(", ");
}

export default function ToolTrace({ calls, stats }: { calls: ToolCall[]; stats?: TurnStats }) {
  const [open, setOpen] = useState(false);
  const running = calls.find((c) => c.ok === undefined);
  return (
    <div className="text-xs text-stone-500">
      <button className="cursor-pointer hover:text-stone-800" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? "▾" : "▸"}{" "}
        {running ? (
          <span className="animate-pulse">{label[running.name] ?? running.name}…</span>
        ) : (
          <>
            {calls.length} tool call{calls.length === 1 ? "" : "s"}
            {stats && ` · ${stats.latency_s}s · $${stats.cost_usd.toFixed(5)}`}
          </>
        )}
      </button>
      {open && (
        <ol className="mt-1 grid gap-1 border-l-2 border-stone-200 pl-3">
          {calls.map((call) => (
            <li key={call.id}>
              <span className={call.ok === false ? "text-red-600" : call.ok ? "text-emerald-600" : ""}>
                {call.ok === false ? "✕" : call.ok ? "✓" : "…"}
              </span>{" "}
              <code className="font-semibold text-stone-700">{call.name}</code>
              <span className="break-all">({describe(call.args)})</span>
              {call.summary && <div className="pl-4">→ {call.summary}</div>}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
