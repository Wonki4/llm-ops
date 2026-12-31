"use client";

import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { useMutation } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { QUESTIONS, linesOf, type Questions } from "@/lib/questions";

/**
 * A question, what follows from a yes, and a button that names the deed. It stays open while that is
 * being done and shows why it failed. `typed` has to be written out first.
 */
export function ConfirmDialog({ title, lines, typed, action, stay, plain = false, pending = false, error, onConfirm, onClose }: {
  title: string; lines: ReactNode[]; typed?: { label: string; text: string }; action: string; stay?: string;
  /** Nothing is lost, so the button is not red. */
  plain?: boolean; pending?: boolean; error?: Error | null; onConfirm: () => void; onClose: () => void;
}) {
  const tc = useTranslations("common");
  const [text, setText] = useState("");
  const [asker] = useState(() => document.activeElement);
  const ready = !pending && (!typed || text.trim() === typed.text);
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
      <DialogContent
        data-testid="confirm-dialog"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          if (asker instanceof HTMLElement) asker.focus();
        }}
      >
        <form className="grid min-w-0 gap-4" onSubmit={(event) => { event.preventDefault(); if (ready) onConfirm(); }}>
          <DialogHeader className="text-left">
            <DialogTitle className="pr-6 leading-snug break-keep [overflow-wrap:anywhere]">{title}</DialogTitle>
            <DialogDescription asChild>
              {lines.length === 1 ? (
                <p className="break-keep [overflow-wrap:anywhere]">{lines[0]}</p>
              ) : (
                <ul className="list-disc space-y-1.5 pl-5 break-keep [overflow-wrap:anywhere]">
                  {lines.map((line, i) => <li key={i}>{line}</li>)}
                </ul>
              )}
            </DialogDescription>
          </DialogHeader>
          {typed && (
            <div className="space-y-1.5">
              <Label htmlFor="confirm-text">{typed.label}</Label>
              <Input id="confirm-text" autoComplete="off" spellCheck={false} placeholder={typed.text} value={text} onChange={(event) => setText(event.target.value)} />
            </div>
          )}
          {error && <p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">{error.message}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>{stay ?? tc("cancel")}</Button>
            <Button type="submit" variant={plain ? "default" : "destructive"} disabled={!ready}>
              {pending && <Loader2 className="size-3.5 animate-spin" />}
              {action}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

type Asked = { question: keyof Questions; values: Record<string, string | number>; run: () => unknown };
type Ask = <Q extends keyof Questions>(question: Q, values: Questions[Q], run: () => unknown) => void;

const AskContext = createContext<Ask>(() => {
  throw new Error("useAsk needs a ConfirmProvider");
});

/** `ask(question, values, run)`: does `run` after a yes. What `run` throws is shown in the window, which stays open. */
export const useAsk = () => useContext(AskContext);

function Question({ asked: { question, values, run }, onClose }: { asked: Asked; onClose: () => void }) {
  const t = useTranslations("ask");
  const answer = useMutation({ mutationFn: async () => run(), onSuccess: onClose });
  const say = (part: string) => t(`${question}.${part}`, values);
  const has = (part: string) => t.has(`${question}.${part}`);
  const kind = QUESTIONS[question];
  return (
    <ConfirmDialog
      title={say("title")}
      lines={[...linesOf(has, say), ...(kind === "forGood" ? [t("forGood")] : [])]}
      action={say("action")}
      stay={has("stay") ? say("stay") : undefined}
      plain={kind === "change"}
      pending={answer.isPending}
      error={answer.error}
      onConfirm={() => answer.mutate()}
      onClose={onClose}
    />
  );
}

/** Shows what `useAsk` asks. A question ends with the page it was asked on. */
export function ConfirmProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [page, setPage] = useState(pathname);
  const [asked, setAsked] = useState<Asked | null>(null);
  const ask = useCallback<Ask>((question, values, run) => setAsked({ question, values, run }), []);
  if (page !== pathname) {
    setPage(pathname);
    setAsked(null);
  }
  return (
    <AskContext value={ask}>
      {children}
      {asked && <Question asked={asked} onClose={() => setAsked(null)} />}
    </AskContext>
  );
}
