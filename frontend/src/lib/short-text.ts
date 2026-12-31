/** Short forms for narrow table cells. The cell's `title` carries the full value. */

/** An image by its name and tag: `registry.corp/vllm/vllm-openai:v0.31.0` is `vllm-openai:v0.31.0`. */
export function shortImage(image: string): string {
  const name = image.slice(image.lastIndexOf("/") + 1) || image;
  return name.replace(/(@sha256:[0-9a-f]{12})[0-9a-f]+$/, "$1");
}
