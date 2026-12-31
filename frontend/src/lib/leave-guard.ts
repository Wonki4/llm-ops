/** Would going to `href` take the page at `here` away? A place on the same page does not. */
export function leavesPage(href: string, here: string): boolean {
  if (!URL.canParse(href)) return false;
  const to = new URL(href);
  const from = new URL(here);
  if (!/^https?:$/.test(to.protocol)) return false;
  return to.origin !== from.origin || to.pathname !== from.pathname || to.search !== from.search;
}

/** A plain click on a link that opens in this tab (not in a new one, not a download). */
export function opensHere(
  click: { button: number; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean },
  link: { target: string; download: string },
): boolean {
  return click.button === 0 && !click.metaKey && !click.ctrlKey && !click.shiftKey && !click.altKey
    && (!link.target || link.target === "_self") && !link.download;
}

/** The same form values? Key order does not count, and an empty value (null) is one that is not there. */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b || (a == null && b == null)) return true;
  if (typeof a !== "object" || typeof b !== "object" || !a || !b || Array.isArray(a) !== Array.isArray(b)) return false;
  const left = a as Record<string, unknown>;
  const right = b as Record<string, unknown>;
  return [...new Set([...Object.keys(left), ...Object.keys(right)])].every((key) => sameValue(left[key], right[key]));
}
