"use client";

import type { Manifest } from "@/lib/sequence/types";
import { type Caption, ScrollSequence } from "./ScrollSequence";

const CAPTIONS: Caption[] = [
  { from: 0.02, to: 0.22, title: "AirPods Pro.", body: "Scroll to open the case." },
  { from: 0.34, to: 0.56, title: "Light. Almost floating.", body: "They lift out of the case as you scroll." },
  { from: 0.7, to: 0.96, title: "Every detail, up close.", body: "Move in as far as you like, then glide back out." },
];

export function Demo({ manifest }: { manifest: Manifest }) {
  return (
    <ScrollSequence
      manifest={manifest}
      captions={CAPTIONS}
      scrollVh={700}
      tone="light"
      captionPlacement="side"
    />
  );
}
