import { useCallback, useEffect, useRef, useState } from "react";
import { api, sse } from "../api";
import type { Order } from "../types";

const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
export const statusLabel: Record<string, string> = {
  PLACED: "Placed",
  ACCEPTED: "Accepted by the restaurant",
  PREPARING: "Being prepared",
  OUT_FOR_DELIVERY: "Out for delivery",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

export default function OrdersPanel({ version, onStatus }: { version: number; onStatus: (text: string) => void }) {
  const [orders, setOrders] = useState<Order[]>([]);
  const statusHandler = useRef(onStatus);
  statusHandler.current = onStatus;

  const refresh = useCallback(() => {
    api<Order[]>("/api/orders").then(setOrders).catch(() => undefined);
  }, []);

  useEffect(refresh, [refresh, version]);

  // Live tracking: the server pushes each status change; reconnect if the stream drops.
  useEffect(() => {
    const abort = new AbortController();
    let lastId = "";
    (async () => {
      while (!abort.signal.aborted) {
        try {
          await sse(
            "/api/orders/events",
            (data) => {
              const event = data as { id: number; order_id: string; status: string };
              lastId = String(event.id);
              if (event.status !== "PLACED") {
                statusHandler.current(`Order ${event.order_id}: ${statusLabel[event.status] ?? event.status}`);
              }
              refresh();
            },
            { signal: abort.signal, headers: lastId ? { "Last-Event-ID": lastId } : {} },
          );
        } catch {
          // fall through to the retry delay
        }
        await new Promise((r) => setTimeout(r, 3000));
      }
    })();
    return () => abort.abort();
  }, [refresh]);

  if (!orders.length) return null;
  return (
    <div className="card">
      <h2 className="font-semibold">📦 Your orders</h2>
      <ul className="mt-2 grid gap-3">
        {orders.slice(0, 4).map((order) => {
          const step = STEPS.indexOf(order.status);
          return (
            <li key={order.order_id} className="text-sm">
              <div className="flex justify-between gap-2">
                <span className="font-medium">{order.restaurant_name}</span>
                <span>₹{order.total}</span>
              </div>
              <div className="text-xs text-stone-500">
                {order.items.map((i) => `${i.quantity}× ${i.name}`).join(", ")}
              </div>
              <div className="mt-1 flex gap-1" aria-label={statusLabel[order.status]}>
                {STEPS.map((s, i) => (
                  <span key={s} className={`h-1.5 flex-1 rounded ${i <= step ? "bg-emerald-500" : "bg-stone-200"}`} />
                ))}
              </div>
              <div className="mt-1 flex items-center justify-between text-xs">
                <span className={order.status === "CANCELLED" ? "text-red-600" : "text-emerald-700"}>
                  {statusLabel[order.status]}
                  {order.eta_remaining_minutes > 0 && ` · ~${order.eta_remaining_minutes} min`}
                </span>
                {order.can_cancel && (
                  <button
                    className="cursor-pointer text-red-600 hover:underline"
                    onClick={async () => {
                      await api(`/api/orders/${order.order_id}/cancel`, { method: "POST" }).catch(() => undefined);
                      refresh();
                    }}
                  >
                    Cancel
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
