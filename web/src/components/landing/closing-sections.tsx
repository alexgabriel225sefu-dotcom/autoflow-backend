import Link from "next/link";
import type { ReactNode } from "react";
import { articlePath } from "@/content/articles";
import { supportMailto } from "@/lib/support";
import { CTA } from "./hero";

export function ForBrokers() {
  return (
    <section className="ld-wrap" id="brokers" aria-labelledby="brokers-title">
      <div className="ld-white-label" data-reveal>
        <div>
          <h2 id="brokers-title">For brokers: your brand on it.</h2>
          <p className="ld-lead">
            We are building a white-label version for brokers. It is not available yet. Tell us what your clients need.
          </p>
          <a className="ld-btn" href={supportMailto("White label for brokers") ?? "/faq"}>Talk to us</a>
        </div>
        <ul>
          <li><strong>Your logo and colours</strong>In development</li>
          <li><strong>Client activity dashboard</strong>In development</li>
          <li><strong>More languages</strong>Planned</li>
        </ul>
      </div>
    </section>
  );
}

export function BlogTeaser() {
  return (
    <section className="ld-wrap" id="resources" aria-labelledby="blog-title">
      <h2 id="blog-title" data-reveal>We explain how it is built.</h2>
      <div className="ld-posts">
        <Link className="ld-post ld-post-big" data-reveal prefetch={false} href={articlePath("why-our-ai-does-not-write-your-rule")}>
          <span className="ld-cover ld-cover-quote" aria-hidden="true">
            <span>Buy EURUSD on the 1h chart when <b>RSI is below 30</b> and price is above the 200 EMA.</span>
          </span>
          <span className="ld-post-text">
            <small>Technology, 5 min read</small>
            <strong>Why our AI is not allowed to write your rule</strong>
            <span>It can only point at words you typed. Here is how that works, and what happens when it gets it wrong.</span>
          </span>
        </Link>
        <div className="ld-post-column">
          <Link className="ld-post" data-reveal prefetch={false} href={articlePath("unknown-is-never-a-no")}>
            <span className="ld-cover ld-cover-checks" aria-hidden="true">
              <span>RSI below 30<i>Passed</i></span>
              <span>Above 200 EMA<i>Not enough data</i></span>
            </span>
            <span className="ld-post-text">
              <small>Technology, 4 min read</small>
              <strong>Unknown is never a no</strong>
            </span>
          </Link>
          <Link className="ld-post" data-reveal prefetch={false} href={articlePath("one-command-one-time-inside-apexbridge")}>
            <span className="ld-cover ld-cover-commands" aria-hidden="true">
              <span>BUY EURUSD, account 5012, expires in 90 s</span>
              <span>BUY EURUSD, same command again</span>
            </span>
            <span className="ld-post-text">
              <small>Technology, 6 min read</small>
              <strong>One command, one time: inside ApexBridge</strong>
            </span>
          </Link>
        </div>
      </div>
      <Link className="ld-btn ld-btn-ghost ld-more" href="/guide">Read the blog</Link>
    </section>
  );
}

/** `waitlist` is the form; it stays folded until somebody asks for it. */
export function Plans({ waitlist }: { waitlist: ReactNode }) {
  return (
    <section className="ld-wrap" id="pricing" aria-labelledby="pricing-title">
      <h2 id="pricing-title" data-reveal>Free demo now. Live trading next.</h2>
      <div className="ld-plans">
        <article className="ld-plan-demo" data-reveal>
          <h3>Demo</h3>
          <p className="ld-price">Free</p>
          <p>14 days on a practice account. Build rules, test them, run automation and read the journal. No card needed.</p>
          <a className="ld-btn" href="/signup">{CTA}</a>
        </article>
        <article id="waitlist" data-reveal>
          <h3>Live trading</h3>
          <p className="ld-price ld-price-small">Not open yet</p>
          <p>Leave your email and we write to you once, when early access opens. No payment is taken.</p>
          <details className="ld-waitlist">
            <summary className="ld-btn ld-btn-ghost">Join the waitlist</summary>
            {waitlist}
          </details>
        </article>
      </div>
    </section>
  );
}

const FAQS = [
  ["Do I need a broker account?", "Yes. You connect your own cTrader account, or a MetaTrader 5 demo account through ApexBridge."],
  ["What happens if data is unavailable?", "The screen says when a read is unavailable and names the next step. It does not fill in a guess."],
  ["Can I write my own rules?", "Yes. Describe the rule in plain words or combine named conditions, then read it back before you test it."],
] as const;

/** The first answer states the limit of this release. The page itself passes it in. */
export function Questions({ realOrders }: { realOrders: string }) {
  const faqs = [["Does it place real orders?", realOrders], ...FAQS];
  return (
    <section className="ld-wrap ld-faq" id="faq" aria-labelledby="faq-title">
      <h2 id="faq-title" data-reveal>Questions, answered plainly.</h2>
      <div>
        {faqs.map(([question, answer], i) => (
          <details key={question} open={i === 0} data-reveal>
            <summary>{question}</summary>
            <p>{answer}</p>
          </details>
        ))}
      </div>
    </section>
  );
}

export function LastCall() {
  return (
    <div className="ld-last">
      <h2 data-reveal>Write your first rule.</h2>
      <a className="ld-btn" href="/signup">{CTA}</a>
    </div>
  );
}

export function LandingFooter() {
  return (
    <footer className="ld-wrap ld-foot">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src="/apex4traders-logo-light.png" alt="Apex4Traders" width={1116} height={152} />
      <div>
        <nav aria-label="Footer">
          <a href="#product">Platform</a>
          <Link href="/guide">Blog</Link>
          <a href="/pricing">Pricing</a>
          <a href="/faq">FAQ</a>
          <a href="/terms">Terms</a>
          <a href="/privacy">Privacy</a>
          <a href="/refunds">Refunds</a>
          <a href="https://anpc.ro" target="_blank" rel="noopener noreferrer">ANPC</a>
        </nav>
        <p>
          Risk warning. Leveraged trading carries a high risk of loss. Past results do not guarantee future results.
          Backtests are hypothetical. Apex4Traders runs rules you configure and is not financial advice. cTrader and
          MetaTrader 5 are trademarks of their owners. No affiliation or endorsement is implied.
        </p>
      </div>
    </footer>
  );
}
