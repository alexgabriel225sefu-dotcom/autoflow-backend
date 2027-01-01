import { afterEach, describe, expect, it, vi } from "vitest";
import type { Metadata } from "next";
import { ARTICLES, articlePath } from "@/content/articles";
import { LEGAL_VERSION } from "@/content/legal-publication";
import { metadata as root } from "./layout";
import { metadata as home } from "./page";
import { metadata as faq } from "./faq/page";
import { metadata as guide } from "./guide/page";
import { metadata as steps } from "./guide/test-a-rule-on-demo/page";
import { generateMetadata as article } from "./guide/[slug]/page";
import { metadata as login } from "./login/layout";
import { metadata as signup } from "./signup/layout";
import { metadata as pricing } from "./pricing/page";
import { generateMetadata as privacy } from "./privacy/page";
import { generateMetadata as refunds } from "./refunds/page";
import { generateMetadata as tax } from "./tax/page";
import { generateMetadata as terms } from "./terms/page";

vi.mock("next/font/google", () => ({
  Poppins: () => ({ variable: "" }),
  Geist_Mono: () => ({ variable: "" }),
}));

const LEGAL = { "/terms": terms, "/privacy": privacy, "/refunds": refunds, "/tax": tax };

async function pages(): Promise<[string, Metadata][]> {
  const articles = await Promise.all(ARTICLES.map(async (a): Promise<[string, Metadata]> =>
    [articlePath(a.slug), await article({ params: Promise.resolve({ slug: a.slug }) })]));
  return [
    ["/", home], ["/faq", faq], ["/guide", guide], ["/guide/test-a-rule-on-demo", steps],
    ["/login", login], ["/signup", signup], ["/pricing", pricing],
    ...Object.entries(LEGAL).map(([path, make]): [string, Metadata] => [path, make()]),
    ...articles,
  ];
}

afterEach(() => vi.unstubAllEnvs());

describe("what a search engine is told about each public page", () => {
  it("the root layout names no page as the original of the others", () => {
    expect(root.alternates?.canonical).toBeUndefined();
  });

  it("every page names its own address and has a preview image", async () => {
    for (const [path, m] of await pages()) {
      expect(m.alternates?.canonical, path).toBe(path);
      expect(m.openGraph?.url, path).toBe(path);
      expect(JSON.stringify(m.openGraph?.images), path).toContain("/og-image.png");
      expect(m.openGraph?.title, path).toBe(m.title);
      expect(m.twitter?.title, path).toBe(m.title);
    }
  });

  it("no two pages share a title or a description", async () => {
    const all = await pages();
    expect(new Set(all.map(([, m]) => m.title)).size).toBe(all.length);
    expect(new Set(all.map(([, m]) => m.description)).size).toBe(all.length);
  });

  it("descriptions fit in a search result, and no title uses a long dash", async () => {
    for (const [path, m] of await pages()) {
      expect(String(m.description).length, path).toBeLessThanOrEqual(160);
      expect(String(m.title), path).not.toMatch(/[\u2013\u2014]/);
    }
  });

  it("the homepage title starts with the name people search for", () => {
    expect(String(home.title)).toMatch(/^Apex4Traders/);
  });
});

describe("legal drafts", () => {
  it("stay out of search until the exact version is published", () => {
    vi.stubEnv("A4T_LEGAL_PUBLISH", "true");
    for (const make of Object.values(LEGAL)) expect(make().robots).toEqual({ index: false, follow: true });
    vi.stubEnv("A4T_LEGAL_PUBLISH", LEGAL_VERSION);
    for (const make of Object.values(LEGAL)) expect(make().robots).toBeUndefined();
  });
});
