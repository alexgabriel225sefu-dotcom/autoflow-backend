import Link from "next/link";

export const CTA = "Try free for 14 days";

const SECTIONS = [
  ["product", "Product"], ["how-it-works", "How it works"], ["technology", "Technology"], ["brokers", "Brokers"],
] as const;

/**
 * The header of the landing page and the blog. On the landing page the section
 * links stay on the page; anywhere else they lead back to it.
 */
export function SiteHeader({ onLanding = false }: { onLanding?: boolean }) {
  const section = (id: string, label: string) =>
    onLanding
      ? <a key={id} href={`#${id}`}>{label}</a>
      : <Link key={id} href={`/#${id}`} prefetch={false}>{label}</Link>;
  return (
    <header className="ld-head">
      <Link href="/" prefetch={onLanding ? undefined : false} aria-label="Apex4Traders, home" className="ld-logo">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/apex4traders-logo-light.png" alt="Apex4Traders" width={1116} height={152} />
      </Link>
      <nav aria-label="Sections">
        {SECTIONS.map(([id, label]) => section(id, label))}
        <Link href="/guide">Blog</Link>
        {section("pricing", "Pricing")}
        {section("faq", "FAQ")}
      </nav>
      <div className="ld-head-actions">
        <a href="/login">Log in</a>
        <a className="ld-btn ld-btn-sm" href="/signup">{CTA}</a>
      </div>
    </header>
  );
}
