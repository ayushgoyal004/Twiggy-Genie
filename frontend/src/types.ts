export interface Profile {
  id: number;
  email: string | null;
  name: string;
  diet: string;
  allergens: string[];
  city: string;
  budget: number;
  address_line: string;
}

export interface Meta {
  cities: string[];
  diets: string[];
  allergens: string[];
  cuisines: string[];
}

export interface CartLine {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  veg_type: string;
  spice_level: number;
  allergens: string[];
  added_by: string | null;
}

export interface Cart {
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: CartLine[];
  item_count: number;
  total: number;
  eta_minutes: number | null;
  address: string;
  warnings: string[];
}

export interface Preview extends Omit<Cart, "item_count" | "eta_minutes"> {
  confirmation_id: string;
  restaurant_name: string;
  eta_minutes: number;
  requires_high_value_confirmation: boolean;
}

export interface Order {
  order_id: string;
  status: string;
  restaurant_name: string;
  items: { dish_id: string; name: string; quantity: number; unit_price: number }[];
  total: number;
  eta_minutes: number;
  eta_remaining_minutes: number;
  placed_at: string;
  can_cancel: boolean;
}

export interface Pending {
  confirmation_id: string;
  total: number;
  requires_high_value: boolean;
  stage: "awaiting_yes" | "awaiting_high_value";
}

export interface TurnStats {
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_s: number;
}

export interface ToolCall {
  id: string;
  name: string;
  args: Record<string, unknown>;
  ok?: boolean;
  summary?: string;
}

export type ChatEvent =
  | { type: "token"; content: string }
  | { type: "text"; content: string }
  | ({ type: "tool_start" } & ToolCall)
  | { type: "tool_end"; id: string; ok: boolean; summary: string }
  | { type: "preview"; preview: Preview }
  | { type: "cart"; cart: Cart }
  | { type: "order"; order: Order }
  | { type: "done"; pending: Pending | null; stats: TurnStats }
  | { type: "error"; message: string };

export interface Suggestions {
  meal: string;
  weather: { temperature_c: number; condition: string } | null;
  usual: { dish_name: string; restaurant_name: string; quantity: number } | null;
  chips: string[];
}
