import type { ModelWithCatalog } from "@/types";

type Row = { model: Pick<ModelWithCatalog, "callable"> | null };

/**
 * The model is in the catalog, but LiteLLM does not serve it. The server says so. Where it does not know,
 * or the model is hidden from this person, nothing is claimed.
 */
export const notCallable = ({ model }: Row): boolean => model?.callable === false;

/** How many of the models a person can use, and how many wait to be registered in LiteLLM. */
export function countModels(rows: Row[]): { usable: number; notYet: number } {
  const notYet = rows.filter(notCallable).length;
  return { usable: rows.length - notYet, notYet };
}

/** Models that cannot be called yet stand last. The order stays as it was otherwise. */
export const usableFirst = <T extends Row>(rows: T[]): T[] => [...rows.filter((row) => !notCallable(row)), ...rows.filter(notCallable)];

/** One page of a list that is all here. A page that does not exist any more gives the last one. */
export function pageOf<T>(list: T[], page: number, size: number): { page: number; items: T[] } {
  const last = Math.max(1, Math.ceil(list.length / size));
  const at = Number.isInteger(page) && page > 0 ? Math.min(page, last) : 1;
  return { page: at, items: list.slice((at - 1) * size, at * size) };
}
