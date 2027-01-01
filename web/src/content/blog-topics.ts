/** The topics a reader can filter the blog by, and which guide belongs where. */
export const TOPICS = [
  ["technology", "Technology"],
  ["start", "Start here"],
  ["rules", "Rules"],
  ["risk", "Risk"],
  ["platforms", "cTrader and MetaTrader 5"],
] as const;

export type Topic = (typeof TOPICS)[number][0];

export interface GuideEntry {
  readonly slug: string;
  /** The first topic is the one shown next to the title. */
  readonly topics: readonly [Topic, ...Topic[]];
}

export const STEP_GUIDE_SLUG = "test-a-rule-on-demo";

/** Every guide on the blog page, in reading order. */
export const GUIDE_ENTRIES: readonly GuideEntry[] = [
  { slug: "what-is-rules-based-trading", topics: ["start", "rules"] },
  { slug: "connect-ctrader-safely", topics: ["start", "platforms"] },
  { slug: STEP_GUIDE_SLUG, topics: ["start", "platforms"] },
  { slug: "moving-average-rsi-macd-as-rule-conditions", topics: ["rules"] },
  { slug: "demo-vs-live-account", topics: ["rules"] },
  { slug: "risk-guard-explained", topics: ["risk"] },
  { slug: "why-did-my-rule-not-open-a-trade", topics: ["risk", "rules"] },
  { slug: "trading-journal-what-to-record", topics: ["start"] },
  { slug: "risk-per-trade-and-stop-distance", topics: ["risk"] },
  { slug: "preview-vs-run-what-each-does", topics: ["rules"] },
  { slug: "what-a-demo-run-shows-and-what-it-does-not", topics: ["rules"] },
  { slug: "questions-to-ask-before-trusting-an-automation-platform", topics: ["start"] },
];

export const topicLabel = (topic: Topic): string => TOPICS.find(([id]) => id === topic)?.[1] ?? "";

/** The title without its second half: "Risk guard explained: limits that..." */
export const shortTitle = (title: string): string => /^[^:?]+\??/.exec(title)?.[0] ?? title;
