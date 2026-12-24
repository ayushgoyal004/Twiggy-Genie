import { useState, type FormEvent } from "react";
import { api, auth } from "../api";
import ProfileFields, { type ProfileValues } from "../components/ProfileFields";
import type { Meta, Profile } from "../types";

export default function AuthPage({ meta, onSignedIn }: { meta: Meta; onSignedIn: (p: Profile) => void }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fields, setFields] = useState<ProfileValues>({
    name: "",
    diet: "veg",
    allergens: [],
    city: meta.cities[0],
    budget: 500,
    address_line: "",
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const body = mode === "login" ? { email, password } : { email, password, ...fields };
      const result = await api<{ token: string; user: Profile }>(`/api/auth/${mode}`, { body });
      auth.set(result.token);
      onSignedIn(result.user);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-full items-center justify-center p-4">
      <form onSubmit={submit} className="card grid w-full max-w-md gap-3 p-6">
        <div>
          <h1 className="text-2xl font-bold text-brand-600">🧞 Twiggy Genie</h1>
          <p className="text-sm text-stone-500">
            {mode === "login" ? "Log in to order by chatting." : "Create your account and food profile."}
          </p>
        </div>
        <label className="grid gap-1 text-sm">
          Email
          <input className="input" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label className="grid gap-1 text-sm">
          Password
          <input
            className="input"
            type="password"
            required
            minLength={mode === "signup" ? 8 : 1}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {mode === "signup" && <ProfileFields meta={meta} value={fields} onChange={setFields} />}
        {error && <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
        <button className="btn-primary" disabled={busy}>
          {mode === "login" ? "Log in" : "Sign up"}
        </button>
        <button
          type="button"
          className="cursor-pointer text-sm text-brand-700 hover:underline"
          onClick={() => {
            setMode(mode === "login" ? "signup" : "login");
            setError("");
          }}
        >
          {mode === "login" ? "New to Twiggy? Sign up" : "Already have an account? Log in"}
        </button>
      </form>
    </div>
  );
}
