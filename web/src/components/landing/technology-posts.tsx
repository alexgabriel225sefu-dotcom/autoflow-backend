import Link from "next/link";
import type { ReactElement } from "react";
import { articleBySlug, articlePath } from "@/content/articles";

const LEAD = "why-our-ai-does-not-write-your-rule";

/** A cover made of text for each article about how the platform is built. */
const COVERS: ReadonlyMap<string, ReactElement> = new Map([
  // The sentence, with the words the AI points at.
  [LEAD, (
    <span key={LEAD} className="ld-cover ld-cover-quote" aria-hidden="true">
      <span>Buy EURUSD on the 1h chart when <b>RSI is below 30</b> and price is above the 200 EMA.</span>
    </span>
  )],
  // One condition read, one that could not be.
  ["unknown-is-never-a-no", (
    <span key="unknown" className="ld-cover ld-cover-checks" aria-hidden="true">
      <span>RSI below 30<i>Passed</i></span>
      <span>Above 200 EMA<i>Not enough data</i></span>
    </span>
  )],
  // The same command twice; the second is not run.
  ["one-command-one-time-inside-apexbridge", (
    <span key="command" className="ld-cover ld-cover-commands" aria-hidden="true">
      <span>BUY EURUSD, account 5012, expires in 90 s</span>
      <span>BUY EURUSD, same command again</span>
    </span>
  )],
]);

export const TECHNOLOGY_SLUGS: readonly string[] = [...COVERS.keys()];

export function TechnologyCover({ slug }: { slug: string }) {
  return COVERS.get(slug) ?? null;
}

function Post({ slug }: { slug: string }) {
  const article = articleBySlug(slug);
  if (!article) return null;
  const lead = slug === LEAD;
  return (
    <Link className={lead ? "ld-post ld-post-big" : "ld-post"} data-reveal prefetch={false} href={articlePath(slug)}>
      <TechnologyCover slug={slug} />
      <span className="ld-post-text">
        <small>Technology, {article.readingMinutes} min read</small>
        <strong>{article.title}</strong>
        {lead ? (
          <span>It can only point at words you typed. Here is how that works, and what happens when it gets it wrong.</span>
        ) : null}
      </span>
    </Link>
  );
}

/** One large post and two small ones, on the landing page and the blog. */
export function TechnologyPosts() {
  const [lead, ...rest] = TECHNOLOGY_SLUGS;
  return (
    <div className="ld-posts">
      <Post slug={lead} />
      <div className="ld-post-column">{rest.map((slug) => <Post key={slug} slug={slug} />)}</div>
    </div>
  );
}
