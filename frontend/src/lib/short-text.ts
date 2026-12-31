/** Short forms for narrow table cells. The cell's `title` carries the full value. */

/** An image by its name and tag: `registry.corp/vllm/vllm-openai:v0.31.0` is `vllm-openai:v0.31.0`. */
export function shortImage(image: string): string {
  const name = image.slice(image.lastIndexOf("/") + 1) || image;
  return name.replace(/(@sha256:[0-9a-f]{12})[0-9a-f]+$/, "$1");
}

/** A time without seconds, and without the year when it is this one. */
export function shortTime(at: Date, localeTag: string, now: Date = new Date()): string {
  return at.toLocaleString(localeTag, {
    ...(at.getFullYear() !== now.getFullYear() && { year: "numeric" }),
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
}
