"use client";

/**
 * Choosing an instrument by its picture instead of typing its name.
 *
 * The chips are what the platform trades (`SYMBOLS` in the Trade page's model;
 * a test keeps the two lists equal) plus whatever the caller already knows,
 * such as the instruments of the chosen rule. Nothing is read from the broker
 * for them. The text field stays, because a broker may use another name.
 */
import { InstrumentArt, describeInstrument } from "./instrument-art";

export const COMMON_INSTRUMENTS: readonly string[] = [
  "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD", "NZDUSD", "XAUUSD", "XAGUSD",
];

export function parseInstruments(text: string): string[] {
  return text.split(",").map((s) => s.trim()).filter(Boolean);
}

/** The list with one instrument added, or taken out when it is already there. */
export function toggleInstrument(text: string, symbol: string): string {
  const list = parseInstruments(text);
  const same = (s: string) => s.toUpperCase() === symbol.toUpperCase();
  return (list.some(same) ? list.filter((s) => !same(s)) : [...list, symbol]).join(", ");
}

/** A picture only for a name that is known, so half a word shows none. */
function KnownArt({ symbol }: { symbol: string }) {
  return symbol && describeInstrument(symbol).kind !== "other" ? <InstrumentArt symbol={symbol} /> : null;
}

/** A native select with the picture of its choice beside it. */
export function InstrumentSelect({ symbol, children }: { symbol: string; children: React.ReactNode }) {
  return <span className="ins-pick"><KnownArt symbol={symbol} />{children}</span>;
}

export function InstrumentField({ label, hint, value, onChange, extra = [], multiple = false, clearable = false, placeholder }: {
  label: string;
  hint?: string;
  value: string;
  onChange: (value: string) => void;
  /** Instruments to offer first, such as the chosen rule's own. */
  extra?: readonly string[];
  /** The value is a comma-separated list and each chip adds or removes one. */
  multiple?: boolean;
  /** Pressing the chosen chip again empties the field (for a filter). */
  clearable?: boolean;
  placeholder?: string;
}) {
  const offered = Array.from(new Set([...extra, ...COMMON_INSTRUMENTS].map((s) => s.toUpperCase())));
  const chosen = (multiple ? parseInstruments(value) : [value.trim()]).map((s) => s.toUpperCase());
  const press = (symbol: string) => {
    if (multiple) onChange(toggleInstrument(value, symbol));
    else onChange(clearable && chosen.includes(symbol) ? "" : symbol);
  };
  return (
    <div className="field ins-field">
      <label className="field">
        <span>{label}{hint ? <> <span className="hint">{hint}</span></> : null}</span>
        <span className="ins-pick">
          {multiple ? null : <KnownArt symbol={value.trim()} />}
          <input value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
        </span>
      </label>
      <div className="chips chips-symbols" role="group" aria-label={`Choose: ${label}`}>
        {offered.map((symbol) => (
          <button key={symbol} type="button" className="chip" aria-pressed={chosen.includes(symbol)}
                  onClick={() => press(symbol)}>
            <InstrumentArt symbol={symbol} />{symbol}
          </button>
        ))}
      </div>
    </div>
  );
}
