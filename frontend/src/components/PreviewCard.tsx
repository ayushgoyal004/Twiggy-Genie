import type { Preview } from "../types";

export default function PreviewCard({ preview }: { preview: Preview }) {
  return (
    <div className="card max-w-md border-brand-500/40">
      <div className="text-xs font-semibold tracking-wide text-brand-600 uppercase">Order preview</div>
      <div className="font-semibold">{preview.restaurant_name}</div>
      <ul className="my-2 divide-y divide-stone-100 text-sm">
        {preview.items.map((item) => (
          <li key={`${item.dish_id}-${item.added_by}`} className="flex justify-between gap-3 py-1">
            <span>
              {item.quantity} × {item.name}
              {item.added_by && <span className="text-stone-400"> · {item.added_by}</span>}
            </span>
            <span>₹{item.line_total}</span>
          </li>
        ))}
      </ul>
      <div className="flex justify-between font-semibold">
        <span>Total</span>
        <span>₹{preview.total}</span>
      </div>
      <div className="mt-1 text-xs text-stone-500">
        Arrives in about {preview.eta_minutes} min · {preview.address}
      </div>
      {preview.warnings
        .filter((w) => !w.includes("Ask the user"))
        .map((w) => (
          <div key={w} className="mt-2 rounded-lg bg-amber-50 px-2 py-1 text-xs text-amber-800">
            ⚠ {w}
          </div>
        ))}
      {preview.requires_high_value_confirmation && (
        <div className="mt-2 rounded-lg bg-amber-50 px-2 py-1 text-xs text-amber-800">
          ⚠ Large order (over ₹2,000): you will be asked to confirm twice.
        </div>
      )}
    </div>
  );
}
