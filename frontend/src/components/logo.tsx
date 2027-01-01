import shapes from "@/lib/logo-shapes.json";

/**
 * The LLM Ops mark: two L's, one inside the other, and a square in the corner they leave open.
 * The strokes take the color of the text around them and the square the primary color, so it follows the theme.
 * The shapes come from `scripts/build-icons.mjs`, which draws the tab icon from the same numbers.
 */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox={shapes.viewBox} aria-hidden="true" className={className}>
      <polygon points={shapes.outer} fill="currentColor" />
      <polygon points={shapes.inner} fill="currentColor" />
      <polygon points={shapes.dot} className="fill-primary" />
    </svg>
  );
}
