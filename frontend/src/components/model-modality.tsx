import {
  ArrowRight,
  AudioLines,
  Binary,
  FileText,
  Image as ImageIcon,
  Type,
  type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";

const MODALITY_ICONS: Record<string, LucideIcon> = {
  text: Type,
  image: ImageIcon,
  audio: AudioLines,
  pdf: FileText,
  embedding: Binary,
};

function get(obj: unknown, key: string): unknown {
  return obj && typeof obj === "object" ? (obj as Record<string, unknown>)[key] : undefined;
}

/** Derive input/output modality keys from litellm capability flags. */
export function modalitiesOf(info: unknown): { input: string[]; output: string[] } {
  const input = ["text"];
  if (get(info, "supports_vision") || get(info, "supports_embedding_image_input")) input.push("image");
  if (get(info, "supports_audio_input")) input.push("audio");
  if (get(info, "supports_pdf_input")) input.push("pdf");
  const output = get(info, "mode") === "embedding" ? ["embedding"] : ["text"];
  if (get(info, "supports_audio_output")) output.push("audio");
  return { input, output };
}

function ModalityIcons({ keys, size }: { keys: string[]; size: string }) {
  const t = useTranslations("modelDetail.modality");
  return (
    <span className="inline-flex items-center gap-1.5">
      {keys.map((k) => {
        const Icon = MODALITY_ICONS[k];
        return Icon && <Icon key={k} className={size} aria-label={t(k)}><title>{t(k)}</title></Icon>;
      })}
    </span>
  );
}

/** Input modalities → output modalities, rendered as capability icons. */
export function ModalityValue({ info, size = "size-5" }: { info: unknown; size?: string }) {
  const { input, output } = modalitiesOf(info);
  return (
    <span className="inline-flex items-center gap-2">
      <ModalityIcons keys={input} size={size} />
      <ArrowRight className="size-4 text-muted-foreground" />
      <ModalityIcons keys={output} size={size} />
    </span>
  );
}
