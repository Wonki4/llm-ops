"use client";

// The people of an access group and those who can call a model. There can be tens of thousands,
// so they come in pages and the server looks for them.

import { useState } from "react";
import { useTranslations } from "next-intl";
import Link from "next/link";
import { Loader2, Search, UserMinus, UserPlus } from "lucide-react";
import { toast } from "sonner";

import { AddUsersDialog, RemoveUsersDialog } from "@/components/access-group-dialogs";
import { Pager } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PEOPLE_PAGE, useAccessGroupMembers, useModelPersonalUsers, useRemoveAccessGroupUsers } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import type { AccessGroup, AccessGroupPerson, PeoplePage } from "@/types";

function useSearchedPage() {
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const settled = useDebounced(search.trim(), 300);
  return {
    search,
    settled,
    page,
    setPage,
    setSearch: (text: string) => {
      setSearch(text);
      setPage(1);
    },
  };
}

interface PeopleProps<T extends AccessGroupPerson> {
  asked: ReturnType<typeof useSearchedPage>;
  query: { data?: PeoplePage<T>; isPlaceholderData: boolean; error: Error | null };
  title: string;
  action?: React.ReactNode;
  children: (person: T) => React.ReactNode;
}

function People<T extends AccessGroupPerson>({ asked, query, title, action, children }: PeopleProps<T>) {
  const t = useTranslations("accessGroups");
  const { data, isPlaceholderData, error } = query;
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / PEOPLE_PAGE));
  // The last person of the last page was taken out.
  if (data && !isPlaceholderData && asked.page > pages) asked.setPage(pages);
  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="mr-auto text-sm font-medium max-sm:w-full">{title}</h3>
        <div className="relative w-56 max-sm:w-full">
          <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input type="search" value={asked.search} onChange={(e) => asked.setSearch(e.target.value)} placeholder={t("memberFilter")} aria-label={t("memberFilter")} className="h-8 pl-8" />
        </div>
        {action}
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      )}
      {!data && !error && (
        <div aria-busy="true" className="flex justify-center py-6">
          <Loader2 className="size-5 animate-spin text-muted-foreground" />
        </div>
      )}
      {data?.users.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">{t(asked.settled ? "noMatch" : "noMembers")}</p>}
      {!!data?.users.length && (
        <ul className="divide-y rounded-md border">
          {data.users.map((person) => (
            <li key={person.user_id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm" data-testid="access-group-member">
              {children(person)}
            </li>
          ))}
        </ul>
      )}
      <Pager page={asked.page} size={PEOPLE_PAGE} total={data?.total ?? 0} onPage={asked.setPage} />
    </section>
  );
}

export function AccessGroupUsers({ group }: { group: AccessGroup }) {
  const t = useTranslations("accessGroups");
  const asked = useSearchedPage();
  const query = useAccessGroupMembers(group.name, asked.settled, asked.page);
  const remove = useRemoveAccessGroupUsers();
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState(false);

  function removeUser(userId: string) {
    if (!window.confirm(t("removeConfirm", { user: userId, name: group.name }))) return;
    remove.mutate(
      { group: group.name, user_ids: [userId] },
      {
        onSuccess: (rows) => (rows[0]?.status === "removed" ? toast.success(t("removed", { user: userId })) : toast.error(t("removeFailed"))),
        onError: (e) => toast.error(e instanceof Error ? e.message : t("removeFailed")),
      },
    );
  }

  return (
    <>
      <People
        asked={asked}
        query={query}
        title={t("usersSection", { count: group.user_count })}
        action={
          <>
            <Button size="sm" onClick={() => setAdding(true)} data-testid="access-group-add-users">
              <UserPlus className="size-3.5" />
              {t("addUsers")}
            </Button>
            <Button size="sm" variant="outline" onClick={() => setRemoving(true)} disabled={!group.user_count} data-testid="access-group-remove-users">
              <UserMinus className="size-3.5" />
              {t("removeMany")}
            </Button>
          </>
        }
      >
        {(m) => (
          <>
            <span className="font-mono text-xs">{m.user_id}</span>
            <span className="truncate text-muted-foreground">{m.display_name ?? m.email ?? ""}</span>
            <span className="flex gap-1">
              {!m.logged_in && (
                <Badge variant="outline" className="text-amber-600">
                  {t("notSignedIn")}
                </Badge>
              )}
              {m.personal_access === "all" && (
                <Badge variant="outline" title={t("allAccessHint")}>
                  {t("allAccess")}
                </Badge>
              )}
              {m.personal_key_count > 0 && <Badge variant="outline">{t("personalKeys", { count: m.personal_key_count })}</Badge>}
            </span>
            <Button size="sm" variant="ghost" className="ml-auto h-7 text-destructive hover:text-destructive" onClick={() => removeUser(m.user_id)} disabled={remove.isPending}>
              {t("remove")}
            </Button>
          </>
        )}
      </People>
      <AddUsersDialog open={adding} onOpenChange={setAdding} group={group.name} />
      <RemoveUsersDialog open={removing} onOpenChange={setRemoving} group={group.name} />
    </>
  );
}

export function ModelUsers({ model }: { model: string }) {
  const t = useTranslations("portalModels");
  const asked = useSearchedPage();
  const query = useModelPersonalUsers(model, asked.settled, asked.page);
  const way = (via: string) => (via === "direct" ? t("viaDirect") : via === "all" ? t("viaAll") : via);
  return (
    <People asked={asked} query={query} title={t("personalUsers")}>
      {(person) => (
        <>
          <Link className="font-mono text-xs underline" href={`/admin/users/${encodeURIComponent(person.user_id)}`}>
            {person.user_id}
          </Link>
          <span className="truncate text-muted-foreground">{person.display_name ?? person.email ?? ""}</span>
          <span className="ml-auto text-xs text-muted-foreground">{person.via.map(way).join(", ")}</span>
        </>
      )}
    </People>
  );
}
