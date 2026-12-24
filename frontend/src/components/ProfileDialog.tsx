import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Meta, Profile } from "../types";
import ProfileFields, { type ProfileValues } from "./ProfileFields";

export default function ProfileDialog({
  profile,
  meta,
  onSaved,
  onClose,
}: {
  profile: Profile;
  meta: Meta;
  onSaved: (p: Profile) => void;
  onClose: () => void;
}) {
  const [fields, setFields] = useState<ProfileValues>({
    name: profile.name,
    diet: profile.diet,
    allergens: profile.allergens,
    city: profile.city,
    budget: profile.budget,
    address_line: profile.address_line,
  });
  const [error, setError] = useState("");
  const [mcpToken, setMcpToken] = useState("");

  async function save(event: FormEvent) {
    event.preventDefault();
    try {
      onSaved(await api<Profile>("/api/profile", { method: "PUT", body: fields }));
      onClose();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const config = JSON.stringify(
    { mcpServers: { twiggy: { url: `${location.origin.replace(":5173", ":8000")}/mcp`, headers: { Authorization: `Bearer ${mcpToken}` } } } },
    null,
    2,
  );

  return (
    <div className="fixed inset-0 z-20 grid place-items-center overflow-auto bg-black/40 p-4" onClick={onClose}>
      <div className="card w-full max-w-lg" onClick={(e) => e.stopPropagation()}>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-lg font-semibold">Your profile</h2>
          <button className="btn-ghost" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
        <form onSubmit={save} className="grid gap-3">
          <ProfileFields meta={meta} value={fields} onChange={setFields} />
          {error && <p className="text-sm text-red-700">{error}</p>}
          <button className="btn-primary">Save profile</button>
        </form>
        <div className="mt-4 border-t border-stone-200 pt-4">
          <h3 className="text-sm font-semibold">Use Twiggy from Claude, Cursor or MCP Inspector</h3>
          {mcpToken ? (
            <>
              <p className="mt-1 text-xs text-stone-500">Shown once. Add this to your MCP client.</p>
              <pre className="mt-2 overflow-auto rounded-lg bg-stone-900 p-3 text-xs text-stone-100">{config}</pre>
              <button className="btn-ghost mt-2" onClick={() => navigator.clipboard.writeText(config)}>
                Copy
              </button>
            </>
          ) : (
            <button
              className="btn-ghost mt-2"
              onClick={async () => setMcpToken((await api<{ token: string }>("/api/auth/mcp-token", { method: "POST" })).token)}
            >
              Create MCP token
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
