import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const components = fileURLToPath(new URL("../components", import.meta.url));

function sources(folder: string): string[] {
  return readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const path = join(folder, entry.name);
    if (entry.isDirectory()) return sources(path);
    return entry.name.endsWith(".tsx") ? [path] : [];
  });
}

// A button whose only content is an icon component (<X size={16} />, …). Attribute
// values in braces may hold "=>", so a {…} group (one level of nesting) counts as part of the tag.
const ATTRIBUTES = String.raw`(?:[^>{]|\{(?:[^{}]|\{[^{}]*\})*\})*`;
const ICON_ONLY_BUTTON = new RegExp(String.raw`<button\b${ATTRIBUTES}>\s*<[A-Z][A-Za-z0-9]*\b${ATTRIBUTES}/>\s*</button>`, "g");

describe("icon-only buttons", () => {
  it("each carries a name a screen reader can announce", () => {
    const unnamed: string[] = [];
    for (const file of sources(components)) {
      const text = readFileSync(file, "utf8");
      for (const match of text.matchAll(ICON_ONLY_BUTTON)) {
        const open = match[0].slice(0, match[0].search(/>\s*<[A-Z]/) + 1);
        if (!/\baria-label(ledby)?=|\btitle=/.test(open))unnamed.push(`${file.slice(components.length + 1)}: ${match[0].slice(0, 120)}`);
      }
    }
    expect(unnamed).toEqual([]);
  });
});
