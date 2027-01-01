import type { Metadata } from "next";
import { pageMetadata } from "@/lib/page-metadata";

// The page is a client component, so its metadata lives here.
export const metadata: Metadata = pageMetadata({
  path: "/signup",
  title: "Start your free 14-day demo | Apex4Traders",
  description: "Create an account, connect a cTrader or MetaTrader 5 demo account and test your own trading rule free for 14 days.",
});

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
