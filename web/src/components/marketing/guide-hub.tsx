import Link from "next/link";
import { TechnologyPosts } from "@/components/landing/technology-posts";
import { ArticleCover } from "@/components/marketing/article-cover";
import { TopicFilter } from "@/components/marketing/topic-filter";
import { articleBySlug, articlePath } from "@/content/articles";
import {
  GUIDE_ENTRIES, shortTitle, topicLabel, type GuideEntry,
} from "@/content/blog-topics";
import styles from "./guide-hub.module.css";

const STEP_GUIDE = { title: "How to test a trading rule on a demo account", length: "step by step" };

/** Listed above as a technology post; a row of its own only under its platform. */
const PLATFORM_POST: GuideEntry = { slug: "one-command-one-time-inside-apexbridge", topics: ["platforms"] };

function Row({ entry, filteredOnly = false }: { entry: GuideEntry; filteredOnly?: boolean }) {
  const article = articleBySlug(entry.slug);
  const title = article ? (filteredOnly ? article.title : shortTitle(article.title)) : STEP_GUIDE.title;
  const length = article ? `${article.readingMinutes} min` : STEP_GUIDE.length;
  const label = filteredOnly ? "Technology" : topicLabel(entry.topics[0]);
  return (
    <li data-topics={entry.topics.join(" ")} data-filtered-only={filteredOnly || undefined}>
      <Link className={styles.row} href={articlePath(entry.slug)} prefetch={false}>
        <span className={styles.cover}><ArticleCover slug={entry.slug} /></span>
        <span className={styles.rowText}>
          <small>{label}, {length}</small>
          <h3>{title}</h3>
        </span>
      </Link>
    </li>
  );
}

export function GuideHub() {
  return (
    <div className={styles.hub}>
      <div className={styles.top}>
        <h1>How it works, in plain words.</h1>
        <p className={styles.lede}>
          What we build, why we build it this way, and how to test a rule without fooling yourself.
        </p>
      </div>
      <TopicFilter>
        <div data-technology><TechnologyPosts /></div>
        <section className={styles.guides} aria-labelledby="guides-title">
          <h2 id="guides-title">Guides</h2>
          <ul>
            {GUIDE_ENTRIES.map((entry) => <Row key={entry.slug} entry={entry} />)}
            <Row entry={PLATFORM_POST} filteredOnly />
          </ul>
        </section>
      </TopicFilter>
      <p className={styles.note}>
        Educational only, and not financial advice. Apex4Traders runs on demo accounts in this release.
      </p>
    </div>
  );
}
