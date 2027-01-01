import type { Article } from "./types";

export const AI_DOES_NOT_WRITE: Article = {
  slug: "why-our-ai-does-not-write-your-rule",
  title: "Why our AI is not allowed to write your rule",
  description:
    "You describe a rule in plain words and the form fills in. The AI only points at your words, and fixed code decides what to keep. How it works and where it can fail.",
  summary:
    "In Apex4Traders the AI does not write your trading rule. It points at a part of your sentence and names the field and value those words describe. Fixed code then checks that the field exists, that the quoted words are really in your text, and that every number is one you wrote. A value that fails a check is not used, and you see it listed.",
  published: "2026-12-31",
  updated: "2026-12-31",
  readingMinutes: 5,
  keywords: ["AI trading rule", "trading rule from text", "plain language trading strategy", "how Apex4Traders works"],
  sections: [
    {
      heading: "Pointing, not writing",
      paragraphs: [
        "You type one sentence. A few seconds later there is a rule on the screen. It would be easy to let an AI write that rule. We decided not to.",
        "An AI can write something that sounds right and is wrong. In a chat, that is annoying. In a trading rule, it can cost money.",
        "So our AI has a smaller job. It points at a part of your sentence and says: this field, this value, these exact words. Our own code decides what to keep.",
      ],
    },
    {
      heading: "Three checks",
      paragraphs: [
        "Every value the AI suggests goes through fixed code before it reaches the form. If a value fails, it is not filled in. You see it in a list, so you can set it yourself.",
      ],
      bullets: [
        "The rule builder has this field.",
        "The quoted words are in your text.",
        "Every number is one you wrote.",
      ],
      checks: { passed: "Checked", failLabel: "One check fails", failResult: "The value is not used" },
    },
    {
      heading: "What you did not say",
      paragraphs: [
        "You wrote \"RSI is below 30\" but not the RSI period. The usual period is 14, so that is filled in, under its own heading: \"You did not say, so the usual value is filled in\". You can change it.",
      ],
    },
    {
      heading: "What it never chooses",
      paragraphs: [
        "It never picks who acts on a setup. Signals Only, Approval Required or Full Automation is your choice, and the rule cannot be saved without it.",
        "Nothing is stored and nothing starts when the draft appears.",
      ],
    },
    {
      heading: "What it cannot do",
      paragraphs: [
        "It can miss something you meant, so read the rule before you save it. Your text is sent to our AI provider, so leave out personal details.",
        "And a clear rule is not a profitable rule. Test it on a demo account first.",
      ],
    },
  ],
  faq: [
    {
      question: "Does the AI decide when to trade?",
      answer: "No. It only helps to fill in the form. When a rule runs, fixed code checks your conditions, and the AI is not part of that step.",
    },
    {
      question: "What happens if the AI misreads my sentence?",
      answer: "A value that is not backed by your own words is not used. It can still miss something or match the wrong part, so read the rule back before you save it.",
    },
    {
      question: "Can I build a rule without the AI?",
      answer: "Yes. You can fill in every field yourself, or start from a ready-made strategy and change it.",
    },
  ],
  related: ["what-is-rules-based-trading", "unknown-is-never-a-no", "moving-average-rsi-macd-as-rule-conditions"],
};
