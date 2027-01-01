import type { Metadata } from "next";
import { BlogShell } from "@/components/marketing/blog-shell";
import { GuideHub as Hub } from "@/components/marketing/guide-hub";
import { JsonLd } from "@/components/marketing/json-ld";
import { breadcrumbLd, guideHubLd } from "@/lib/json-ld";

const TITLE = "Blog: how Apex4Traders works, trading rules, risk and demo testing";
const DESCRIPTION =
  "How Apex4Traders is built, in plain words, and guides to rules-based trading: connecting cTrader safely, indicators as conditions, risk per trade, demo testing and journals.";

export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/guide" },
  openGraph: { type: "website", url: "/guide", siteName: "Apex4Traders", title: TITLE, description: DESCRIPTION },
};

export default function GuideHub() {
  return (
    <BlogShell>
      <JsonLd data={guideHubLd()} />
      <JsonLd data={breadcrumbLd([{ name: "Home", path: "/" }, { name: "Blog", path: "/guide" }])} />
      <Hub />
    </BlogShell>
  );
}
