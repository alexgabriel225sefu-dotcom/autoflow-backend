import type { Metadata } from "next";
import Link from "next/link";
import { ArticleCover } from "@/components/marketing/article-cover";
import styles from "@/components/marketing/article-view.module.css";
import { BlogShell } from "@/components/marketing/blog-shell";
import { GUIDE_STEPS } from "@/content/guide";

const TITLE = "How to test a trading rule on a demo account";
const DESCRIPTION =
  "A step-by-step guide: create an account, connect a cTrader demo account, choose a ready-made strategy, preview a decision, start on demo and read the journal.";

export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/guide/test-a-rule-on-demo" },
  openGraph: {
    type: "article",
    url: "/guide/test-a-rule-on-demo",
    siteName: "Apex4Traders",
    title: TITLE,
    description: DESCRIPTION,
  },
};

export default function TestARuleOnDemoGuide() {
  return (
    <BlogShell>
      <article className={styles.page}>
        <header className={styles.hero}>
          <h1 id="guide-title">Test a rule on a demo account</h1>
          <p className={styles.meta}>Start here. Eight short steps, all on a demo account.</p>
          <div className={styles.cover}><ArticleCover slug="test-a-rule-on-demo" /></div>
        </header>
        <div className={styles.guide}>
          <p className={styles.lead}>From sign-up to your first journal entry.</p>
          <ol className={styles.steps}>
            {GUIDE_STEPS.map(({ title, body }) => (
              <li key={title}>
                <h2>{title}</h2>
                <p>{body}</p>
              </li>
            ))}
          </ol>
          <div className={styles.closing}>
            <p>
              <Link href="/signup">Create your free account</Link>. The demo is free for 14 days; the paid plan&apos;s
              price is on the <Link href="/pricing">pricing page</Link>. Questions first? Read the{" "}
              <Link href="/faq">FAQ</Link>.
            </p>
            <p>
              <strong>Risk warning.</strong>{" "}
              Leveraged trading carries a high risk of loss. A demo result says nothing certain about what a live
              account would do.
            </p>
          </div>
        </div>
      </article>
    </BlogShell>
  );
}
