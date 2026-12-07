import { useTranslations } from "next-intl";
import { groupRecipes } from "@/lib/recipe-groups";
import { FormSelectGroup, FormSelectItem } from "@/components/ui/form-select";
import type { RecipeValidationMark } from "@/types";

type Option = { id: string; name: string; hf_repo_id?: string | null; validation?: RecipeValidationMark | null };

/** Recipes as select options, grouped by model. A validated recipe says so after its label. */
export function RecipeOptions<T extends Option>({
  recipes, label,
}: { recipes: T[]; label?: (recipe: T) => string }) {
  const t = useTranslations("servingRecipes");
  return groupRecipes(recipes).flatMap(({ models }) => models.map(({ repo, recipes: variants }) => (
    <FormSelectGroup key={repo} label={repo || t("unassignedModel")}>
      {variants.map(r => <FormSelectItem key={r.id} value={r.id}>
        {`${label ? label(r) : r.name}${r.validation ? ` · ${t("validated")}` : ""}`}
      </FormSelectItem>)}
    </FormSelectGroup>
  )));
}
