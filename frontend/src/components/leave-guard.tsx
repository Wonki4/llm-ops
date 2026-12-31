"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { leavesPage, opensHere } from "@/lib/leave-guard";

/** The part of the browser's Navigation API used here (not in TypeScript's DOM types yet). */
type Traversal = Event & {
  navigationType: string;
  destination: { url: string; key: string; sameDocument: boolean };
};
type BrowserNavigation = EventTarget & { traverseTo(key: string): { finished: Promise<unknown>; committed: Promise<unknown> } };

/**
 * Asks before the page is left while `when` is true: links anywhere on the page, the browser's back and
 * forward buttons, and (in the browser's own words) reloading or closing the tab.
 * A browser without the Navigation API goes back without asking.
 */
export function LeaveGuard({ when }: { when: boolean }) {
  const t = useTranslations("leaveGuard");
  const router = useRouter();
  // How to go on with what was stopped (null = nothing was). Once the user chose to leave, nothing is stopped any more.
  const [pending, setPending] = useState<(() => void) | null>(null);
  const leaving = useRef(false);

  useEffect(() => {
    if (!when) return;
    const ask = (go: () => void) => setPending(() => go);

    function onClick(e: MouseEvent) {
      const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>("a[href]") : null;
      if (leaving.current || !link || !opensHere(e, link) || !leavesPage(link.href, window.location.href)) return;
      e.preventDefault();
      const href = link.href;
      // The link itself is clicked again, so that whatever else it does (closing the phone's menu) happens too.
      ask(() => (link.isConnected ? link.click() : router.push(href)));
    }
    function onNavigate(event: Event) {
      const e = event as Traversal;
      if (leaving.current || e.navigationType !== "traverse" || !e.cancelable) return;
      if (!e.destination.sameDocument || !leavesPage(e.destination.url, window.location.href)) return;
      e.preventDefault();
      const { key } = e.destination;
      ask(() => {
        const { committed, finished } = navigation!.traverseTo(key);
        for (const step of [committed, finished]) step.catch(() => undefined);
      });
    }
    function onBeforeUnload(e: BeforeUnloadEvent) {
      if (!leaving.current) e.preventDefault();
    }

    const navigation = (window as { navigation?: BrowserNavigation }).navigation;
    // Before React's own listeners: a link's handler does nothing once the click is stopped.
    window.addEventListener("click", onClick, true);
    navigation?.addEventListener("navigate", onNavigate);
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      window.removeEventListener("click", onClick, true);
      navigation?.removeEventListener("navigate", onNavigate);
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [when, router]);

  function leave() {
    leaving.current = true;
    setPending(null);
    pending?.();
  }

  return (
    <Dialog open={!!pending} onOpenChange={(open) => { if (!open) setPending(null); }}>
      <DialogContent data-testid="leave-guard">
        <DialogHeader>
          <DialogTitle>{t("title")}</DialogTitle>
          <DialogDescription>{t("description")}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <DialogClose asChild><Button type="button" variant="outline">{t("stay")}</Button></DialogClose>
          <Button type="button" variant="destructive" onClick={leave}>{t("leave")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
