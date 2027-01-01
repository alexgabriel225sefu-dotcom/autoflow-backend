import type { Article } from "./types";

export const ONE_COMMAND: Article = {
  slug: "one-command-one-time-inside-apexbridge",
  title: "One command, one time: inside ApexBridge",
  description:
    "How ApexBridge handles an order on a MetaTrader 5 demo account: each command names its account, expires after 90 seconds and is not run twice.",
  summary:
    "ApexBridge is the small program that runs inside your MetaTrader 5 and carries out demo orders. Each command it receives has its own number, the login and server it is meant for, and an expiry 90 seconds later. ApexBridge refuses a command for another account, a late command and any command it has already handled, even after MetaTrader restarts.",
  published: "2026-12-31",
  updated: "2026-12-31",
  readingMinutes: 6,
  keywords: ["ApexBridge", "MetaTrader 5 expert advisor", "duplicate order protection", "how Apex4Traders works"],
  sections: [
    {
      heading: "Why a bridge",
      paragraphs: [
        "cTrader lets you connect an account on its own website. MetaTrader 5 works in another way, so we use a small program that you attach to one chart: ApexBridge.",
        "It asks our server if there is something to do. When your rule wants a demo trade, the answer contains a command.",
      ],
    },
    {
      heading: "The real problem is the network",
      paragraphs: [
        "Imagine that a command arrives, the order is placed, and then the connection drops before our server hears about it. The server only knows that it got no answer.",
        "If it sends the command again, a careless program would open a second position. If it never sends it again, a command that was really lost stays lost.",
        "So a command may be sent more than once, and ApexBridge makes sure it is not carried out more than once.",
      ],
    },
    {
      heading: "What a command carries",
      paragraphs: ["Three things travel with every order:"],
      table: {
        caption: "The parts of a command that keep it safe",
        head: ["Part", "What it prevents"],
        rows: [
          ["Its own number", "Running the same command twice"],
          ["Login and server", "Reaching a different account"],
          ["An expiry, 90 seconds later", "Acting on an old decision"],
        ],
      },
    },
    {
      heading: "What ApexBridge checks",
      paragraphs: ["Before it does anything, it goes through the list:"],
      steps: [
        "Has this number been handled already? Then it is not run again.",
        "Is the time past the expiry? Then it answers that the command expired.",
        "Is this a demo account, with the same login on the same server? If not, it refuses.",
      ],
    },
    {
      heading: "After a restart",
      paragraphs: [
        "A list kept only in memory would be empty after MetaTrader restarts, and that is exactly when a repeated command is likely. So ApexBridge also saves the numbers it has handled on your computer.",
      ],
    },
    {
      heading: "What it cannot do",
      paragraphs: [
        "MetaTrader 5 has to be open and connected for ApexBridge to work. If it is closed, new commands wait and then expire.",
        "It works on demo accounts only in this release. It does not make a rule profitable, and prices can move between the decision and the order.",
      ],
    },
  ],
  faq: [
    {
      question: "Can ApexBridge place a live order?",
      answer: "No. In this release it carries out commands only when MetaTrader 5 reports a demo account.",
    },
    {
      question: "Why 90 seconds?",
      answer: "It is long enough for a short connection problem and short enough that an old decision is not carried out much later.",
    },
    {
      question: "Do I need ApexBridge for cTrader?",
      answer: "No. A cTrader account connects directly. You approve it on cTrader's own page.",
    },
  ],
  related: ["connect-ctrader-safely", "risk-guard-explained", "unknown-is-never-a-no"],
};
