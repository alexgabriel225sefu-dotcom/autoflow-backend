"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { useRead } from "@/lib/use-api";

type Channel = {
  enabled: boolean;
  available: boolean;
  verified?: boolean;
  unsubscribed?: boolean;
  publicKey?: string;
  subscriptions?: number;
};

type NotificationChannels = {
  status: string;
  channels: { email: Channel; push: Channel };
};

function base64ToBytes(value: string): Uint8Array {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/")
    + "=".repeat((4 - value.length % 4) % 4);
  const raw = window.atob(padded);
  return Uint8Array.from(raw, (char) => char.charCodeAt(0));
}

export function NotificationPreferences() {
  const channels = useRead<NotificationChannels>("notification-channels");
  const result = channels.result;
  const [busy, setBusy] = useState<"email" | "push" | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  async function updateEmail(enabled: boolean) {
    setBusy("email");
    setMessage(null);
    const next = await api<NotificationChannels>("notification-channels/preferences", {
      method: "POST", body: { channel: "email", enabled },
    });
    setBusy(null);
    if (!next.ok) { setMessage(next.message); return; }
    await channels.reload();
  }

  async function updatePush(enabled: boolean) {
    setBusy("push");
    setMessage(null);
    const push = result?.ok ? result.data.channels.push : null;
    if (!enabled) {
      const next = await api<NotificationChannels>("notification-channels/preferences", {
        method: "POST", body: { channel: "push", enabled: false },
      });
      setBusy(null);
      if (!next.ok) { setMessage(next.message); return; }
      await channels.reload();
      return;
    }
    if (!push?.available || !push.publicKey) {
      setBusy(null);
      setMessage("Browser notifications are not configured on this deployment.");
      return;
    }
    try {
      if (!("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) {
        throw new Error("This browser does not support web push.");
      }
      const permission = await Notification.requestPermission();
      if (permission !== "granted") throw new Error("Browser notification permission was not granted.");
      const registration = await navigator.serviceWorker.register("/sw.js");
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: base64ToBytes(push.publicKey) as unknown as BufferSource,
      });
      const next = await api<NotificationChannels>("notification-channels/push-subscription", {
        method: "POST", body: { subscription: subscription.toJSON() },
      });
      if (!next.ok) throw new Error(next.message);
      await channels.reload();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not enable browser notifications.");
    } finally {
      setBusy(null);
    }
  }

  if (!result) return <section className="card"><div className="card-head"><h2>Notifications</h2></div><p className="muted">Loading notification preferences…</p></section>;
  if (!result.ok) return <section className="card"><div className="card-head"><h2>Notifications</h2></div><p role="alert">{result.message}</p><button className="btn btn-ghost" type="button" onClick={() => void channels.reload()}>Try again</button></section>;

  const email = result.data.channels.email;
  const push = result.data.channels.push;
  return (
    <section className="card" aria-labelledby="notification-heading">
      <div className="card-head"><h2 id="notification-heading">Notifications</h2></div>
      <p className="muted">Choose where Apex4Traders may send account and automation alerts.</p>
      <div style={{ display: "grid", gap: ".8rem" }}>
        <ChannelRow
          title="Email"
          detail={email.available ? (email.verified ? "Verified address" : "Verify your email first") : "Email delivery is not configured"}
          checked={email.enabled}
          disabled={busy !== null || !email.available && !email.enabled}
          onChange={(checked) => void updateEmail(checked)}
        />
        <ChannelRow
          title="Browser notifications"
          detail={push.available ? "Permission is requested only when you enable this" : "Web push delivery is not configured"}
          checked={push.enabled}
          disabled={busy !== null || !push.available && !push.enabled}
          onChange={(checked) => void updatePush(checked)}
        />
      </div>
      {message ? <p role="alert" className="notice notice-error" style={{ marginTop: ".8rem" }}>{message}</p> : null}
    </section>
  );
}

function ChannelRow({ title, detail, checked, disabled, onChange }: {
  title: string; detail: string; checked: boolean; disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label style={{ display: "flex", alignItems: "center", gap: ".8rem", justifyContent: "space-between" }}>
      <span><strong>{title}</strong><br /><span className="muted" style={{ fontSize: ".82rem" }}>{detail}</span></span>
      <input type="checkbox" checked={checked} disabled={disabled}
             aria-label={`${title} notifications`} onChange={(event) => onChange(event.target.checked)} />
    </label>
  );
}
