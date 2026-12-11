import { useMemo, useState } from "react";
import { getErrorMessage } from "../../api/client";
import { tagsApi } from "../../api/tags";
import { useApi } from "../../hooks/useApi";
import { formatDate } from "../../utils/dates";
import { toNumber } from "../../utils/currency";
import { CategoryDot } from "../common/CategoryDot";
import { EmptyState, ErrorAlert } from "../common/Feedback";
import { PageLoader } from "../common/Spinner";

interface TripCandidatesProps {
  tagId: string;
  format: (v: string) => string;
  onDone: (added: number) => void;
  onCancel: () => void;
}

/** Expenses in a trip's dates that aren't tagged yet: tick the ones that belong to the trip. */
export function TripCandidates({ tagId, format, onDone, onCancel }: TripCandidatesProps) {
  const { data, loading, error, reload } = useApi(() => tagsApi.candidates(tagId), [tagId]);
  const [ticked, setTicked] = useState<Set<string> | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // Start with the suggested ones ticked (trip spending, not rent or bills).
  const selected = useMemo(
    () => ticked ?? new Set((data?.items ?? []).filter((c) => c.suggested).map((c) => c.transaction.id)),
    [ticked, data],
  );
  const total = (data?.items ?? [])
    .filter((c) => selected.has(c.transaction.id))
    .reduce((sum, c) => sum + toNumber(c.transaction.amount), 0);

  const toggle = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setTicked(next);
  };
  const setAll = (on: boolean) => setTicked(new Set(on ? (data?.items ?? []).map((c) => c.transaction.id) : []));

  const save = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      const result = await tagsApi.changeTransactions(tagId, { add: [...selected] });
      onDone(result.added);
    } catch (err) {
      setSaveError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  if (loading && !data) return <PageLoader />;
  if (error) return <ErrorAlert message={error} onRetry={reload} />;
  if (!data) return null;

  return (
    <div className="space-y-4">
      <p className="text-sm text-slate-600">
        Expenses from {formatDate(data.tag.start_date)} to {formatDate(data.tag.end_date)} that aren't tagged{" "}
        <span className="font-medium text-slate-900">{data.tag.name}</span> yet. Rent, bills and subscriptions start
        unticked. Check the list, then tag the ones that belong to the trip.
      </p>
      <ErrorAlert message={saveError} />
      {data.items.length === 0 ? (
        <EmptyState title="Nothing left to tag" description="Every expense in the trip's dates already has this tag." />
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="text-slate-600">
              {selected.size} of {data.items.length} selected · <span className="font-semibold text-slate-900">{format(total.toFixed(2))}</span>
            </span>
            <span className="flex gap-3">
              <button type="button" className="font-medium text-brand-700 hover:underline" onClick={() => setAll(true)}>Select all</button>
              <button type="button" className="font-medium text-brand-700 hover:underline" onClick={() => setAll(false)}>Clear</button>
            </span>
          </div>
          <ul className="max-h-[50vh] divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-200">
            {data.items.map(({ transaction: tx }) => (
              <li key={tx.id}>
                <label className="flex cursor-pointer items-center gap-3 px-3 py-2 hover:bg-slate-50">
                  <input type="checkbox" checked={selected.has(tx.id)} onChange={() => toggle(tx.id)} />
                  <span className="w-16 shrink-0 text-xs text-slate-500">{formatDate(tx.transaction_date).replace(/ \d{4}$/, "")}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-slate-900">{tx.description}</span>
                    <span className="inline-flex items-center gap-1 text-xs text-slate-500">
                      <CategoryDot color={tx.category.color} name={tx.category.name} size="sm" />
                      {tx.category.name}
                    </span>
                  </span>
                  <span className="shrink-0 text-sm font-medium text-slate-900">{format(tx.amount)}</span>
                </label>
              </li>
            ))}
          </ul>
          {data.truncated && (
            <p className="text-xs text-slate-500">Showing the first {data.items.length}. Tag these, then open this again for the rest.</p>
          )}
        </>
      )}
      <div className="flex justify-end gap-2">
        <button type="button" className="btn-secondary" onClick={onCancel} disabled={saving}>Cancel</button>
        {data.items.length > 0 && (
          <button type="button" className="btn-primary" onClick={save} disabled={saving || selected.size === 0}>
            {saving ? "Tagging..." : `Tag ${selected.size} transaction${selected.size === 1 ? "" : "s"}`}
          </button>
        )}
      </div>
    </div>
  );
}
