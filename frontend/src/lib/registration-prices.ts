/** What a deployment costs in LiteLLM, in USD per 1M tokens. */
export type PricesPerMillion = { input: number; output: number; cache_read: number };

/** The prices of an entry as they are now: one that was never given is null. */
export type SavedPrices = { [K in keyof PricesPerMillion]: number | null };

export type PriceDraft = { [K in keyof PricesPerMillion]: string };

const text = (price: number | null | undefined) => (price == null ? "" : String(price));

export const draftOf = (saved: SavedPrices | null | undefined): PriceDraft => ({
  input: text(saved?.input),
  output: text(saved?.output),
  cache_read: text(saved?.cache_read),
});

/**
 * The typed prices: null when all are blank, undefined when they cannot be used. LiteLLM counts cached input
 * as free when it has no price, so a blank one becomes the price of input.
 */
export function pricesOf(draft: PriceDraft): PricesPerMillion | null | undefined {
  const [input, output, cache] = [draft.input, draft.output, draft.cache_read].map((value) => value.trim());
  if (!input && !output && !cache) return null;
  if (!input || !output) return undefined;
  const prices = { input: Number(input), output: Number(output), cache_read: Number(cache || input) };
  return Object.values(prices).every((price) => Number.isFinite(price) && price >= 0) ? prices : undefined;
}

/**
 * What a registration sends for a form over the saved prices. `typed` is null while nobody touched it: the
 * saved prices stay as they are (undefined), except that a cache price which is not there is filled in.
 */
export function registrationPrices(typed: PriceDraft | null, saved: SavedPrices | null) {
  const prices = pricesOf(typed ?? draftOf(saved));
  if (typed) return { prices, wrong: prices === undefined };
  return { prices: prices && saved?.cache_read == null ? prices : undefined, wrong: false };
}
