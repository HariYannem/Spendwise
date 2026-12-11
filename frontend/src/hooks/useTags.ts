import { useMemo } from "react";
import { tagsApi } from "../api/tags";
import type { Tag } from "../types";
import { useApi } from "./useApi";

export function useTags() {
  const { data, loading, error, reload } = useApi<Tag[]>(() => tagsApi.list(), []);
  const tags = useMemo(() => data ?? [], [data]);
  return { tags, loading, error, reload };
}

/** How tags are compared, same as the server: "Goa-Trip", "goa_trip" and "goa  trip" are one tag. */
export function tagKey(name: string): string {
  return name.toLowerCase().replace(/[-_]+/g, " ").replace(/#/g, " ").split(/\s+/).filter(Boolean).join(" ");
}

/** Mirrors the server's rules so new tag names fail early with a clear message. */
export function tagNameError(name: string): string | null {
  const clean = name.replace(/#/g, " ").trim().replace(/\s+/g, " ");
  if (!clean) return "Enter a tag name";
  if (clean.length > 40) return "Tag names can be at most 40 characters";
  if (!/^[\p{L}\p{N}_&' -]+$/u.test(clean)) return "Tag names can use letters, numbers, spaces, - _ & and '";
  return null;
}

export function cleanTagName(name: string): string {
  return name.replace(/#/g, " ").trim().replace(/\s+/g, " ");
}
