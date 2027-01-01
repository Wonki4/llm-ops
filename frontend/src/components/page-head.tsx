"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { useTranslations } from "next-intl";

import { PageTabs, type PageTab } from "@/components/page-tabs";
import { navigation } from "@/lib/navigation";

/** The page above: one of the menu, at its own address or at one of its tabs, or any other page. */
type Above = { menu: string; href?: string } | { title: string; href: string };

type PageHeadProps = {
  /** Beside the title: a state, a role. */
  badge?: ReactNode;
  description?: ReactNode;
  /** What can be done on this page, at the right end. */
  actions?: ReactNode;
  tabs?: PageTab[];
  /** The id of the open tab. */
  tab?: string;
  /** Further lines under the description. */
  children?: ReactNode;
} & (
  | { /** The page's entry in the menu, which also gives it its name. */ menu: string; title?: undefined; back?: undefined }
  | { menu?: undefined; title: string; back: Above }
);

/** A page that could not be read keeps its head, so that its name and the way back stay. */
export function PageError({ message, title, ...head }: { message: ReactNode } & ({ menu: string; title?: undefined; back?: undefined } | { menu?: undefined; title?: string; back: Above })) {
  const t = useTranslations("common");
  return (
    <div className="space-y-6">
      <PageHead {...(head.menu ? { menu: head.menu } : { title: title ?? t("loadFailed"), back: head.back! })} />
      <p role="alert" className="text-sm text-destructive">{message}</p>
    </div>
  );
}

/** The head of every page: the way back, the title, what can be done, and the tabs. It names the browser's tab as well. */
export function PageHead({ menu, title, back, badge, description, actions, tabs, tab, children }: PageHeadProps) {
  const t = useTranslations("sidebar");
  const name = menu ? t(menu) : title!;
  const above = back && ("menu" in back
    ? { title: t(back.menu), href: back.href ?? navigation.find((x) => x.key === back.menu)!.href }
    : back);
  return (
    <header>
      <title>{[name, above?.title, "LLM Ops"].filter(Boolean).join(" · ")}</title>
      {above && (
        <Link href={above.href} className="mb-1 inline-flex max-w-full items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-3.5 shrink-0" />
          <span className="truncate">{above.title}</span>
        </Link>
      )}
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h1 className="min-w-0 text-2xl/9 font-bold [overflow-wrap:anywhere]">{name}</h1>
            {badge}
          </div>
          {description && <p className="text-sm whitespace-pre-line text-muted-foreground">{description}</p>}
          {children}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {tabs && <PageTabs className="mt-2" label={name} active={tab ?? ""} tabs={tabs} />}
    </header>
  );
}
