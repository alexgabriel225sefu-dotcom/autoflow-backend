"use client";

import { useState, type ReactNode } from "react";
import { TOPICS } from "@/content/blog-topics";
import styles from "./guide-hub.module.css";

/**
 * The topic buttons. Every link is in the page from the start; choosing a
 * topic only hides the others, so the list also works without JavaScript.
 */
export function TopicFilter({ children }: { children: ReactNode }) {
  const [topic, setTopic] = useState("all");
  return (
    <>
      <div className={styles.topics} role="group" aria-label="Filter by topic">
        {[["all", "All"] as const, ...TOPICS].map(([id, label]) => (
          <button key={id} type="button" aria-pressed={topic === id} onClick={() => setTopic(id)}>{label}</button>
        ))}
      </div>
      <div className={styles.list} data-topic={topic}>{children}</div>
    </>
  );
}
