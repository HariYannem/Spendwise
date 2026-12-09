import { useEffect, useState, type FormEvent } from "react";
import { categoriesApi } from "../../api/categories";
import { useCurrency } from "../../hooks/useCurrency";
import { PAYMENT_METHOD_LABELS, type Category, type PaymentMethod, type ProposedAction } from "../../types";
import { formatDate } from "../../utils/dates";

const AMOUNT_RE = /^\d{1,10}(\.\d{1,2})?$/;

function newKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  const hex = Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-4${hex.slice(13, 16)}-a${hex.slice(17, 20)}-${hex.slice(20)}`;
}

/**
 * Edit a prepared change before confirming it. Saving the form only updates the card; the change
 * is still saved only on Confirm, and the server validates it again then.
 */
export function ActionEditor({
  action,
  onSave,
  onClose,
}: {
  action: ProposedAction;
  onSave: (updated: ProposedAction) => void;
  onClose: () => void;
}) {
  const { format } = useCurrency();
  const body = action.body as Record<string, string | null>;
  const isTx = action.kind === "add_transaction";
  const isGoal = action.kind === "create_goal";

  const [amount, setAmount] = useState(String(body.amount ?? body.target_amount ?? ""));
  const [goalName, setGoalName] = useState(String(body.name ?? ""));
  const [goalDate, setGoalDate] = useState(String(body.target_date ?? ""));
  const [description, setDescription] = useState(String(body.description ?? ""));
  const [categoryId, setCategoryId] = useState(String(body.category_id ?? ""));
  const [date, setDate] = useState(String(body.transaction_date ?? ""));
  const [method, setMethod] = useState<string>(body.payment_method ?? "");
  const [categories, setCategories] = useState<Category[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isTx) return;
    const type = body.transaction_type === "income" ? "income" : "expense";
    categoriesApi.list(type).then(setCategories).catch(() => setError("Couldn't load your categories."));
  }, [isTx, body.transaction_type]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const amt = amount.trim().replace(/,/g, "");
    if (!AMOUNT_RE.test(amt) || Number(amt) <= 0) {
      setError("Enter an amount above 0, e.g. 450 or 450.50.");
      return;
    }
    const fixed = Number(amt).toFixed(2);

    if (isTx) {
      const desc = description.trim();
      const category = categories.find((c) => c.id === categoryId);
      if (!desc) return setError("Enter a description.");
      if (!category) return setError("Choose a category.");
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return setError("Choose a date.");
      const pm = (method || null) as PaymentMethod | null;
      onSave({
        ...action,
        body: { ...action.body, amount: fixed, description: desc, category_id: category.id, transaction_date: date, payment_method: pm },
        details: [
          `${format(fixed)} · ${desc}`,
          `${category.name} · ${formatDate(date)}${pm ? ` · ${PAYMENT_METHOD_LABELS[pm]}` : ""}`,
        ],
        // The server rejects a reused key with different details, so an edited card gets a new one.
        idempotency_key: newKey(),
      });
      return;
    }

    if (isGoal) {
      const name = goalName.trim();
      if (!name) return setError("Enter a name for the goal.");
      if (goalDate && !/^\d{4}-\d{2}-\d{2}$/.test(goalDate)) return setError("Choose a valid date.");
      const nextBody: Record<string, unknown> = { name, target_amount: fixed };
      if (goalDate) nextBody.target_date = goalDate;
      onSave({
        ...action,
        body: nextBody,
        details: [name, `Target ${format(fixed)}${goalDate ? ` by ${formatDate(goalDate)}` : ""}`],
      });
      return;
    }

    let detail = format(fixed);
    if (action.kind === "set_budget" && action.method === "PATCH") {
      detail = `${action.details[1].split("→")[0].trim()} → ${format(fixed)}`;
    } else if (action.kind === "goal_deposit") {
      detail = `+${format(fixed)}`;
    }
    // A goal deposit's Undo withdraws the same amount, so it follows the edit.
    const undo =
      action.kind === "goal_deposit" && action.undo ? { ...action.undo, body: { ...action.undo.body, amount: fixed } } : action.undo;
    onSave({ ...action, body: { ...action.body, amount: fixed }, details: [action.details[0], detail], undo });
  };

  return (
    <form onSubmit={submit} className="mt-2 space-y-2">
      <p className="font-medium text-slate-900">{isTx || isGoal ? "Edit details" : action.details[0]}</p>
      <div className={isTx || isGoal ? "grid grid-cols-1 gap-2 sm:grid-cols-2" : ""}>
        {isGoal && (
          <label className="block text-xs text-slate-600 sm:col-span-2">
            Goal name
            <input className="input mt-0.5" value={goalName} maxLength={100} onChange={(e) => setGoalName(e.target.value)} />
          </label>
        )}
        <label className="block text-xs text-slate-600">
          {isGoal ? "Target amount" : "Amount"}
          <input className="input mt-0.5" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} autoFocus />
        </label>
        {isTx && (
          <>
            <label className="block text-xs text-slate-600">
              Description
              <input className="input mt-0.5" value={description} maxLength={255} onChange={(e) => setDescription(e.target.value)} />
            </label>
            <label className="block text-xs text-slate-600">
              Category
              <select className="input mt-0.5" value={categoryId} onChange={(e) => setCategoryId(e.target.value)}>
                {categories.length === 0 && <option value={categoryId}>Loading...</option>}
                {categories.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-xs text-slate-600">
              Date
              <input className="input mt-0.5" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            </label>
            <label className="block text-xs text-slate-600 sm:col-span-2">
              Payment method
              <select className="input mt-0.5" value={method} onChange={(e) => setMethod(e.target.value)}>
                <option value="">Not specified</option>
                {(Object.keys(PAYMENT_METHOD_LABELS) as PaymentMethod[]).map((m) => (
                  <option key={m} value={m}>
                    {PAYMENT_METHOD_LABELS[m]}
                  </option>
                ))}
              </select>
            </label>
          </>
        )}
        {isGoal && (
          <label className="block text-xs text-slate-600">
            Target date (optional)
            <input className="input mt-0.5" type="date" value={goalDate} onChange={(e) => setGoalDate(e.target.value)} />
          </label>
        )}
      </div>
      {action.kind === "set_budget" && <p className="text-xs text-slate-500">To change the month, ask again with the month you want.</p>}
      {error && (
        <p className="text-xs text-red-600" role="alert">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className="btn-primary px-3 py-1 text-sm">
          Save changes
        </button>
        <button type="button" className="btn-secondary px-3 py-1 text-sm" onClick={onClose}>
          Back
        </button>
      </div>
    </form>
  );
}
