import { describe, expect, it } from "vitest";
import { webHref } from "../services/webHref";

describe("webHref", () => {
  it("keeps web addresses", () => {
    expect(webHref("https://example.com/a?b=1")).toBe("https://example.com/a?b=1");
    expect(webHref("http://example.com/")).toBe("http://example.com/");
  });
  it("drops anything that isn't a web page", () => {
    for (const bad of ["javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,<script>1</script>", "file:///etc/passwd", "not a url", "", null, 42]) {
      expect(webHref(bad)).toBeUndefined();
    }
  });
});
