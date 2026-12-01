import type { Metadata } from "next";

// Without this the page inherits the home page canonical from the root layout.
export const metadata: Metadata = { alternates: { canonical: "/signup" } };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
