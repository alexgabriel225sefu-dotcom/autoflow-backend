import type { Metadata } from "next";
import { legalPublished } from "@/content/legal-publication";

/** The preview image of every public page. The file is 1200 by 630 pixels. */
const SHARE_IMAGE = { url: "/og-image.png", width: 1200, height: 630, alt: "Apex4Traders" } as const;

interface PublicPage {
  /** The page's own address. It becomes the canonical link and og:url. */
  readonly path: string;
  readonly title: string;
  readonly description: string;
}

/**
 * Everything a search engine and a link preview need about one public page.
 *
 * Next replaces `openGraph` as a whole when a page sets its own, and hands
 * down the parent's when it does not. Pages that set a part of it lost the
 * preview image, and pages that set nothing named the homepage as their
 * address. One function that always returns the whole set prevents both.
 */
export function pageMetadata({ path, title, description }: PublicPage): Metadata {
  return {
    title,
    description,
    alternates: { canonical: path },
    openGraph: { type: "website", url: path, siteName: "Apex4Traders", title, description, images: [SHARE_IMAGE] },
    twitter: { card: "summary_large_image", title, description, images: [SHARE_IMAGE.url] },
  };
}

/** The same for an article, with its dates. */
export function articleMetadata(
  page: PublicPage & { readonly published?: string; readonly updated?: string; readonly keywords?: readonly string[] },
): Metadata {
  const base = pageMetadata(page);
  return {
    ...base,
    ...(page.keywords ? { keywords: [...page.keywords] } : {}),
    openGraph: {
      ...base.openGraph,
      type: "article",
      ...(page.published ? { publishedTime: page.published } : {}),
      ...(page.updated ? { modifiedTime: page.updated } : {}),
      authors: ["Apex4Traders"],
    },
  };
}

/**
 * A legal page. Until the owner publishes the approved version it stays
 * readable, because people must be able to read it before they sign up, but
 * it asks search engines not to list a draft.
 */
export function legalMetadata(page: PublicPage): Metadata {
  return {
    ...pageMetadata(page),
    ...(legalPublished() ? {} : { robots: { index: false, follow: true } }),
  };
}
