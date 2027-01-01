import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * Every `animation` shorthand names its keyframes.
 *
 * A shorthand without a name is valid CSS, and it works in development when
 * another rule adds the name. The production build shortens it to
 * `animation: none` and drops the duration, so nothing moves. That is how the
 * doors of the landing page's opening stopped opening, in production only.
 */
const CSS = readdirSync(__dirname)
  .filter((f) => f.endsWith(".css"))
  .map((file) => ({ file, text: readFileSync(join(__dirname, file), "utf8").replace(/\/\*[\s\S]*?\*\//g, "") }));
const NAMES = CSS.flatMap(({ text }) => [...text.matchAll(/@keyframes\s+([\w-]+)/g)].map((m) => m[1]));

describe("animations survive the production build", () => {
  it("no shorthand leaves its keyframes to another rule", () => {
    const nameless = CSS.flatMap(({ file, text }) =>
      [...text.matchAll(/[\s;{]animation:\s*([^;}]+)/g)]
        .map((m) => m[1].trim())
        .filter((value) => !/^(none|inherit|initial|unset)\b|var\(/.test(value))
        .filter((value) => !value.split(/[\s,]+/).some((word) => NAMES.includes(word)))
        .map((value) => `${file}: ${value}`));
    expect(nameless).toEqual([]);
  });
});
