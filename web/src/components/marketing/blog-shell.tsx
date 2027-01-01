import type { ReactNode } from "react";
import { LandingFooter, LastCall } from "@/components/landing/closing-sections";
import { SiteHeader } from "@/components/landing/site-header";
import "@/app/landing-hero.css";
import "@/app/landing-sections.css";

/** Header, closing call and footer of the blog: the same ones as the landing page. */
export function BlogShell({ children }: { children: ReactNode }) {
  return (
    <main className="mkt ld">
      <div className="ld-wrap">
        <SiteHeader />
        {children}
      </div>
      <LastCall />
      <LandingFooter />
    </main>
  );
}
