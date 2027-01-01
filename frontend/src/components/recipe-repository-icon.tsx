import { Boxes } from "lucide-react";
import { ModelIcon } from "@/components/model-icon";
import { hubLogo } from "@/lib/hub-avatar-owners";

/** The logo of a Hugging Face publisher. The name of the model does not count: a fork can have that of its upstream. */
export function RecipeRepositoryIcon({ owner, size = 20 }: { owner?: string; size?: number }) {
  if (!owner) return <Boxes size={size} aria-hidden className="shrink-0 text-muted-foreground" />;
  return <ModelIcon iconUrl={hubLogo(owner)} provider="huggingface" size={size} />;
}
