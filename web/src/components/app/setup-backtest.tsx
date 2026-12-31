"use client";

import { useState } from "react";
import { api, type ApiResult } from "@/lib/api";
import { ErrorNotice } from "@/components/app/state";
import { BacktestResultCard, type BacktestResult } from "@/components/app/backtest-result";

export type BacktestSetup = {
  symbols: string[]; timeframe: string; strategy?: string; sourceRuleId?: string;
  stopLossPips: number; takeProfitPips: number;
};

/** The chosen setup on past prices, before Start. Asked for, never automatic:
 *  it spends a broker read, and it is not a step anyone has to pass. */
export function SetupBacktest({ setup }: { setup: BacktestSetup }) {
  const key = JSON.stringify(setup);
  const [ran, setRan] = useState<{ key: string; result: ApiResult<BacktestResult> } | null>(null);
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    setRan({ key, result: await api<BacktestResult>("backtest", { method: "POST", body: { setup, slippagePips: 0.5 } }) });
    setBusy(false);
  }
  // A result for other choices is not this setup's result.
  const result = ran?.key === key ? ran.result : null;
  return (
    <section aria-label="Backtest this setup">
      <p>See where this setup would have traded on recent prices.</p>
      <button type="button" className="btn btn-ghost" onClick={() => void run()} disabled={busy}>
        {busy ? "Running…" : result ? "Run again" : "Test on past prices"}
      </button>
      {result ? <p className="notice" role="note">Backtest results are hypothetical and do not predict future performance.</p> : null}
      {result && !result.ok ? <ErrorNotice error={result} /> : null}
      {result?.ok ? <BacktestResultCard result={result.data} /> : null}
    </section>
  );
}
