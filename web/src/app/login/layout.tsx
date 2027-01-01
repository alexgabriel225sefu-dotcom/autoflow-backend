import type { Metadata } from "next";
import { pageMetadata } from "@/lib/page-metadata";

// The page is a client component, so its metadata lives here.
export const metadata: Metadata = pageMetadata({
  path: "/login",
  title: "Log in to Apex4Traders",
  description: "Log in to your Apex4Traders account to open your rules, positions and journal.",
});

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
