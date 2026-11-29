import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { Demo } from "@/components/Demo";
import type { Manifest } from "@/lib/sequence/types";

function readManifest(): Manifest | null {
  const file = join(process.cwd(), "public", "sequence", "manifest.json");
  return existsSync(file) ? JSON.parse(readFileSync(file, "utf8")) : null;
}

export default function Home() {
  const manifest = readManifest();

  if (!manifest) {
    return (
      <main className="mx-auto flex min-h-svh max-w-xl flex-col justify-center gap-4 px-6">
        <h1 className="text-3xl font-semibold tracking-tight">No sequence yet</h1>
        <p className="text-neutral-500">
          Put a video in <code>input/</code> and run <code>npm run extract</code>, then reload the page.
        </p>
      </main>
    );
  }

  return (
    <main>
      <Demo manifest={manifest} />
      <section className="h-svh bg-black" />
    </main>
  );
}
