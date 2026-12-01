/** A link target that can only open a web page: http(s) addresses pass, anything else (javascript:, data:, file:) gives no link. */
export function webHref(url: unknown): string | undefined {
  if (typeof url !== "string") return undefined;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : undefined;
  } catch {
    return undefined;
  }
}
