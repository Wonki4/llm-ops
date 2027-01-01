"use client";

import Link from "next/link";
import { useState, useSyncExternalStore } from "react";
import { activeNavigation, longNavigation, visibleNavigation, type NavigationGroup } from "@/lib/navigation";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils";
import {
  ChevronDown,
  ChevronRight,
  ChevronsUpDown,
  Network,
  BarChart3,
  BookOpen,
  HardDrive,
  Boxes,
  Calendar,
  DollarSign,
  FlaskConical,
  Globe,
  Inbox,
  Key,
  Layers,
  LogOut,
  Megaphone,
  Menu,
  ScrollText,
  Server,
  Settings,
  ShieldCheck,
  User,
  UserCog,
  UserRound,
  Users,
  Workflow,
} from "lucide-react";
import { useMe } from "@/hooks/use-api";
import { useTeamScopes } from "@/hooks/use-serving-access";
import { LanguageSwitcher } from "@/components/language-switcher";
import { LogoMark } from "@/components/logo";
import { ThemeToggle } from "@/components/theme-toggle";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { UserRole } from "@/types";

const storageKey = "portal-navigation-groups";
function subscribe(listener: () => void) {
  window.addEventListener("storage", listener);
  window.addEventListener(storageKey, listener);
  return () => { window.removeEventListener("storage", listener); window.removeEventListener(storageKey, listener); };
}
function snapshot() {
  try { return localStorage.getItem(storageKey) || "{}"; } catch { return "{}"; }
}

export function AppSidebar() {
  const pathname = usePathname();
  const { data: me } = useMe();
  const scopes = useTeamScopes();
  const t = useTranslations("sidebar");

  const [mobileOpen, setMobileOpen] = useState(false);
  const userRole: UserRole = me?.role ?? "user";

  const stored = useSyncExternalStore(subscribe, snapshot, () => "{}");
  let collapsed: Partial<Record<NavigationGroup, boolean>> = {};
  try { collapsed = JSON.parse(stored) ?? {}; } catch { /* ignore invalid saved preferences */ }
  const [override, setOverride] = useState<{path: string; group: NavigationGroup; collapsed: boolean} | null>(null);
  const personalAccess = !!me?.personal_access && me.personal_access !== "none";
  const visible = visibleNavigation(userRole, !scopes.isError && !!scopes.data?.length, personalAccess);
  const active = activeNavigation(pathname, visible);
  // A long menu gets tight rows so that all of it is in sight. Phones keep the taller rows for fingers.
  const tight = longNavigation(visible);
  const rowGap = cn("space-y-1", tight && "md:space-y-0");
  const icons = {guide: BookOpen, announcements: Megaphone, modelsCalendar: Calendar, modelsDashboard: BarChart3,
    myTeams: Users, discoverTeams: Globe, myPersonal: UserRound, myKeys: Key, myRequests: Inbox, servingHome: Workflow,
    adminRecipes: ScrollText, infrastructure: HardDrive, adminDeployments: Server, adminBenchmarks: FlaskConical,
    adminModels: Boxes, routingGraph: Network, adminDashboard: BarChart3,
    adminTeams: Users, adminRequests: ShieldCheck, adminBudgets: DollarSign, adminUsers: UserCog, adminAccessGroups: Layers,
    adminFinance: DollarSign, adminPolicies: Settings};
  function toggle(group: NavigationGroup, open: boolean) {
    const next = {...collapsed, [group]: open};
    setOverride({path: pathname, group, collapsed: open});
    try { localStorage.setItem(storageKey, JSON.stringify(next)); window.dispatchEvent(new Event(storageKey)); } catch { /* storage unavailable */ }
  }
  return (
    <aside className="flex max-h-[80dvh] shrink-0 flex-col bg-sidebar text-sidebar-foreground md:h-full md:max-h-none md:w-64 md:border-r">
      <div className="flex h-12 shrink-0 items-center justify-between border-b px-4 md:h-14">
        <Link href="/" onNavigate={() => setMobileOpen(false)} className="flex items-center gap-2 font-bold text-lg">
          <LogoMark className="size-5" />
          LLM Ops
        </Link>
        <button type="button" aria-label={t("menu")} title={t("menu")} aria-expanded={mobileOpen} aria-controls="app-navigation"
          onClick={() => setMobileOpen(!mobileOpen)} className="rounded-md p-2 hover:bg-sidebar-accent md:hidden">
          <Menu className="size-5" />
        </button>
      </div>
      <nav id="app-navigation" className={cn("min-h-0 flex-1 overflow-y-auto p-3 md:block", tight && "md:py-2", !mobileOpen && "hidden")}>
        <div className={rowGap}>
          {[undefined, "serving", "models", "people"].map(section => {
            const group = section as NavigationGroup | undefined;
            const items = visible.filter(item => item.group === group);
            if (!items.length) return null;
            const current = items.some(item => item.key === active);
            const open = !group || (override?.path === pathname && override.group === group ? !override.collapsed : current || !collapsed[group]);
            return <div key={group ?? "common"}>
              {group && <button type="button" aria-expanded={open} aria-controls={`nav-${group}`}
                onClick={() => toggle(group, open)} className={cn("mt-5 mb-2 flex w-full items-center gap-2 px-3 py-1 text-xs font-semibold text-muted-foreground", tight && "md:mt-3 md:mb-0")}>
                {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                {t(`${group}SectionLabel`)}
              </button>}
              <div id={group ? `nav-${group}` : undefined} hidden={!open} className={rowGap}>
                {items.map(item => {
                  const Icon = icons[item.key as keyof typeof icons] ?? Boxes;
                  return <Link key={item.key} href={item.href} onNavigate={() => setMobileOpen(false)} aria-current={active === item.key ? "page" : undefined}
                    className={cn("flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors", tight && "md:py-1",
                      active === item.key ? "bg-primary/10 text-primary" : "text-sidebar-foreground/70 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground")}>
                    <Icon className="size-4" />{t(item.key)}
                  </Link>;
                })}
              </div>
            </div>;
          })}
        </div>
      </nav>
      <div className={cn("shrink-0 border-t px-3 py-2 md:block", !mobileOpen && "hidden")}>
        <DropdownMenu>
          <DropdownMenuTrigger aria-label={[t("account"), me?.user_id].filter(Boolean).join(" ")} title={me?.user_id}
            className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors hover:bg-sidebar-accent data-[state=open]:bg-sidebar-accent">
            <User className="size-4 shrink-0" />
            <span className="truncate">{me?.user_id || t("account")}</span>
            <ChevronsUpDown className="ml-auto size-4 shrink-0 text-muted-foreground" />
          </DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="start" className="w-(--radix-dropdown-menu-trigger-width)">
            <ThemeToggle />
            <DropdownMenuSeparator />
            <LanguageSwitcher />
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild>
              <a href="/api/auth/logout"><LogOut />{t("logout")}</a>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </aside>
  );
}
