import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TECHNOLOGY_SLUGS } from "@/components/landing/technology-posts";
import { ARTICLES, articleBySlug } from "@/content/articles";
import { GUIDE_ENTRIES, shortTitle, STEP_GUIDE_SLUG, TOPICS } from "@/content/blog-topics";
import GuideHub from "./guide/page";
import GuideArticlePage from "./guide/[slug]/page";

describe("the blog page", () => {
  it("places every article exactly once, and no article that does not exist", () => {
    const placed = [...TECHNOLOGY_SLUGS, ...GUIDE_ENTRIES.map((g) => g.slug)];
    expect([...placed].sort()).toEqual([...ARTICLES.map((a) => a.slug), STEP_GUIDE_SLUG].sort());
  });

  it("has a guide or a post for every topic, and a rule that hides the rest", () => {
    const css = readFileSync(join(__dirname, "../components/marketing/guide-hub.module.css"), "utf8");
    for (const [id] of TOPICS) {
      expect(css).toContain(`[data-topic="${id}"]`);
      if (id !== "technology") expect(GUIDE_ENTRIES.some((g) => g.topics.includes(id)), id).toBe(true);
    }
  });

  it("marks one topic as chosen and keeps every link on the page", () => {
    const { container } = render(<GuideHub />);
    const links = container.querySelectorAll("a").length;
    expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Risk" }));
    const pressed = screen.getAllByRole("button").filter((b) => b.getAttribute("aria-pressed") === "true");
    expect(pressed.map((b) => b.textContent)).toEqual(["Risk"]);
    expect(container.querySelector('[data-topic="risk"]')).toBeTruthy();
    expect(container.querySelectorAll("a")).toHaveLength(links);
  });

  it("leads back to the landing page's sections, never to one that is not here", () => {
    const { container } = render(<GuideHub />);
    const hrefs = [...container.querySelectorAll("header a, footer a")].map((a) => a.getAttribute("href") ?? "");
    expect(hrefs).toContain("/#pricing");
    expect(hrefs.filter((h) => h.startsWith("#"))).toEqual([]);
  });

  it("shortens a title at its colon or question mark", () => {
    expect(shortTitle("Risk guard explained: limits that stop a rule from acting")).toBe("Risk guard explained");
    expect(shortTitle("What is rules-based trading? A plain-language guide")).toBe("What is rules-based trading?");
    expect(shortTitle("Unknown is never a no")).toBe("Unknown is never a no");
  });
});

describe("an article page", () => {
  it("shows the three checks, ending with what happens when one fails", async () => {
    const slug = "why-our-ai-does-not-write-your-rule";
    render(await GuideArticlePage({ params: Promise.resolve({ slug }) }));
    const bullets = articleBySlug(slug)?.sections.find((s) => s.checks)?.bullets ?? [];
    expect(bullets).toHaveLength(3);
    expect(screen.getAllByText("Checked")).toHaveLength(3);
    expect(screen.getByText("The value is not used")).toBeTruthy();
  });
});
