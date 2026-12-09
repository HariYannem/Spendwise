import { useState } from "react";
import { apiClient, getErrorMessage } from "../../api/client";
import type { ProposedAction, UndoStep } from "../../types";
import { ActionEditor } from "./ActionEditor";

// Only these existing endpoints can be called from a card or its Undo (the server builds the request).
const ID = "[0-9a-f-]{36}";
const ALLOWED = [
  { method: "POST", path: /^\/transactions$/ },
  { method: "PATCH", path: new RegExp(`^/transactions/${ID}$`) },
  { method: "DELETE", path: new RegExp(`^/transactions/${ID}$`) },
  { method: "POST", path: /^\/budgets$/ },
  { method: "PATCH", path: new RegExp(`^/budgets/${ID}$`) },
  { method: "DELETE", path: new RegExp(`^/budgets/${ID}$`) },
  { method: "POST", path: new RegExp(`^/goals/${ID}/contribute$`) },
  { method: "POST", path: /^\/goals$/ },
  { method: "DELETE", path: new RegExp(`^/goals/${ID}$`) },
];

type CardState = "pending" | "editing" | "saving" | "saved" | "undoing" | "undone" | "cancelled";

interface Item {
  state: CardState;
  error: string | null;
  savedId?: string; // id the save returned (e.g. the new transaction), for Undo
}

type Step = Pick<UndoStep, "method" | "path" | "body" | "idempotency_key">;

/** Send one prepared change (or its undo) to the normal API, exactly as built by the server. */
async function send(step: Step): Promise<unknown> {
  if (!ALLOWED.some((a) => a.method === step.method && a.path.test(step.path))) {
    throw new Error("This change can't be saved from here.");
  }
  const resp = await apiClient.request({
    method: step.method,
    url: step.path,
    data: step.method === "DELETE" ? undefined : step.body,
    headers: step.idempotency_key ? { "Idempotency-Key": step.idempotency_key } : undefined,
  });
  return resp.data;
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
      const data = await send(actions[i]);
      const savedId = data && typeof data === "object" && "id" in data ? String((data as { id: unknown }).id) : undefined;
      update(i, { state: "saved", savedId });
    } catch (err) {
      update(i, { state: "pending", error: getErrorMessage(err, "Couldn't save this change. Try again.") });
    }
  };

  const undoOne = async (i: number) => {
    const step = actions[i].undo;
    if (!step) return;
    const path = step.path.replace("{id}", items[i].savedId ?? "");
    update(i, { state: "undoing", error: null });
    try {
      await send({ ...step, path });
      update(i, { state: "undone" });
    } catch (err) {
      update(i, { state: "saved", error: getErrorMessage(err, "Couldn't undo this change. Try again.") });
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
  const busy = savingAll || items.some((it) => it.state === "saving" || it.state === "undoing");

  return (
    <div className="mt-2 space-y-2">
      {actions.map((action, i) => (
        <ActionCard
          key={i}
          action={action}
          item={items[i]}
          disabled={busy}
          onConfirm={() => void confirmOne(i)}
          onUndo={() => void undoOne(i)}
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
  onUndo,
  onCancel,
  onEdit,
  onEdited,
  onCloseEditor,
}: {
  action: ProposedAction;
  item: Item;
  disabled: boolean;
  onConfirm: () => void;
  onUndo: () => void;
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

  const isDelete = action.kind === "delete_transaction";
  const canEdit = action.kind !== "delete_transaction" && action.kind !== "edit_transaction";
  const tone =
    item.state === "saved" || item.state === "undoing"
      ? isDelete
        ? "border-red-200 bg-red-50"
        : "border-emerald-200 bg-emerald-50"
      : item.state === "cancelled" || item.state === "undone"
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
        {item.state === "saved" && (
          <>
            <span className={`text-sm font-medium ${isDelete ? "text-red-700" : "text-emerald-700"}`}>
              {isDelete ? "✓ Deleted" : "✓ Saved"}
            </span>
            {action.undo && (
              <button type="button" className="btn-secondary px-3 py-1 text-sm" onClick={onUndo} disabled={disabled}>
                Undo
              </button>
            )}
          </>
        )}
        {item.state === "undoing" && <span className="text-sm text-slate-500">Undoing...</span>}
        {item.state === "undone" && <span className="text-sm text-slate-500">Undone, back to how it was</span>}
        {item.state === "cancelled" && <span className="text-sm text-slate-500">Cancelled, nothing changed</span>}
        {item.state === "saving" && <span className="text-sm text-slate-500">{isDelete ? "Deleting..." : "Saving..."}</span>}
        {item.state === "pending" && (
          <>
            <button
              type="button"
              className={isDelete ? "rounded-lg bg-red-600 px-3 py-1 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50" : "btn-primary px-3 py-1 text-sm"}
              onClick={onConfirm}
              disabled={disabled}
            >
              {isDelete ? "Delete" : "Confirm"}
            </button>
            {canEdit && (
              <button type="button" className="btn-secondary px-3 py-1 text-sm" onClick={onEdit} disabled={disabled}>
                Edit
              </button>
            )}
            <button type="button" className="btn-secondary px-3 py-1 text-sm" onClick={onCancel} disabled={disabled}>
              Cancel
            </button>
          </>
        )}
      </div>
    </div>
  );
}
