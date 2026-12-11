import { Icon } from "../common/Icon";

interface TagChipProps {
  name: string;
  color?: string | null;
  /** Shown as "new" until the tag is saved. */
  isNew?: boolean;
  onRemove?: () => void;
  size?: "sm" | "md";
}

export function TagChip({ name, color, isNew, onRemove, size = "sm" }: TagChipProps) {
  const dot = color ?? "#94a3b8";
  return (
    <span
      className={`inline-flex max-w-full items-center gap-1 rounded-full border border-slate-200 bg-white font-medium text-slate-700 ${
        size === "sm" ? "px-2 py-0.5 text-xs" : "px-2.5 py-1 text-sm"
      }`}
    >
      <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: dot }} aria-hidden="true" />
      <span className="truncate">{name}</span>
      {isNew && <span className="text-[10px] font-normal text-slate-400">new</span>}
      {onRemove && (
        <button
          type="button"
          onClick={onRemove}
          className="-mr-0.5 rounded-full p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          aria-label={`Remove tag ${name}`}
        >
          <Icon name="x" className="h-3 w-3" />
        </button>
      )}
    </span>
  );
}
