import type { Meta } from "../types";

export interface ProfileValues {
  name: string;
  diet: string;
  allergens: string[];
  city: string;
  budget: number;
  address_line: string;
}

export const dietLabel: Record<string, string> = {
  nonveg: "Non-veg",
  eggetarian: "Eggetarian",
  veg: "Vegetarian",
  jain: "Jain",
};

export const allergenLabel = (a: string) => a.replace("_", " ");

export function AllergenPicker({
  options,
  value,
  onChange,
}: {
  options: string[];
  value: string[];
  onChange: (next: string[]) => void;
}) {
  return (
    <div className="flex flex-wrap gap-2">
      {options.map((a) => {
        const on = value.includes(a);
        return (
          <button
            type="button"
            key={a}
            aria-pressed={on}
            onClick={() => onChange(on ? value.filter((x) => x !== a) : [...value, a])}
            className={`cursor-pointer rounded-full border px-3 py-1 text-xs capitalize ${
              on ? "border-red-400 bg-red-50 text-red-700" : "border-stone-300 bg-white text-stone-600"
            }`}
          >
            {on ? "✕ " : ""}
            {allergenLabel(a)}
          </button>
        );
      })}
    </div>
  );
}

export default function ProfileFields({
  meta,
  value,
  onChange,
}: {
  meta: Meta;
  value: ProfileValues;
  onChange: (next: ProfileValues) => void;
}) {
  const set = <K extends keyof ProfileValues>(key: K, v: ProfileValues[K]) => onChange({ ...value, [key]: v });
  return (
    <div className="grid gap-3">
      <label className="grid gap-1 text-sm">
        Name
        <input className="input" required value={value.name} onChange={(e) => set("name", e.target.value)} />
      </label>
      <div className="grid grid-cols-3 gap-3">
        <label className="grid gap-1 text-sm">
          Diet
          <select className="input" value={value.diet} onChange={(e) => set("diet", e.target.value)}>
            {meta.diets.map((d) => (
              <option key={d} value={d}>
                {dietLabel[d] ?? d}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          City
          <select className="input" value={value.city} onChange={(e) => set("city", e.target.value)}>
            {meta.cities.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          Budget (₹)
          <input
            className="input"
            type="number"
            min={1}
            required
            value={value.budget}
            onChange={(e) => set("budget", Number(e.target.value))}
          />
        </label>
      </div>
      <label className="grid gap-1 text-sm">
        Delivery address
        <input
          className="input"
          required
          minLength={3}
          value={value.address_line}
          onChange={(e) => set("address_line", e.target.value)}
          placeholder="Flat, street, area"
        />
      </label>
      <div className="grid gap-1 text-sm">
        Allergens (Genie will never add these)
        <AllergenPicker options={meta.allergens} value={value.allergens} onChange={(v) => set("allergens", v)} />
      </div>
    </div>
  );
}
