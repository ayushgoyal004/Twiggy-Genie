import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { AllergenPicker, dietLabel } from "../components/ProfileFields";
import type { Meta } from "../types";

interface GroupView {
  host_name: string;
  city: string;
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: { dish_id: string; name: string; quantity: number; line_total: number; added_by: string | null }[];
  total: number;
}

interface GroupMenu {
  restaurants: { restaurant_id: string; name: string; cuisine: string; rating: number }[];
  dishes: { dish_id: string; name: string; price: number; spice_level: number; veg_type: string }[];
}

export default function GroupPage({ meta }: { meta: Meta | null }) {
  const { code = "" } = useParams();
  const storageKey = `twiggy_group_${code}`;
  const [token, setToken] = useState(() => localStorage.getItem(storageKey) ?? "");
  const [group, setGroup] = useState<GroupView | null>(null);
  const [menu, setMenu] = useState<GroupMenu | null>(null);
  const [restaurantId, setRestaurantId] = useState("");
  const [name, setName] = useState("");
  const [diet, setDiet] = useState("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");

  const headers = { "X-Participant-Token": token };

  const refresh = useCallback(() => {
    api<GroupView>(`/api/group/${code}`)
      .then(setGroup)
      .catch((e) => setError(e.message));
  }, [code]);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 4000);
    return () => clearInterval(timer);
  }, [refresh]);

  const activeRestaurant = group?.restaurant_id ?? restaurantId;
  useEffect(() => {
    if (!token) return;
    const query = activeRestaurant ? `?restaurant_id=${activeRestaurant}` : "";
    api<GroupMenu>(`/api/group/${code}/menu${query}`, { headers: { "X-Participant-Token": token } })
      .then(setMenu)
      .catch((e) => setError(e.message));
  }, [code, token, activeRestaurant]);

  async function join(event: FormEvent) {
    event.preventDefault();
    try {
      const result = await api<{ participant_token: string }>(`/api/group/${code}/join`, {
        body: { name, diet, allergens },
      });
      localStorage.setItem(storageKey, result.participant_token);
      setToken(result.participant_token);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function add(dishId: string, quantity: number, mode: "add" | "set" = "add") {
    try {
      setGroup(await api<GroupView>(`/api/group/${code}/items`, { headers, body: { dish_id: dishId, quantity, mode } }));
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <div className="mx-auto max-w-2xl space-y-4 p-4">
      <h1 className="text-xl font-bold text-brand-600">🧞 Group order{group ? ` with ${group.host_name}` : ""}</h1>
      {error && <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}

      {!token && meta && (
        <form onSubmit={join} className="card grid gap-3">
          <p className="text-sm text-stone-600">Tell us how you eat, so we only show dishes that are safe for you.</p>
          <input className="input" required maxLength={40} placeholder="Your name" value={name} onChange={(e) => setName(e.target.value)} />
          <select className="input" value={diet} onChange={(e) => setDiet(e.target.value)} aria-label="Diet">
            {meta.diets.map((d) => (
              <option key={d} value={d}>
                {dietLabel[d]}
              </option>
            ))}
          </select>
          <AllergenPicker options={meta.allergens} value={allergens} onChange={setAllergens} />
          <button className="btn-primary">Join</button>
        </form>
      )}

      {group && (
        <div className="card">
          <h2 className="font-semibold">Shared cart {group.restaurant_name && `· ${group.restaurant_name}`}</h2>
          {group.items.length === 0 ? (
            <p className="text-sm text-stone-400">Nothing yet.</p>
          ) : (
            <ul className="text-sm">
              {group.items.map((i) => (
                <li key={`${i.dish_id}-${i.added_by}`} className="flex justify-between py-1">
                  <span>
                    {i.quantity} × {i.name} <span className="text-stone-400">· {i.added_by ?? group.host_name}</span>
                  </span>
                  <span>₹{i.line_total}</span>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-1 flex justify-between font-semibold">
            <span>Total</span>
            <span>₹{group.total}</span>
          </div>
          <p className="mt-1 text-xs text-stone-500">{group.host_name} reviews and places the order.</p>
        </div>
      )}

      {token && menu && (
        <div className="card">
          {!group?.restaurant_id && (
            <select className="input mb-3" value={restaurantId} onChange={(e) => setRestaurantId(e.target.value)} aria-label="Restaurant">
              <option value="">Choose a restaurant…</option>
              {menu.restaurants.map((r) => (
                <option key={r.restaurant_id} value={r.restaurant_id}>
                  {r.name} · {r.cuisine} · ★{r.rating}
                </option>
              ))}
            </select>
          )}
          <input className="input mb-2" placeholder="Filter dishes…" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <ul className="divide-y divide-stone-100 text-sm">
            {menu.dishes
              .filter((d) => d.name.toLowerCase().includes(filter.toLowerCase()))
              .map((d) => (
                <li key={d.dish_id} className="flex items-center justify-between gap-2 py-2">
                  <span>
                    {d.name} <span className="text-xs text-stone-400">{"🌶".repeat(Math.min(d.spice_level, 3))}</span>
                  </span>
                  <span className="flex items-center gap-2 whitespace-nowrap">
                    ₹{d.price}
                    <button className="btn-primary px-2 py-1" onClick={() => add(d.dish_id, 1)}>
                      Add
                    </button>
                  </span>
                </li>
              ))}
          </ul>
        </div>
      )}
    </div>
  );
}
