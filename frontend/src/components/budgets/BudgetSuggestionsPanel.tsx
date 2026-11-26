import { useEffect, useState } from "react";
import { budgetsApi } from "../../api/budgets";
import { getErrorMessage } from "../../api/client";
import { useApi } from "../../hooks/useApi";
import { formatMonthLabel } from "../../utils/dates";
import { CategoryDot } from "../common/CategoryDot";
import { ErrorAlert } from "../common/Feedback";
import { PageLoader } from "../common/Spinner";

const AMOUNT_RE = /^\d{1,10}(\.\d{1,2})?$/;

interface Row {
  checked: boolean;
  amount: string;
}

interface BudgetSuggestionsPanelProps {
  month: string;
  format: (value: string | number | null | undefined) => string;
  onApplied: (result: { created: number; updated: number }) => void;
  onCancel: () => void;
}

/** SW-24: review suggested budgets (from the last 3 months of spending) and apply the chosen ones. */
export function BudgetSuggestionsPanel({ month, format, onApplied, onCancel }: BudgetSuggestionsPanelProps) {
  const { data, loading, error, reload } = useApi(() => budgetsApi.suggestions(month), [month]);
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // New categories start ticked; existing budgets start unticked so nothing is overwritten by accident.
  useEffect(() => {
    if (!data) return;
    setRows(
      Object.fromEntries(
        data.suggestions.map((s) => [s.category.id, { checked: s.current_budget === null, amount: s.suggested }]),
      ),
    );
  }, [data]);

  const update = (id: string, patch: Partial<Row>) => setRows((r) => ({ ...r, [id]: { ...r[id], ...patch } }));
  const selected = Object.entries(rows).filter(([, r]) => r.checked);
  const invalid = selected.some(([, r]) => !AMOUNT_RE.test(r.amount.trim()) || Number(r.amount) <= 0);

  const apply = async () => {
    if (selected.length === 0 || invalid) return;
    setSaving(true);
    setSaveError(null);
    try {
      const res = await budgetsApi.applySuggestions(
        month,
        selected.map(([category_id, r]) => ({ category_id, amount: r.amount.trim() })),
      );
      onApplied(res);
    } catch (err) {
      setSaveError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  if (loading && !data) return <PageLoader label="Working out suggestions..." />;

  return (
    <div className="space-y-4">
      <ErrorAlert message={error} onRetry={reload} />
      <ErrorAlert message={saveError} />

      {data && !data.available && <p className="text-sm text-slate-600">{data.reason}</p>}

      {data?.available && (
        <>
          <p className="text-sm text-slate-600">
            Based on your average monthly spending in {data.months_used.map(formatMonthLabel).join(", ")}, rounded up.
            Untick or change any amount, then apply to {formatMonthLabel(month)}.
          </p>
          <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
            {data.suggestions.map((s) => {
              const row = rows[s.category.id];
              if (!row) return null;
              const bad = row.checked && (!AMOUNT_RE.test(row.amount.trim()) || Number(row.amount) <= 0);
              const inputId = `suggest-${s.category.id}`;
              return (
                <li key={s.category.id} className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center">
                  <label className="flex flex-1 cursor-pointer items-start gap-3">
                    <input
                      type="checkbox"
                      className="mt-2 h-4 w-4 accent-brand-700"
                      checked={row.checked}
                      onChange={(e) => update(s.category.id, { checked: e.target.checked })}
                    />
                    <CategoryDot color={s.category.color} name={s.category.name} size="sm" />
                    <span className="min-w-0">
                      <span className="block text-sm font-medium text-slate-900">{s.category.name}</span>
                      <span className="block text-xs text-slate-500">
                        Average {format(s.average)} · last month {format(s.last_month)}
                        {s.current_budget !== null && <> · current budget {format(s.current_budget)}</>}
                      </span>
                    </span>
                  </label>
                  <div className="sm:w-36">
                    <label htmlFor={inputId} className="sr-only">Budget for {s.category.name}</label>
                    <input
                      id={inputId}
                      inputMode="decimal"
                      value={row.amount}
                      disabled={!row.checked}
                      onChange={(e) => update(s.category.id, { amount: e.target.value })}
                      className={`input text-right ${bad ? "input-error" : ""}`}
                    />
                  </div>
                </li>
              );
            })}
          </ul>
          {invalid && <p className="field-error">Enter a positive amount with up to 2 decimal places for each ticked category.</p>}
        </>
      )}

      <div className="flex justify-end gap-2 pt-2">
        <button type="button" className="btn-secondary" onClick={onCancel} disabled={saving}>Cancel</button>
        {data?.available && (
          <button type="button" className="btn-primary" onClick={apply} disabled={saving || selected.length === 0 || invalid}>
            {saving ? "Applying..." : `Apply ${selected.length} budget${selected.length === 1 ? "" : "s"}`}
          </button>
        )}
      </div>
    </div>
  );
}
