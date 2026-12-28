import type { AccessGroupRevokeResult } from "@/types";

/** Portal user ids are upper-cased Keycloak usernames (mirrors backend personal_access.USER_ID_RE). */
const USER_ID_RE = /^[A-Z0-9][A-Z0-9._@-]{0,127}$/;

/** A typed or pasted id as a canonical user id, or null when it cannot be one. */
export function normalizeUserId(raw: string): string | null {
  const value = raw.trim().toUpperCase();
  return USER_ID_RE.test(value) ? value : null;
}

/** A pasted roster split on newlines, commas, semicolons, tabs or spaces. */
export function splitPastedIds(text: string): string[] {
  return text.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
}

/** What taking a list of people out of a group will do, or what it did. */
export function removalOf(rows: AccessGroupRevokeResult[]) {
  const ids = (status: AccessGroupRevokeResult["status"]) => rows.filter((x) => x.status === status).map((x) => x.user_id ?? x.input);
  return {
    going: ids("removed"),
    /** How many of those can use no model with personal keys afterwards. */
    withoutAccess: rows.filter((x) => x.keeps_access === false).length,
    notMember: ids("not_member"),
    invalid: ids("invalid"),
    failed: ids("error"),
  };
}
