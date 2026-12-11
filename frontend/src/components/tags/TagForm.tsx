import { useState, type FormEvent } from "react";
import { getErrorMessage } from "../../api/client";
import { cleanTagName, tagNameError } from "../../hooks/useTags";
import type { Tag, TagPayload } from "../../types";
import { PICKER_COLORS } from "../../utils/colors";
import { ColorPicker } from "../common/ColorPicker";
import { ErrorAlert } from "../common/Feedback";

const AMOUNT_RE = /^\d{1,10}(\.\d{1,2})?$/;

interface TagFormProps {
  initial?: Tag | null;
  /** Start as a trip (the "New trip" button). */
  asTrip?: boolean;
  onSubmit: (payload: TagPayload) => Promise<void>;
  onCancel: () => void;
}

export function TagForm({ initial, asTrip = false, onSubmit, onCancel }: TagFormProps) {
  const [name, setName] = useState(initial?.name ?? "");
  const [color, setColor] = useState(initial?.color ?? (asTrip ? PICKER_COLORS[2] : PICKER_COLORS[0]));
  const [isTrip, setIsTrip] = useState(initial ? initial.is_trip : asTrip);
  const [start, setStart] = useState(initial?.start_date ?? "");
  const [end, setEnd] = useState(initial?.end_date ?? "");
  const [budget, setBudget] = useState(initial?.budget ?? "");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const validate = () => {
    const e: Record<string, string> = {};
    const nameProblem = tagNameError(name);
    if (nameProblem) e.name = nameProblem;
    if (isTrip) {
      if (!start) e.start = "Choose the first day";
      if (!end) e.end = "Choose the last day";
      if (start && end && start > end) e.end = "The last day must be on or after the first day";
      if (budget.trim() && (!AMOUNT_RE.test(budget.trim()) || Number(budget) <= 0)) e.budget = "Enter a valid amount";
    }
    setErrors(e);
    return Object.keys(e).length === 0;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!validate()) return;
    setSaving(true);
    setError(null);
    try {
      await onSubmit({
        name: cleanTagName(name),
        color,
        start_date: isTrip ? start : null,
        end_date: isTrip ? end : null,
        budget: isTrip && budget.trim() ? budget.trim() : null,
      });
    } catch (err) {
      setError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <ErrorAlert message={error} />
      <div>
        <label htmlFor="tag-name" className="label">Name</label>
        <input
          id="tag-name"
          className={`input ${errors.name ? "input-error" : ""}`}
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={isTrip ? "e.g. Goa trip" : "e.g. wedding"}
          maxLength={41}
          autoFocus
        />
        {errors.name && <p className="field-error">{errors.name}</p>}
      </div>

      <div>
        <span className="label">Colour</span>
        <ColorPicker value={color} onChange={setColor} />
      </div>

      <label className="flex items-start gap-3 rounded-lg border border-slate-200 p-3">
        <input type="checkbox" className="mt-1" checked={isTrip} onChange={(e) => setIsTrip(e.target.checked)} />
        <span>
          <span className="block text-sm font-medium text-slate-900">This is a trip</span>
          <span className="block text-xs text-slate-500">
            Add dates and an optional budget. SpendWise can then find the spending in those dates for you to tag.
          </span>
        </span>
      </label>

      {isTrip && (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <div>
            <label htmlFor="tag-start" className="label">First day</label>
            <input id="tag-start" type="date" className={`input ${errors.start ? "input-error" : ""}`} value={start} onChange={(e) => setStart(e.target.value)} />
            {errors.start && <p className="field-error">{errors.start}</p>}
          </div>
          <div>
            <label htmlFor="tag-end" className="label">Last day</label>
            <input id="tag-end" type="date" className={`input ${errors.end ? "input-error" : ""}`} value={end} min={start || undefined} onChange={(e) => setEnd(e.target.value)} />
            {errors.end && <p className="field-error">{errors.end}</p>}
          </div>
          <div>
            <label htmlFor="tag-budget" className="label">Budget (optional)</label>
            <input id="tag-budget" inputMode="decimal" placeholder="0.00" className={`input ${errors.budget ? "input-error" : ""}`} value={budget} onChange={(e) => setBudget(e.target.value)} />
            {errors.budget && <p className="field-error">{errors.budget}</p>}
          </div>
        </div>
      )}

      <div className="flex justify-end gap-2 pt-2">
        <button type="button" className="btn-secondary" onClick={onCancel} disabled={saving}>Cancel</button>
        <button type="submit" className="btn-primary" disabled={saving}>
          {saving ? "Saving..." : initial ? "Save changes" : isTrip ? "Create trip" : "Create tag"}
        </button>
      </div>
    </form>
  );
}
