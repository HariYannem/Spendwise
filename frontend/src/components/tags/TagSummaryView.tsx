import { Link } from "react-router";
import { tagsApi } from "../../api/tags";
import { useApi } from "../../hooks/useApi";
import { STATUS_COLORS } from "../../utils/colors";
import { toNumber } from "../../utils/currency";
import { formatDate } from "../../utils/dates";
import { CategoryDot } from "../common/CategoryDot";
import { EmptyState, ErrorAlert } from "../common/Feedback";
import { Icon } from "../common/Icon";
import { ProgressBar } from "../common/ProgressBar";
import { PageLoader } from "../common/Spinner";

interface TagSummaryViewProps {
  tagId: string;
  /** Changes when the tag's transactions change, to reload the summary. */
  version: number;
  format: (v: string) => string;
  onFindCandidates: () => void;
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg bg-slate-50 p-3">
      <p className="text-xs font-medium text-slate-500">{label}</p>
      <p className="mt-1 text-lg font-bold text-slate-900">{value}</p>
      {hint && <p className="text-xs text-slate-500">{hint}</p>}
    </div>
  );
}

export function TagSummaryView({ tagId, version, format, onFindCandidates }: TagSummaryViewProps) {
  const { data: s, loading, error, reload } = useApi(() => tagsApi.summary(tagId), [tagId, version]);

  if (loading && !s) return <PageLoader />;
  if (error) return <ErrorAlert message={error} onRetry={reload} />;
  if (!s) return null;

  const { tag } = s;
  const over = s.budget_remaining !== null && toNumber(s.budget_remaining) < 0;
  const budgetPct = toNumber(s.budget_percent);
  const budgetColor = over ? STATUS_COLORS.exceeded : budgetPct >= 80 ? STATUS_COLORS.warning : STATUS_COLORS.ok;

  return (
    <div className="space-y-5">
      {tag.is_trip && (
        <p className="flex items-center gap-2 text-sm text-slate-600">
          <Icon name="plane" className="h-4 w-4 text-slate-400" />
          {formatDate(tag.start_date)} to {formatDate(tag.end_date)} · {s.days} day{s.days === 1 ? "" : "s"}
        </p>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Total spent" value={format(s.total_spent)} />
        <Stat label="Expenses" value={String(s.expense_count)} />
        <Stat label="Per day" value={s.days ? format(s.per_day) : "-"} hint={s.days ? `over ${s.days} days` : undefined} />
        {s.budget_remaining !== null ? (
          <Stat
            label={over ? "Over budget" : "Budget left"}
            value={format(Math.abs(toNumber(s.budget_remaining)).toFixed(2))}
            hint={`of ${format(tag.budget ?? "0")}`}
          />
        ) : (
          <Stat label="Income" value={format(s.total_income)} />
        )}
      </div>

      {s.budget_percent !== null && (
        <div className="space-y-1">
          <div className="flex justify-between text-xs text-slate-500">
            <span>Budget used</span>
            <span className="font-medium text-slate-700">{s.budget_percent}%</span>
          </div>
          <ProgressBar percent={s.budget_percent} color={budgetColor} label="Trip budget used" />
        </div>
      )}

      {s.expense_count === 0 ? (
        <EmptyState
          title="No spending tagged yet"
          description={
            tag.is_trip
              ? "Find the expenses in the trip's dates and tag the ones that belong to it."
              : "Add this tag to transactions from the add or edit form on the Transactions page."
          }
          action={
            tag.is_trip && (
              <button type="button" className="btn-primary" onClick={onFindCandidates}>
                <Icon name="plus" className="h-4 w-4" /> Add transactions from trip dates
              </button>
            )
          }
        />
      ) : (
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
          <section>
            <h3 className="mb-2 text-sm font-semibold text-slate-900">By category</h3>
            <ul className="space-y-2.5">
              {s.by_category.map((c) => (
                <li key={c.name}>
                  <div className="mb-1 flex items-center justify-between gap-2 text-sm">
                    <span className="inline-flex items-center gap-2">
                      <CategoryDot color={c.color} name={c.name} size="sm" />
                      {c.name}
                    </span>
                    <span className="font-medium text-slate-900">
                      {format(c.amount)} <span className="font-normal text-slate-500">({c.percent}%)</span>
                    </span>
                  </div>
                  <ProgressBar percent={c.percent} color={c.color} label={`${c.name} share`} />
                </li>
              ))}
            </ul>
          </section>
          <section>
            <h3 className="mb-2 text-sm font-semibold text-slate-900">Biggest expenses</h3>
            <ul className="divide-y divide-slate-100">
              {s.top_expenses.map((tx) => (
                <li key={tx.id} className="flex items-center justify-between gap-3 py-2 text-sm">
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-slate-900">{tx.description}</span>
                    <span className="text-xs text-slate-500">
                      {tx.category.name} · {formatDate(tx.transaction_date)}
                    </span>
                  </span>
                  <span className="shrink-0 font-medium text-slate-900">{format(tx.amount)}</span>
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}

      <div className="flex flex-wrap justify-end gap-2 border-t border-slate-100 pt-4">
        {tag.is_trip && s.expense_count > 0 && (
          <button type="button" className="btn-secondary" onClick={onFindCandidates}>
            <Icon name="plus" className="h-4 w-4" /> Add transactions from trip dates
          </button>
        )}
        <Link to={`/transactions?tag=${tag.id}`} className="btn-primary">
          View transactions
        </Link>
      </div>
    </div>
  );
}
