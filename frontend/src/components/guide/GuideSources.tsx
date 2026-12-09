import { Link } from "react-router";
import type { GuideSource } from "../../types";
import { Icon } from "../common/Icon";

/** Links to the user-guide sections an answer came from. */
export function GuideSources({ sources }: { sources: GuideSource[] }) {
  if (sources.length === 0) return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
      <span className="text-slate-500">From the user guide:</span>
      {sources.map((s) => (
        <Link
          key={s.section_id}
          to={s.link}
          className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-1 font-medium text-brand-700 hover:bg-slate-50"
        >
          <Icon name="book" className="h-3.5 w-3.5" />
          {s.title}
        </Link>
      ))}
    </div>
  );
}
