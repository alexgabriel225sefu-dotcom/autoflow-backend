import type { Metadata } from "next";
import { BlogShell } from "@/components/marketing/blog-shell";
import { GuideHub as Hub } from "@/components/marketing/guide-hub";
import { JsonLd } from "@/components/marketing/json-ld";
import { pageMetadata } from "@/lib/page-metadata";
import { breadcrumbLd, guideHubLd } from "@/lib/json-ld";

const TITLE = "Blog: trading rules, risk and demo testing | Apex4Traders";
const DESCRIPTION =
  "How Apex4Traders is built, in plain words, and guides to rules-based trading: safe connections, indicators, risk per trade, demo testing and journals.";

export const metadata: Metadata = pageMetadata({ path: "/guide", title: TITLE, description: DESCRIPTION });

export default function GuideHub() {
  return (
    <BlogShell>
      <JsonLd data={guideHubLd()} />
      <JsonLd data={breadcrumbLd([{ name: "Home", path: "/" }, { name: "Blog", path: "/guide" }])} />
      <Hub />
    </BlogShell>
  );
}
