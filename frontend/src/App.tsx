import { useEffect, useState } from "react";
import { Route, Routes } from "react-router-dom";
import { api, auth } from "./api";
import AuthPage from "./pages/AuthPage";
import GroupPage from "./pages/GroupPage";
import HomePage from "./pages/HomePage";
import type { Meta, Profile } from "./types";

export default function App() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api<Meta>("/api/meta").then(setMeta).catch(() => setMeta(null));
    if (!auth.token()) {
      setLoading(false);
      return;
    }
    api<Profile>("/api/auth/me")
      .then(setProfile)
      .catch(() => auth.clear())
      .finally(() => setLoading(false));
  }, []);

  function signOut() {
    auth.clear();
    setProfile(null);
  }

  return (
    <Routes>
      <Route path="/group/:code" element={<GroupPage meta={meta} />} />
      <Route
        path="*"
        element={
          loading || !meta ? (
            <div className="grid h-full place-items-center text-stone-500">Loading Twiggy…</div>
          ) : profile ? (
            <HomePage profile={profile} meta={meta} onProfile={setProfile} onSignOut={signOut} />
          ) : (
            <AuthPage meta={meta} onSignedIn={setProfile} />
          )
        }
      />
    </Routes>
  );
}
