type Nothing = Record<string, never>;

/** Everything the portal asks about before doing it, with what the words need. The words are in the messages, under `ask`. */
export interface Questions {
  deleteStorage: { name: string };
  deleteBinding: { count: number; names: string };
  deleteStack: { name: string };
  deleteCluster: { name: string };
  deleteGpuProfile: { name: string };
  deleteRecipe: { name: string };
  deleteBenchmark: { name: string };
  cancelBenchmark: Nothing;
  importLiveChanges: Nothing;
  discardLiveChanges: Nothing;
  renameEntry: { name: string };
  registerAgain: Nothing;
  unregisterDeployment: { name: string };
  unregisterServing: { name: string };
  unregisterOrphan: { name: string; checked: "yes" | "no" };
  deleteConnection: { id: string };
  deleteCatalog: { name: string };
  deletePriceRule: { when: string };
  removeInputRule: { model: string };
  deleteBudget: { id: string };
  deleteBudgets: { count: number };
  deleteUnusedBudgets: { count: number };
  endRaise: { budget: string };
  endBoost: { user: string };
  deleteGroup: { name: string; users: number; limits: "yes" | "no" };
  removeFromGroup: { user: string; group: string };
  removeMember: { user: string; team: string };
  deleteKey: { name: string };
  deleteAnnouncement: { title: string };
  discardEdit: Nothing;
}

/** "loss" takes something away, "forGood" cannot be undone either, "change" does neither. */
export const QUESTIONS: Record<keyof Questions, "change" | "loss" | "forGood"> = {
  deleteStorage: "forGood",
  deleteBinding: "forGood",
  deleteStack: "forGood",
  deleteCluster: "forGood",
  deleteGpuProfile: "forGood",
  deleteRecipe: "forGood",
  deleteBenchmark: "forGood",
  cancelBenchmark: "loss",
  importLiveChanges: "change",
  discardLiveChanges: "loss",
  renameEntry: "change",
  registerAgain: "change",
  unregisterDeployment: "loss",
  unregisterServing: "loss",
  unregisterOrphan: "loss",
  deleteConnection: "forGood",
  deleteCatalog: "forGood",
  deletePriceRule: "forGood",
  removeInputRule: "forGood",
  deleteBudget: "forGood",
  deleteBudgets: "forGood",
  deleteUnusedBudgets: "forGood",
  endRaise: "loss",
  endBoost: "loss",
  deleteGroup: "forGood",
  removeFromGroup: "loss",
  removeMember: "loss",
  deleteKey: "forGood",
  deleteAnnouncement: "forGood",
  discardEdit: "loss",
};

/** What follows from a yes: `line1`, `line2` and so on. A line that comes out empty does not apply this time. */
export function linesOf(has: (part: string) => boolean, say: (part: string) => string): string[] {
  const lines = [];
  for (let n = 1; has(`line${n}`); n++) lines.push(say(`line${n}`));
  return lines.filter(Boolean);
}
