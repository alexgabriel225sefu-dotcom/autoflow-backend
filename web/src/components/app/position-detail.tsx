"use client";
import { useEffect, useRef, useState } from "react";
import { api, type ApiResult, type ClosePositionRead, type Position } from "@/lib/api";
import { ErrorNotice } from "./state";
import { Num, Side } from "./table";

/**
 * One open position, and the only place a position is closed from.
 *
 * WHAT IS GUARANTEED HERE
 *
 * - A close is by POSITION ID, in the path of the demo-only close route. Never
 *   by symbol: two positions on one instrument are two positions, and a close
 *   by symbol would take whichever the broker found first.
 * - The close button exists only for a DEMO account, on EITHER broker —
 *   cTrader or MT5 (the server dispatches by the active broker; see
 *   apex/platform/position_close.py). For anything else (a live account, or
 *   no demo account at all) the page says so and sends nothing.
 * - Nothing is sent on the first click. Confirmation is in the page, not in a
 *   native dialog: a dialog is invisible to automated checks and easy to dismiss
 *   by reflex on a phone, and a dismissed one used to leave the button looking
 *   dead.
 * - The result is the server's: its status, verbatim, and its sentence. FILLED
 *   and ALREADY_CLOSED mean the position is closed; PARTIAL means the remainder
 *   is still open; QUEUED (MT5 only — there is no synchronous close RPC, only
 *   an EA sync cycle) means pending, not closed, until a later read confirms it.
 */
/** How long to wait for a close; the server allows the broker longer than a read. */
export const CLOSE_TIMEOUT_MS = 90_000;
const NOT_AVAILABLE = "Closing from here is only available for a demo account.";

type Stage = "idle" | "confirm" | "sending";

export function PositionDetail({
  position, accountId, mode, stillOpen, onBack, onClosed,
}: {
  position: Position;
  accountId: number | string | undefined;
  mode: string | undefined;
  /** False once the latest read no longer lists this position. */
  stillOpen: boolean;
  onBack: () => void;
  /** Called after a close request was answered, so the caller can re-read. */
  onClosed: () => void;
}) {
  const [stage, setStage] = useState<Stage>("idle");
  const [result, setResult] = useState<ApiResult<ClosePositionRead> | null>(null);
  const head = useRef<HTMLHeadingElement>(null);

  // Opening the detail brings it into view and moves focus to it. It sits above
  // the table, but on a phone the table is tall enough that a card that
  // appeared off-screen looked like a button that did nothing.
  useEffect(() => {
    head.current?.focus();
    head.current?.scrollIntoView?.({ block: "start" });
  }, [position.positionId]);

  const id = String(position.positionId);
  const canClose = mode === "demo" && accountId !== undefined && stillOpen;

  async function close() {
    setStage("sending");
    const r = await api<ClosePositionRead>(
      `accounts/${encodeURIComponent(String(accountId))}/positions/${encodeURIComponent(id)}/close`,
      {
        method: "POST",
        // A close waits on the broker (a reconcile, then the close), which can
        // legitimately outlast a read. If it still times out the position may
        // have closed: say that, not "check your connection".
        timeoutMs: CLOSE_TIMEOUT_MS,
        timeoutMessage: "No answer yet — the close may still complete. Check Positions before trying again.",
      },
    );
    setResult(r);
    setStage("idle");
    onClosed();
  }

  const status = result?.ok ? result.data.close?.status : undefined;
  const sentence = result?.ok ? (result.data.close?.sentence ?? result.data.sentence) : undefined;
  const isClosed = status === "FILLED" || status === "ALREADY_CLOSED";
  const isPending = status === "QUEUED";

  return (
    <section className="card" aria-label={`Position ${id}`}>
      <div className="card-head">
        <h2 ref={head} tabIndex={-1}>{position.symbol} · Position {id}</h2>
        <button className="btn btn-ghost btn-sm" onClick={onBack}>Back</button>
      </div>

      <p className="sub">
        <Side side={position.side} /> · <Num value={position.units} /> units · Entry <Num value={position.entryPrice} />
        {" · "}Stop <Num value={position.stopLoss} />{" · "}Target <Num value={position.takeProfit} />
      </p>
      {position.warning ? <p className="notice notice-warn" role="note">{position.warning}</p> : null}

      {!stillOpen && !result ? (
        <p className="sub" role="status">This position is no longer listed as open.</p>
      ) : null}

      {canClose && !isClosed && !isPending ? (
        stage === "idle" ? (
          <button className="btn btn-danger" onClick={() => setStage("confirm")}>Close position</button>
        ) : (
          <div className="btn-row">
            <span className="muted" style={{ fontSize: ".85rem" }}>
              Close {position.side} <Num value={position.units} /> units of {position.symbol} (position {id}) at market now? This cannot be undone.
            </span>
            <button className="btn btn-danger" disabled={stage === "sending"} onClick={() => void close()}>
              {stage === "sending" ? "Closing…" : "Yes, close it"}
            </button>
            <button className="btn btn-ghost" disabled={stage === "sending"} onClick={() => setStage("idle")}>Cancel</button>
          </div>
        )
      ) : null}

      {mode !== "demo" ? <p className="sub" data-close-unavailable>{NOT_AVAILABLE}</p> : null}

      {result?.ok ? (
        <div role="status" data-close-status={status ?? "unknown"} style={{ marginTop: "var(--sp-2)" }}>
          <p><strong>{isPending ? "Pending" : status ?? "Answer received"}</strong>{sentence ? ` — ${sentence}` : ""}</p>
          {status === "PARTIAL" ? (
            <p className="muted">
              Only part of the position was closed
              {result.data.close?.remainingVolume != null ? ` (${result.data.close.remainingVolume} still open)` : ""}.
              The rest is still open at your broker.
            </p>
          ) : null}
          {isPending ? (
            <p className="muted">
              Sent to the EA — it confirms on its next sync. Refresh Positions
              in a moment to see the result.
            </p>
          ) : null}
        </div>
      ) : null}
      {result && !result.ok ? <ErrorNotice error={result} /> : null}
    </section>
  );
}
