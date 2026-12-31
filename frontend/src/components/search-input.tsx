"use client";

import { useEffect, useState } from "react";
import { useDebounced } from "@/hooks/use-debounced";
import { Input } from "@/components/ui/input";

/**
 * A search that is kept in the address: `value` is what the address has, `onSearch` puts another one
 * there. The field shows what is typed and not the address, which changes a moment later: writing
 * that back into the field loses letters and takes a Korean syllable apart while it is typed.
 */
export function SearchInput({ value, onSearch, ...props }: Omit<React.ComponentProps<typeof Input>, "value" | "onChange"> & {
  value: string;
  onSearch: (text: string) => void;
}) {
  const [text, setText] = useState(value);
  const [known, setKnown] = useState(value);
  const settled = useDebounced(text.trim(), 300);
  // The address was changed by something else, such as a link or the way back.
  if (value !== known) {
    setKnown(value);
    if (value !== settled) setText(value);
  }
  useEffect(() => {
    if (settled !== value) onSearch(settled);
    // Only what is typed counts here. Another address must not bring an old text back.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settled]);
  return <Input {...props} value={text} onChange={(event) => setText(event.target.value)} />;
}
