import type { Metadata } from "next";
import Link from "next/link";
import { BrandLockup } from "@/components/brand/logo";
import { PricingSection } from "@/components/blocks/pricing-section";
import { pageMetadata } from "@/lib/page-metadata";
import { WaitlistForm } from "@/components/blocks/waitlist-form";

export const metadata: Metadata = pageMetadata({
  path: "/pricing",
  title: "Pricing and free 14-day demo | Apex4Traders",
  description:
    "Demo accounts are free. The paid plan's price is the one the server " +
    "publishes. Live purchase is not open in this release.",
});

/**
 * The price, on its own URL.
 *
 * The landing page links here. A visitor who opens /pricing directly — from
 * an advertisement, a receipt, or a shared link — used to get the platform's
 * 404. The section is the same one the landing page renders: it reads
 * billing/offer and does not state a price of its own.
 */
export default function PricingPage() {
  return (
    <main className="mkt">
      <div className="mkt-wrap">
        <nav className="mkt-nav">
          <Link href="/" prefetch={false} aria-label="Apex4Traders home"><BrandLockup size={24} /></Link>
          <span className="mkt-nav-mid">
            <Link href="/#product" prefetch={false}>Product</Link>
            <Link href="/#features" prefetch={false}>Features</Link>
            <Link href="/pricing" aria-current="page">Pricing</Link>
            <Link href="/#resources" prefetch={false}>Resources</Link>
          </span>
          <span className="mkt-nav-links">
            <a className="mkt-navlink" href="/login">Log in</a>
            <a className="mkt-btn" href="/signup">Get started</a>
          </span>
        </nav>

        <section className="mkt-section">
          <h1 className="sr-only">Pricing</h1>
          <PricingSection />
        </section>

        <section className="mkt-section" id="waitlist" aria-labelledby="waitlist-title">
          <h2 id="waitlist-title" className="text-2xl font-semibold tracking-tight">
            Live trading is coming. Be told first.
          </h2>
          <p className="mt-2 mb-4 text-sm text-muted-foreground">
            Demo accounts are the only thing you can use today. Leave your
            email and we will write to you once, when early access opens.
          </p>
          <WaitlistForm source="pricing" />
        </section>

        <footer className="mkt-foot">
          <span>© Apex4Traders</span>
          <span>
            <Link href="/terms">Terms</Link> · <Link href="/refunds">Refunds</Link> ·{" "}
            <Link href="/tax">Tax</Link> · <Link href="/privacy">Privacy</Link> ·{" "}
            <Link href="/" prefetch={false}>Home</Link>
          </span>
        </footer>
      </div>
    </main>
  );
}
