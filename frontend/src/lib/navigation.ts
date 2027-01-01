import type { UserRole } from "@/types";

export type NavigationGroup = "serving" | "models" | "people";
export interface NavigationItem {
  key: string;
  href: string;
  roles: UserRole[];
  group?: NavigationGroup;
  matches?: string[];
}
const everyone: UserRole[] = ["user", "team_admin", "super_user"];
const admin: UserRole[] = ["super_user"];

// Only link completed routes. New domain pages replace legacy entries as they ship.
export const navigation: NavigationItem[] = [
  { key: "guide", href: "/guide", roles: everyone },
  { key: "announcements", href: "/announcements", roles: everyone },
  { key: "modelsCalendar", href: "/models/calendar", roles: everyone },
  { key: "modelsDashboard", href: "/models/dashboard", matches: ["/models"], roles: everyone },
  { key: "myTeams", href: "/teams", roles: everyone },
  { key: "discoverTeams", href: "/teams/discover", roles: everyone },
  // Users with a personal-key grant only: the personal counterpart of a team page.
  { key: "myPersonal", href: "/personal", roles: [] },
  { key: "myKeys", href: "/keys", roles: everyone },
  { key: "myRequests", href: "/requests", roles: everyone },
  // Team members with a serving scope only; administrators start from the deployment list.
  { key: "servingHome", href: "/admin/serving", roles: [], group: "serving" },
  { key: "adminDeployments", href: "/admin/deployments", matches: ["/admin/llmd", "/admin/serving"], roles: admin, group: "serving" },
  { key: "adminRecipes", href: "/admin/recipes", roles: admin, group: "serving" },
  { key: "adminBenchmarks", href: "/admin/benchmarks", roles: admin, group: "serving" },
  { key: "infrastructure", href: "/admin/infrastructure", matches: ["/admin/storages"], roles: admin, group: "serving" },
  { key: "adminModels", href: "/admin/models", roles: admin, group: "models" },
  { key: "routingGraph", href: "/admin/models/topology", matches: ["/admin/serving/topology"], roles: admin, group: "models" },
  { key: "adminTeams", href: "/admin/teams", roles: admin, group: "people" },
  { key: "adminUsers", href: "/admin/users", roles: admin, group: "people" },
  { key: "adminAccessGroups", href: "/admin/access-groups", roles: admin, group: "people" },
  { key: "adminRequests", href: "/admin/requests", roles: ["team_admin", "super_user"], group: "people" },
  { key: "adminFinance", href: "/admin/finance", matches: ["/admin/budgets", "/admin/usage"], roles: admin, group: "people" },
  { key: "adminPolicies", href: "/admin/policies", roles: admin, group: "people" },
];

export function visibleNavigation(role: UserRole, servingAccess: boolean, personalAccess = false) {
  return navigation.filter(item => item.roles.includes(role) || (item.key === "servingHome" && servingAccess)
    || (item.key === "myPersonal" && personalAccess));
}

/** More entries than fit a 1280x800 window at the normal row height, with all three groups open. */
export function longNavigation(items: NavigationItem[]) {
  return items.length > 12;
}

/** Longest matching path wins, including children and legacy aliases. */
export function activeNavigation(path: string, items: NavigationItem[]) {
  return items.flatMap(item => [item.href, ...(item.matches ?? [])].map(prefix => ({item, prefix})))
    .filter(({prefix}) => path === prefix || path.startsWith(prefix + "/"))
    .sort((a, b) => b.prefix.length - a.prefix.length)[0]?.item.key;
}
