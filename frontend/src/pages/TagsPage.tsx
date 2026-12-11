import { useState } from "react";
import { getErrorMessage } from "../api/client";
import { tagsApi } from "../api/tags";
import { ConfirmDialog } from "../components/common/ConfirmDialog";
import { EmptyState, ErrorAlert, PageHeader, SuccessAlert } from "../components/common/Feedback";
import { Icon } from "../components/common/Icon";
import { Modal } from "../components/common/Modal";
import { ProgressBar } from "../components/common/ProgressBar";
import { PageLoader } from "../components/common/Spinner";
import { TagForm } from "../components/tags/TagForm";
import { TagSummaryView } from "../components/tags/TagSummaryView";
import { TripCandidates } from "../components/tags/TripCandidates";
import { useCurrency } from "../hooks/useCurrency";
import { useTags } from "../hooks/useTags";
import type { Tag, TagPayload } from "../types";
import { STATUS_COLORS } from "../utils/colors";
import { toNumber } from "../utils/currency";
import { formatDate, todayISO } from "../utils/dates";

type FormState = { tag: Tag | null; asTrip: boolean } | null;

function tripStatus(tag: Tag): { label: string; className: string } {
  const today = todayISO();
  if (tag.start_date && today < tag.start_date) return { label: "Upcoming", className: "bg-[#e8f1fc] text-[#1d5aa3]" };
  if (tag.end_date && today > tag.end_date) return { label: "Completed", className: "bg-slate-100 text-slate-600" };
  return { label: "In progress", className: "bg-[#e7f6e7] text-[#086b08]" };
}

