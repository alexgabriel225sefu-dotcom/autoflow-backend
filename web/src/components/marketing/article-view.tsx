import Link from "next/link";
import { TECHNOLOGY_SLUGS, TechnologyCover } from "@/components/landing/technology-posts";
import { ArticleCover } from "@/components/marketing/article-cover";
import { ArticleProgress } from "@/components/marketing/article-progress";
import { ArticleToc, type TocItem } from "@/components/marketing/article-toc";
import { BlogShell } from "@/components/marketing/blog-shell";
import { JsonLd } from "@/components/marketing/json-ld";
import { articleBySlug, articlePath, type Article, type ArticleSection } from "@/content/articles";
import { GUIDE_ENTRIES, topicLabel } from "@/content/blog-topics";
import styles from "./article-view.module.css";
import { articleFaqLd, articleLd, breadcrumbLd } from "@/lib/json-ld";

/** "28 November 2026", fixed to UTC so the server and the browser agree. */
export function formatDate(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
  });
}

/** What Apex4Traders is, in the same words everywhere it is described. */
export const ABOUT_APEX =
  "Apex4Traders is software that runs trading rules you configure, on a cTrader account you connect yourself. " +
  "It is not financial advice, it does not supply signals and it never takes custody of your funds. " +
  "In this release it runs on demo accounts only, and the demo is free for 14 days.";

function sectionId(index: number, heading: string): string {
  const slug = heading.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48);
  return `s${index + 1}-${slug}`;
}

function articleTopic(slug: string): string {
  if (TECHNOLOGY_SLUGS.includes(slug)) return "Technology";
  const entry = GUIDE_ENTRIES.find((g) => g.slug === slug);
  return entry ? topicLabel(entry.topics[0]) : "Guide";
}

function Bullets({ section }: { section: ArticleSection }) {
  const { bullets, checks } = section;
  if (!bullets) return null;
  if (!checks) return <ul className={styles.bullets}>{bullets.map((b) => <li key={b}>{b}</li>)}</ul>;
  return (
    <ul className={styles.checks}>
      {bullets.map((b) => <li key={b}><span>{b.replace(/\.$/, "")}</span> <i>{checks.passed}</i></li>)}
      <li><span>{checks.failLabel}</span> <i>{checks.failResult}</i></li>
    </ul>
  );
}

export function ArticleView({ article }: { article: Article }) {
  const related = article.related
    .map((slug) => articleBySlug(slug))
    .filter((a): a is Article => Boolean(a));
  const toc: readonly TocItem[] = [
    ...article.sections.map((s, i) => ({ id: sectionId(i, s.heading), label: s.heading })),
    { id: "article-faq-section", label: "Questions people ask" },
  ];
  return (
    <BlogShell>
      <ArticleProgress targetId="article-body" />
      <JsonLd data={articleLd(article)} />
      <JsonLd data={articleFaqLd(article)} />
      <JsonLd data={breadcrumbLd([
        { name: "Home", path: "/" },
        { name: "Blog", path: "/guide" },
        { name: article.title, path: articlePath(article.slug) },
      ])} />
      <article className={styles.page}>
        <header className={styles.hero}>
          <h1 id="article-title">{article.title}</h1>
          <p className={styles.meta}>
            {articleTopic(article.slug)}. By the Apex4Traders team, {article.readingMinutes} min read.{" "}
            Updated <time dateTime={article.updated}>{formatDate(article.updated)}</time>.
          </p>
          <div className={styles.cover}>
            {TECHNOLOGY_SLUGS.includes(article.slug)
              ? <TechnologyCover slug={article.slug} />
              : <ArticleCover slug={article.slug} />}
          </div>
        </header>

        <div className={styles.layout}>
          <nav className={styles.toc} aria-label="On this page">
            <ArticleToc items={toc} />
          </nav>
          <div className={styles.main} id="article-body">
            <div className={styles.answer} role="note" aria-label="Short answer">
              <strong>Short answer</strong>
              <p>{article.summary}</p>
            </div>
            <details className={styles.tocMobile}>
              <summary>On this page</summary>
              <ArticleToc items={toc} />
            </details>

            {article.sections.map((s, i) => (
              <section className={styles.section} id={sectionId(i, s.heading)} aria-label={s.heading} key={s.heading}>
                <h2>{s.heading}</h2>
                {s.paragraphs.map((p) => <p key={p}>{p}</p>)}
                <Bullets section={s} />
                {s.steps ? <ol className={styles.steps}>{s.steps.map((b) => <li key={b}>{b}</li>)}</ol> : null}
                {s.table ? (
                  <div className={styles.tableWrap} role="region" aria-label={s.table.caption} tabIndex={0}>
                    <table className={styles.table}>
                      <caption>{s.table.caption}</caption>
                      <thead><tr>{s.table.head.map((h) => <th scope="col" key={h}>{h}</th>)}</tr></thead>
                      <tbody>
                        {s.table.rows.map((row) => (
                          <tr key={row[0]}>{row.map((cell, ci) => <td key={ci}>{cell}</td>)}</tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : null}
              </section>
            ))}

            <section className={styles.section} id="article-faq-section" aria-labelledby="article-faq">
              <h2 id="article-faq">Questions people ask</h2>
              <div className={styles.faq}>
                {article.faq.map(({ question, answer }) => (
                  <details key={question} className={styles.faqItem}>
                    <summary>{question}</summary>
                    <p>{answer}</p>
                  </details>
                ))}
              </div>
            </section>
          </div>
        </div>

        <section className={styles.after} aria-labelledby="article-next">
          <h2 id="article-next">Read next</h2>
          <div className={styles.cards}>
            {related.map((r) => (
              <Link key={r.slug} href={articlePath(r.slug)} className={styles.card}>
                <ArticleCover slug={r.slug} className={styles.cardCover} />
                <span className={styles.cardMeta}>{articleTopic(r.slug)}, {r.readingMinutes} min read</span>
                <span className={styles.cardTitle}>{r.title}</span>
              </Link>
            ))}
          </div>
          <div className={styles.closing}>
            <p>
              New here? Start with <Link href="/guide/test-a-rule-on-demo">how to test a trading rule on a demo account</Link>,
              read the <Link href="/faq">FAQ</Link> or see the <Link href="/pricing">pricing page</Link>.
            </p>
            <p><strong>About Apex4Traders.</strong> {ABOUT_APEX}</p>
            <p>
              <strong>Risk warning.</strong>{" "}
              This article is educational and is not financial advice. Leveraged trading carries a high risk of loss.
              A demo result says nothing certain about what a live account would do.
            </p>
          </div>
        </section>
      </article>
    </BlogShell>
  );
}
