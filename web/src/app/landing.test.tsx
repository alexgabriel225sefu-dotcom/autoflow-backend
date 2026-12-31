import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>{children}</a>
  ),
}));
vi.mock("@/lib/api", async (orig) => ({
  ...(await orig<typeof import("@/lib/api")>()),
  publicApi: vi.fn(async () => ({ ok: false, status: 0, code: "NETWORK", message: "offline" })),
  joinWaitlist: vi.fn(),
}));

import Landing from "./page";
import { articleBySlug } from "@/content/articles";

describe("landing page", () => {
  it("renders, with sign-up and log-in entry points", () => {
    render(<Landing />);
    expect(screen.getAllByRole("link", { name: /try free for 14 days|sign up|create/i }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /log in/i }).length).toBeGreaterThan(0);
  });

  it("shows both broker platforms, and MetaTrader 5 as demo only", () => {
    render(<Landing />);
    expect(screen.getByRole("img", { name: "cTrader" })).toBeTruthy();
    expect(screen.getByRole("img", { name: "MetaTrader 5" })).toBeTruthy();
    expect(screen.getByText("Through ApexBridge.").parentElement?.textContent).toContain("Demo accounts only.");
  });

  it("has one h1 and a heading for every part of the page", () => {
    render(<Landing />);
    expect(screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)).toEqual([
      "Trade by rules you can read.",
    ]);
    for (const name of [
      /your broker\. your rules/i, /say it once\. read it back/i, /platform in 90 seconds/i,
      /follow one decision/i, /know why it traded/i, /stop\. any time/i, /for brokers/i,
      /how it is built/i, /free demo now/i, /questions, answered plainly/i, /write your first rule/i,
    ]) expect(screen.getByRole("heading", { level: 2, name })).toBeTruthy();
    expect(screen.queryByText("Read-only preview")).toBeNull();
  });

  it("every link to a section has that section, and every article link has an article", () => {
    const { container } = render(<Landing />);
    const hrefs = [...container.querySelectorAll("a")].map((a) => a.getAttribute("href") ?? "");
    const anchors = hrefs.filter((h) => h.startsWith("#"));
    expect(anchors.length).toBeGreaterThan(6);
    for (const h of anchors) expect(container.querySelector(h), h).toBeTruthy();
    // Older pages still link to these.
    for (const id of ["product", "features", "resources", "waitlist"]) {
      expect(container.querySelector(`#${id}`), id).toBeTruthy();
    }
    const articles = hrefs.filter((h) => h.startsWith("/guide/"));
    expect(articles).toHaveLength(3);
    for (const h of articles) expect(articleBySlug(h.replace("/guide/", "")), h).toBeTruthy();
  });

  it("says in an open answer that live trading is not available", () => {
    render(<Landing />);
    const answer = screen.getByText(/live trading is not available/i);
    expect(answer.closest("details")?.open).toBe(true);
  });

  it("the waitlist form is on the page, folded until it is asked for", () => {
    const { container } = render(<Landing />);
    const fold = container.querySelector("details.ld-waitlist") as HTMLDetailsElement;
    expect(fold.open).toBe(false);
    expect(fold.querySelector('input[type="email"]')).toBeTruthy();
  });

  it("does not open with a looping video card", () => {
    const { container } = render(<Landing />);
    expect(container.querySelector("video")).toBeNull();
  });

  it("loads the film only when somebody presses play or follows Watch the film", async () => {
    const { container, unmount } = render(<Landing />);
    fireEvent.click(screen.getByRole("button", { name: /play the 90-second film/i }));
    expect(container.querySelector("video")?.getAttribute("src")).toBe("/video/apex4traders-film.mp4");
    unmount();
    const again = render(<Landing />);
    fireEvent.click(screen.getByRole("link", { name: /watch the film/i }));
    expect(again.container.querySelector("video")).toBeTruthy();
  });

  it("says demo-only and makes no profit claim", () => {
    const { container } = render(<Landing />);
    const text = container.textContent ?? "";
    expect(text).toMatch(/demo/i);
    expect(text).toMatch(/no profit guarantees|not financial advice|no.*guarantee/i);
    expect(text).not.toMatch(new RegExp("guarant" + "eed (profit|returns?)|risk-free|\\d+% (win|return)", "i"));
  });
});