function TagCard({
  tag,
  format,
  onOpen,
  onEdit,
  onDelete,
}: {
  tag: Tag;
  format: (v: string) => string;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const budgetPct = tag.budget ? (toNumber(tag.total_spent) / toNumber(tag.budget)) * 100 : null;
  const status = tag.is_trip ? tripStatus(tag) : null;
  return (
    <div className="card flex flex-col gap-3">
      <div className="flex items-start justify-between gap-2">
        <button type="button" onClick={onOpen} className="min-w-0 text-left">
          <span className="flex items-center gap-2">
            <span className="h-3 w-3 shrink-0 rounded-full" style={{ backgroundColor: tag.color }} aria-hidden="true" />
            <span className="truncate font-semibold text-slate-900 hover:underline">{tag.name}</span>
          </span>
          <span className="mt-0.5 block text-xs text-slate-500">
            {tag.is_trip
              ? `${formatDate(tag.start_date)} – ${formatDate(tag.end_date)}`
              : tag.first_date
                ? `${formatDate(tag.first_date)} – ${formatDate(tag.last_date)}`
                : "Not used yet"}
          </span>
        </button>
        <span className="flex shrink-0 items-center">
          {status && <span className={`mr-1 rounded-full px-2 py-0.5 text-xs font-medium ${status.className}`}>{status.label}</span>}
          <button type="button" className="btn-ghost" onClick={onEdit} aria-label={`Edit ${tag.name}`}>
            <Icon name="edit" className="h-4 w-4" />
          </button>
          <button type="button" className="btn-ghost hover:text-critical" onClick={onDelete} aria-label={`Delete ${tag.name}`}>
            <Icon name="trash" className="h-4 w-4" />
          </button>
        </span>
      </div>

      <div className="flex items-baseline justify-between gap-2">
        <span className="text-xl font-bold text-slate-900">{format(tag.total_spent)}</span>
        <span className="text-xs text-slate-500">
          {tag.transaction_count} transaction{tag.transaction_count === 1 ? "" : "s"}
        </span>
      </div>

      {budgetPct !== null && tag.budget && (
        <div className="space-y-1">
          <ProgressBar
            percent={budgetPct}
            color={budgetPct > 100 ? STATUS_COLORS.exceeded : budgetPct >= 80 ? STATUS_COLORS.warning : STATUS_COLORS.ok}
            label={`${tag.name} budget used`}
          />
          <p className="text-xs text-slate-500">
            {budgetPct > 100
              ? `${format((toNumber(tag.total_spent) - toNumber(tag.budget)).toFixed(2))} over the ${format(tag.budget)} budget`
              : `${format((toNumber(tag.budget) - toNumber(tag.total_spent)).toFixed(2))} left of ${format(tag.budget)}`}
          </p>
        </div>
      )}

      <button type="button" className="btn-secondary mt-auto w-full justify-center" onClick={onOpen}>
        View summary
      </button>
    </div>
  );
}

export function TagsPage() {
  const { format } = useCurrency();
  const { tags, loading, error, reload } = useTags();

  const [form, setForm] = useState<FormState>(null);
  const [viewing, setViewing] = useState<Tag | null>(null);
  const [findingFor, setFindingFor] = useState<Tag | null>(null);
  const [summaryVersion, setSummaryVersion] = useState(0);
  const [deleting, setDeleting] = useState<Tag | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const trips = tags.filter((t) => t.is_trip);
  const plain = tags.filter((t) => !t.is_trip);

  const handleSubmit = async (payload: TagPayload) => {
    if (form?.tag) {
      await tagsApi.update(form.tag.id, payload);
      setNotice(`Saved ${payload.name}.`);
    } else {
      const created = await tagsApi.create(payload);
      setNotice(
        created.is_trip
          ? `Created ${created.name}. Open it and use "Add transactions from trip dates" to tag what you spent.`
          : `Created ${created.name}. Add it to transactions from the add or edit form.`,
      );
    }
    setForm(null);
    reload();
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    setBusy(true);
    setActionError(null);
    try {
      await tagsApi.remove(deleting.id);
      setNotice(`Deleted ${deleting.name}. Its transactions are kept.`);
      setDeleting(null);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const renderGrid = (items: Tag[]) => (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
      {items.map((t) => (
        <TagCard
          key={t.id}
          tag={t}
          format={format}
          onOpen={() => setViewing(t)}
          onEdit={() => setForm({ tag: t, asTrip: t.is_trip })}
          onDelete={() => setDeleting(t)}
        />
      ))}
    </div>
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title="Tags & trips"
        subtitle="Group spending across categories, like a holiday, a wedding or a project, and see what it really cost"
        actions={
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary" onClick={() => setForm({ tag: null, asTrip: false })}>
              <Icon name="tag" className="h-4 w-4" /> New tag
            </button>
            <button type="button" className="btn-primary" onClick={() => setForm({ tag: null, asTrip: true })}>
              <Icon name="plane" className="h-4 w-4" /> New trip
            </button>
          </div>
        }
      />

      <SuccessAlert message={notice} />
      <ErrorAlert message={actionError} />
      <ErrorAlert message={error} onRetry={reload} />

      {loading && tags.length === 0 ? (
        <PageLoader />
      ) : tags.length === 0 ? (
        <EmptyState
          title="No tags or trips yet"
          description="Create a trip with its dates and budget, then tag the spending that belongs to it. You can also tag transactions as you add them, or type #goa-trip in quick add."
          action={
            <button type="button" className="btn-primary" onClick={() => setForm({ tag: null, asTrip: true })}>
              <Icon name="plane" className="h-4 w-4" /> New trip
            </button>
          }
        />
      ) : (
        <>
          {trips.length > 0 && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold tracking-wide text-slate-500 uppercase">Trips</h2>
              {renderGrid(trips)}
            </section>
          )}
          {plain.length > 0 && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold tracking-wide text-slate-500 uppercase">Tags</h2>
              {renderGrid(plain)}
            </section>
          )}
        </>
      )}

      <Modal
        open={form !== null}
        title={form?.tag ? `Edit ${form.tag.name}` : form?.asTrip ? "New trip" : "New tag"}
        onClose={() => setForm(null)}
      >
        {form && (
          <TagForm
            key={form.tag?.id ?? (form.asTrip ? "new-trip" : "new-tag")}
            initial={form.tag}
            asTrip={form.asTrip}
            onSubmit={handleSubmit}
            onCancel={() => setForm(null)}
          />
        )}
      </Modal>

      <Modal open={viewing !== null && findingFor === null} title={viewing?.name ?? ""} onClose={() => setViewing(null)} size="lg">
        {viewing && (
          <TagSummaryView
            tagId={viewing.id}
            version={summaryVersion}
            format={format}
            onFindCandidates={() => setFindingFor(viewing)}
          />
        )}
      </Modal>

      <Modal
        open={findingFor !== null}
        title={`Add transactions to ${findingFor?.name ?? ""}`}
        onClose={() => setFindingFor(null)}
        size="lg"
      >
        {findingFor && (
          <TripCandidates
            tagId={findingFor.id}
            format={format}
            onCancel={() => setFindingFor(null)}
            onDone={(added) => {
              setNotice(`Tagged ${added} transaction${added === 1 ? "" : "s"} as ${findingFor.name}.`);
              setFindingFor(null);
              setSummaryVersion((v) => v + 1);
              reload();
            }}
          />
        )}
      </Modal>

      <ConfirmDialog
        open={deleting !== null}
        title={deleting?.is_trip ? "Delete trip" : "Delete tag"}
        message={`Delete "${deleting?.name ?? ""}"? It's removed from ${deleting?.transaction_count ?? 0} transaction(s); the transactions themselves are kept.`}
        loading={busy}
        onConfirm={confirmDelete}
        onCancel={() => setDeleting(null)}
      />
    </div>
  );
}
