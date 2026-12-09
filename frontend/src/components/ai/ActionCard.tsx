import { useState } from "react";
import { apiClient, getErrorMessage } from "../../api/client";
import type { ProposedAction } from "../../types";
import { ActionEditor } from "./ActionEditor";

// Only these existing endpoints can be called from a card (the server builds the request).
const ALLOWED = [
  { method: "POST", path: /^\/transactions$/ },
  { method: "POST", path: /^\/budgets$/ },
  { method: "PATCH", path: /^\/budgets\/[0-9a-f-]{36}$/ },
  { method: "POST", path: /^\/goals\/[0-9a-f-]{36}\/contribute$/ },
  { method: "POST", path: /^\/goals$/ },
];

type CardState = "pending" | "editing" | "saving" | "saved" | "cancelled";

interface Item {
  state: CardState;
  error: string | null;
}

/** Send one prepared change to the normal API, exactly as built by the server. */
async function save(action: ProposedAction): Promise<void> {
  if (!ALLOWED.some((a) => a.method === action.method && a.path.test(action.path))) {
    throw new Error("This change can't be saved from here.");
  }
  await apiClient.request({
    method: action.method,
    url: action.path,
    data: action.body,
    headers: action.idempotency_key ? { "Idempotency-Key": action.idempotency_key } : undefined,
  });
}

/**
 * Changes the assistant prepared. Nothing is saved until the user confirms: one card at a time,
 * or "Confirm all" for every card still waiting (saved one by one, in order).
 */
export function ActionList({ actions: proposed }: { actions: ProposedAction[] }) {
  const [actions, setActions] = useState<ProposedAction[]>(proposed); // edits replace entries here
  const [items, setItems] = useState<Item[]>(() => proposed.map(() => ({ state: "pending", error: null })));
  const [savingAll, setSavingAll] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);

  const update = (i: number, patch: Partial<Item>) =>
    setItems((prev) => prev.map((it, j) => (j === i ? { ...it, ...patch } : it)));

  const confirmOne = async (i: number) => {
    update(i, { state: "saving", error: null });
    try {
      await save(actions[i]);
      update(i, { state: "saved" });
    } catch (err) {
      update(i, { state: "pending", error: getErrorMessage(err, "Couldn't save this change. Try again.") });
    }
  };

  const confirmAll = async () => {
    setSavingAll(true);
    const waiting = items.map((it, i) => (it.state === "pending" ? i : -1)).filter((i) => i >= 0);
    setProgress({ done: 0, total: waiting.length });
    for (const [n, i] of waiting.entries()) {
      await confirmOne(i); // one at a time, so related changes are saved in order
      setProgress({ done: n + 1, total: waiting.length });
    }
    setSavingAll(false);
    setProgress(null);
  };

  const pending = items.filter((it) => it.state === "pending").length;
  const busy = savingAll || items.some((it) => it.state === "saving");

  return (
    <div className="mt-2 space-y-2">
      {actions.map((action, i) => (
        <ActionCard
          key={i}
          action={action}
          item={items[i]}
          disabled={busy}
          onConfirm={() => void confirmOne(i)}
          onCancel={() => update(i, { state: "cancelled", error: null })}
          onEdit={() => update(i, { state: "editing", error: null })}
          onEdited={(updated) => {
            setActions((prev) => prev.map((a, j) => (j === i ? updated : a)));
            update(i, { state: "pending" });
          }}
          onCloseEditor={() => update(i, { state: "pending" })}
        />
      ))}
      {actions.length > 1 && pending > 0 && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-xs text-slate-500">{pending} waiting</span>
          <button type="button" className="btn-primary px-3 py-1 text-sm" onClick={() => void confirmAll()} disabled={busy}>
            {savingAll && progress ? `Saving ${progress.done} of ${progress.total}...` : `Confirm all (${pending})`}
          </button>
        </div>
      )}
    </div>
  );
}

function ActionCard({
  action,
  item,
  disabled,
  onConfirm,
  onCancel,
  onEdit,
  onEdited,
  onCloseEditor,
}: {
  action: ProposedAction;
  item: Item;
  disabled: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  onEdit: () => void;
  onEdited: (updated: ProposedAction) => void;
  onCloseEditor: () => void;
}) {
  if (item.state === "editing") {
    return (
      <div className="rounded-xl border border-brand-600 bg-white px-3 py-2.5">
        <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">{action.title}</p>
        <ActionEditor action={action} onSave={onEdited} onClose={onCloseEditor} />
      </div>
    );
  }

  const tone =
    item.state === "saved"
      ? "border-emerald-200 bg-emerald-50"
      : item.state === "cancelled"
        ? "border-slate-200 bg-slate-50 opacity-60"
        : "border-slate-200 bg-white";

  return (
    <div className={`rounded-xl border px-3 py-2.5 ${tone}`}>
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">{action.title}</p>
      {action.details.map((line, i) => (
        <p key={i} className={i === 0 ? "font-medium text-slate-900" : "text-slate-600"}>
          {line}
        </p>
      ))}
      {item.error && (
        <p className="mt-1 text-xs text-red-600" role="alert">
          {item.error}
        </p>
      )}
      <div className="mt-2 flex items-center gap-2">
        {item.state === "saved" && <span className="text-sm font-medium text-emerald-700">✓ Saved</span>}
        {item.state === "cancelled" && <span className="text-sm text-slate-500">Cancelled, nothing saved</span>}
        {item.state === "saving" && <span className="text-sm text-slate-500">Saving...</span>}
        {item.state === "pending" && (
          <>
            <button type="button" className="btn-primary px-3 py-1 text-sm" onClick={onConfirm} disabled={disabled}>
              Confirm
            </button>
            <button type="button" className="btn-secondary px-3 py-1 text-sm" onClick={onEdit} disabled={disabled}>
              Edit
            </button>
            <button type="button" className="btn-secondary px-3 py-1 text-sm" onClick={onCancel} disabled={disabled}>
              Cancel
            </button>
          </>
        )}
      </div>
    </div>
  );
}
