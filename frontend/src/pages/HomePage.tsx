import { useCallback, useRef, useState } from "react";
import CartPanel from "../components/CartPanel";
import ChatPanel, { type ChatHandle } from "../components/ChatPanel";
import OrdersPanel from "../components/OrdersPanel";
import ProfileDialog from "../components/ProfileDialog";
import { allergenLabel, dietLabel } from "../components/ProfileFields";
import type { Meta, Profile } from "../types";

export default function HomePage({
  profile,
  meta,
  onProfile,
  onSignOut,
}: {
  profile: Profile;
  meta: Meta;
  onProfile: (p: Profile) => void;
  onSignOut: () => void;
}) {
  const [version, setVersion] = useState(0);
  const [editing, setEditing] = useState(false);
  const chat = useRef<ChatHandle>(null);
  const refresh = useCallback(() => setVersion((v) => v + 1), []);

  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b border-stone-200 bg-white px-4 py-3">
        <h1 className="text-lg font-bold text-brand-600">🧞 Twiggy Genie</h1>
        <div className="flex flex-wrap gap-1.5 text-xs">
          <span className="rounded-full bg-stone-100 px-2 py-1">📍 {profile.city}</span>
          <span className="rounded-full bg-emerald-50 px-2 py-1 text-emerald-700">{dietLabel[profile.diet]}</span>
          {profile.allergens.map((a) => (
            <span key={a} className="rounded-full bg-red-50 px-2 py-1 text-red-700 capitalize">
              no {allergenLabel(a)}
            </span>
          ))}
          <span className="rounded-full bg-stone-100 px-2 py-1">Budget ₹{profile.budget}</span>
        </div>
        <div className="ml-auto flex gap-2">
          <button className="btn-ghost" onClick={() => setEditing(true)}>
            Profile
          </button>
          <button className="btn-ghost" onClick={onSignOut}>
            Log out
          </button>
        </div>
      </header>

      <main className="flex min-h-0 flex-1 flex-col gap-4 overflow-auto p-4 lg:flex-row lg:overflow-hidden">
        <ChatPanel ref={chat} profile={profile} onDataChange={refresh} />
        <aside className="flex w-full shrink-0 flex-col gap-4 lg:w-96 lg:overflow-auto">
          <CartPanel version={version} onAsk={(text) => chat.current?.send(text)} />
          <OrdersPanel
            version={version}
            onStatus={(text) => {
              chat.current?.addStatus(text);
              refresh();
            }}
          />
        </aside>
      </main>

      {editing && (
        <ProfileDialog
          profile={profile}
          meta={meta}
          onSaved={(p) => {
            onProfile(p);
            refresh();
          }}
          onClose={() => setEditing(false)}
        />
      )}
    </div>
  );
}
