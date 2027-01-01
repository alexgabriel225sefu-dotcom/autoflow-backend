import type { Article } from "./types";

export const UNKNOWN_IS_NOT_NO: Article = {
  slug: "unknown-is-never-a-no",
  title: "Unknown is never a no",
  description:
    "What happens when a price or an average cannot be read? Treating missing data as false can cause a trade. Apex4Traders keeps unknown as its own answer.",
  summary:
    "When a condition cannot be worked out, Apex4Traders does not call it false. It has a third answer: unknown. If that unknown could change the outcome, the entry is not taken, and the reason names what was missing. This matters most for rules that contain \"not\", where a false answer in place of missing data would become a reason to trade.",
  published: "2026-12-31",
  updated: "2026-12-31",
  readingMinutes: 4,
  keywords: ["missing market data", "trading rule evaluation", "insufficient data trading", "how Apex4Traders works"],
  sections: [
    {
      heading: "Two different sentences",
      paragraphs: [
        "\"RSI is not below 30\" is an answer. \"I could not work out the RSI\" is not. On a screen that shows only a red cross, the two look the same.",
        "We keep them apart, all the way from the calculation to the sentence you read.",
      ],
    },
    {
      heading: "When data is missing",
      paragraphs: ["It is ordinary, and it does not mean that something is broken. A few examples:"],
      bullets: [
        "A 200-period average needs 200 closed bars. A new chart may have fewer.",
        "A band or an average can be undefined on one particular bar.",
        "The broker connection drops, and the latest bars do not arrive.",
      ],
    },
    {
      heading: "Why false is the wrong guess",
      paragraphs: [
        "Take a rule that says: buy when price is not above the 200 EMA. If missing data counted as false, \"above the 200 EMA\" would be false, and \"not above\" would be true.",
        "The rule would then trade because it knew nothing. So a condition that cannot be worked out stops the calculation instead of returning false.",
      ],
      table: {
        caption: "What each answer leads to",
        head: ["Condition", "What you read", "Entry"],
        rows: [
          ["Passed", "The condition and its value", "Possible, if the others pass too"],
          ["Not passed", "The condition and its value", "Not taken"],
          ["Unknown", "What was missing", "Not taken, unless any one condition is enough and another passed"],
        ],
      },
    },
    {
      heading: "The same data, the same decision",
      paragraphs: [
        "The step that decides is a fixed calculation. It gets your rule and one snapshot of the market, and nothing else. The same rule and the same snapshot always give the same decision.",
        "That is what makes a decision possible to explain afterwards.",
      ],
    },
    {
      heading: "What this does not do",
      paragraphs: [
        "It does not make a rule better, and it does not repair a data feed. It can also mean a setup you would have taken is skipped, because one value could not be read.",
        "We think a skipped trade with a reason is easier to live with than a trade nobody can explain.",
      ],
    },
  ],
  faq: [
    {
      question: "Does unknown mean the platform has a problem?",
      answer: "Not always. A new chart may not have enough bars for a long average yet. The reason tells you what was missing.",
    },
    {
      question: "Will the rule try again?",
      answer: "Yes. While automation is running, the rule is checked again on the next closed bar of its timeframe.",
    },
    {
      question: "Where can I see the reason?",
      answer: "A preview shows each condition with its result, and shows when a value could not be worked out.",
    },
  ],
  related: ["why-did-my-rule-not-open-a-trade", "preview-vs-run-what-each-does", "why-our-ai-does-not-write-your-rule"],
};
