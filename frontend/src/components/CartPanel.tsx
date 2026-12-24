import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { Cart } from "../types";

export default function CartPanel({ version, onAsk }: { version: number; onAsk: (text: string) => void }) {
  const [cart, setCart] = useState<Cart | null>(null);
  const [error, setError] = useState("");
  const [shareLink, setShareLink] = useState("");

  const refresh = useCallback(() => {
    api<Cart>("/api/cart").then(setCart).catch((e) => setError(e.message));
  }, []);

  useEffect(refresh, [refresh, version]);

  useEffect(() => {
    api<{ code: string } | null>("/api/group/mine")
      .then((g) => g && setShareLink(`${location.origin}/group/${g.code}`))
      .catch(() => undefined);
  }, []);

  // Friends add to the cart from their own devices, so poll while a group link is active.
  useEffect(() => {
    if (!shareLink) return;
    const timer = setInterval(refresh, 4000);
    return () => clearInterval(timer);
  }, [shareLink, refresh]);

  async function setQuantity(dishId: string, quantity: number) {
    setError("");
    try {
      setCart(await api<Cart>("/api/cart/items", { body: { dish_id: dishId, quantity, mode: "set" } }));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function startGroup() {
    const group = await api<{ code: string }>("/api/group", { method: "POST" });
    const link = `${location.origin}/group/${group.code}`;
    setShareLink(link);
    await navigator.clipboard?.writeText(link).catch(() => undefined);
  }

  return (
    <div className="card">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">🛒 Cart</h2>
        {cart && cart.items.length > 0 && (
          <button
            className="cursor-pointer text-xs text-stone-400 hover:text-red-600"
            onClick={async () => setCart(await api<Cart>("/api/cart", { method: "DELETE" }))}
          >
            Clear
          </button>
        )}
      </div>
      {!cart || cart.items.length === 0 ? (
        <p className="mt-2 text-sm text-stone-400">Your cart is empty.</p>
      ) : (
        <>
          <p className="text-xs text-stone-500">{cart.restaurant_name}</p>
          <ul className="mt-2 divide-y divide-stone-100">
            {cart.items.map((item) => (
              <li key={`${item.dish_id}-${item.added_by}`} className="py-2 text-sm">
                <div className="flex justify-between gap-2">
                  <span>
                    <span className={item.veg_type === "veg" ? "text-emerald-600" : item.veg_type === "egg" ? "text-amber-500" : "text-red-600"}>
                      ●
                    </span>{" "}
                    {item.name}
                  </span>
                  <span className="whitespace-nowrap">₹{item.line_total}</span>
                </div>
                <div className="mt-1 flex items-center gap-2 text-xs text-stone-500">
                  {item.added_by ? (
                    <span>
                      {item.quantity} × · added by {item.added_by}
                    </span>
                  ) : (
                    <>
                      <button className="btn-ghost px-2 py-0" aria-label={`One less ${item.name}`} onClick={() => setQuantity(item.dish_id, item.quantity - 1)}>
                        −
                      </button>
                      <span>{item.quantity}</span>
                      <button className="btn-ghost px-2 py-0" aria-label={`One more ${item.name}`} onClick={() => setQuantity(item.dish_id, item.quantity + 1)}>
                        +
                      </button>
                    </>
                  )}
                  {item.allergens.length > 0 && <span className="ml-auto">{item.allergens.join(", ").replaceAll("_", " ")}</span>}
                </div>
              </li>
            ))}
          </ul>
          <div className="mt-2 flex justify-between font-semibold">
            <span>Total</span>
            <span>₹{cart.total}</span>
          </div>
          {cart.eta_minutes && <div className="text-xs text-stone-500">ETA about {cart.eta_minutes} min</div>}
          {cart.warnings.map((w) => (
            <div key={w} className="mt-2 rounded-lg bg-amber-50 px-2 py-1 text-xs text-amber-800">
              ⚠ {w}
            </div>
          ))}
          <button className="btn-primary mt-3 w-full" onClick={() => onAsk("Show me the preview for my cart")}>
            Review and order
          </button>
        </>
      )}
      {error && <p className="mt-2 text-xs text-red-600">{error}</p>}
      <div className="mt-3 border-t border-stone-100 pt-3">
        {shareLink ? (
          <div className="text-xs">
            <p className="text-stone-500">Group order link (friends add their own items):</p>
            <a className="break-all text-brand-700 underline" href={shareLink} target="_blank" rel="noreferrer">
              {shareLink}
            </a>
          </div>
        ) : (
          <button className="btn-ghost w-full text-xs" onClick={startGroup}>
            👥 Start a group order
          </button>
        )}
      </div>
    </div>
  );
}
