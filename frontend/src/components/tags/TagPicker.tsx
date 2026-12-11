import { useId, useMemo, useState, type KeyboardEvent } from "react";
import { cleanTagName, tagKey, tagNameError } from "../../hooks/useTags";
import type { TagBrief } from "../../types";
import { TagChip } from "./TagChip";

/** A picked tag: an existing one (id set) or a new name, created when the form is saved. */
export interface PickedTag {
  id: string | null;
  name: string;
  color: string | null;
}

interface TagPickerProps {
  allTags: TagBrief[];
  value: PickedTag[];
  onChange: (tags: PickedTag[]) => void;
  max?: number;
}

const MAX_SUGGESTIONS = 6;

export function TagPicker({ allTags, value, onChange, max = 10 }: TagPickerProps) {
  const inputId = useId();
  const listId = useId();
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pickedKeys = useMemo(() => new Set(value.map((t) => tagKey(t.name))), [value]);
  const query = tagKey(text);
  const suggestions = useMemo(
    () =>
      allTags
        .filter((t) => !pickedKeys.has(tagKey(t.name)) && (!query || tagKey(t.name).includes(query)))
        .slice(0, MAX_SUGGESTIONS),
    [allTags, pickedKeys, query],
  );
  const exact = allTags.find((t) => tagKey(t.name) === query);
  const canCreate = query.length > 0 && !exact && !pickedKeys.has(query);

  const add = (tag: PickedTag) => {
    setError(null);
    if (value.length >= max) {
      setError(`A transaction can have at most ${max} tags`);
      return;
    }
    if (!pickedKeys.has(tagKey(tag.name))) onChange([...value, tag]);
    setText("");
  };

  const addTyped = () => {
    if (!query) return;
    if (exact) return add({ id: exact.id, name: exact.name, color: exact.color });
    const problem = tagNameError(text);
    if (problem) return setError(problem);
    add({ id: null, name: cleanTagName(text), color: null });
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault(); // don't submit the form
      addTyped();
    } else if (e.key === "Backspace" && !text && value.length) {
      onChange(value.slice(0, -1));
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  };

  return (
    <div className="relative">
      <div className="input flex min-h-[42px] flex-wrap items-center gap-1.5 py-1.5">
        {value.map((t) => (
          <TagChip
            key={tagKey(t.name)}
            name={t.name}
            color={t.color}
            isNew={!t.id}
            onRemove={() => onChange(value.filter((v) => tagKey(v.name) !== tagKey(t.name)))}
          />
        ))}
        <input
          id={inputId}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setOpen(true);
            setError(null);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onKeyDown={onKeyDown}
          placeholder={value.length ? "" : "e.g. goa-trip, wedding"}
          className="min-w-[8rem] flex-1 border-0 bg-transparent p-0 text-sm outline-none focus:ring-0"
          aria-label="Add a tag"
          role="combobox"
          aria-expanded={open && (suggestions.length > 0 || canCreate)}
          aria-controls={listId}
          aria-autocomplete="list"
        />
      </div>
      {open && (suggestions.length > 0 || canCreate) && (
        <ul
          id={listId}
          role="listbox"
          className="absolute z-20 mt-1 max-h-56 w-full overflow-auto rounded-lg border border-slate-200 bg-white py-1 text-sm shadow-lg"
        >
          {suggestions.map((t) => (
            <li key={t.id} role="option" aria-selected={false}>
              <button
                type="button"
                className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-slate-50"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => add({ id: t.id, name: t.name, color: t.color })}
              >
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: t.color }} aria-hidden="true" />
                {t.name}
              </button>
            </li>
          ))}
          {canCreate && (
            <li role="option" aria-selected={false}>
              <button
                type="button"
                className="w-full px-3 py-1.5 text-left text-brand-700 hover:bg-slate-50"
                onMouseDown={(e) => e.preventDefault()}
                onClick={addTyped}
              >
                Create tag “{cleanTagName(text)}”
              </button>
            </li>
          )}
        </ul>
      )}
      {error && <p className="field-error">{error}</p>}
    </div>
  );
}
