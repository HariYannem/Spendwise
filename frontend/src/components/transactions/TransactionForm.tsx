import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { aiApi } from "../../api/ai";
import { getErrorMessage } from "../../api/client";
import { tagsApi } from "../../api/tags";
import { useAiStatus } from "../../hooks/useAiStatus";
import { useDebounce } from "../../hooks/useDebounce";
import { tagKey } from "../../hooks/useTags";
import {
  PAYMENT_METHOD_LABELS,
  type Category,
  type CategorySuggestion,
  type ParsedTransaction,
  type PaymentMethod,
  type TagBrief,
  type Transaction,
  type TransactionPayload,
} from "../../types";
import { todayISO } from "../../utils/dates";
import { ErrorAlert } from "../common/Feedback";
import { Icon } from "../common/Icon";
import { TagPicker, type PickedTag } from "../tags/TagPicker";

// Amounts stay strings end-to-end; the backend parses them into Decimal.
export const amountSchema = z
  .string()
  .trim()
  .min(1, "Amount is required")
  .regex(/^\d{1,10}(\.\d{1,2})?$/, "Enter a valid amount with up to 2 decimal places")
  .refine((v) => Number(v) > 0, "Amount must be greater than zero");

const schema = z.object({
  transaction_type: z.enum(["income", "expense"]),
  amount: amountSchema,
  description: z.string().trim().min(1, "Description is required").max(255, "Max 255 characters"),
  category_id: z.string().min(1, "Choose a category"),
  transaction_date: z.string().min(1, "Date is required"),
  payment_method: z.string(),
  notes: z.string().max(1000, "Max 1000 characters"),
});
type FormValues = z.infer<typeof schema>;

const RECEIPT_IMAGE_TYPES = "image/jpeg,image/png,image/webp,image/gif";
const RECEIPT_PDF = "application/pdf";
const AMOUNT_RE = /^\d{1,10}(\.\d{1,2})?$/;
// A description worth reading for details: a number, a payment method or a date word.
const DETAILS_RE =
  /\d|#[\p{L}\p{N}_]|\b(upi|g ?pay|google pay|phone ?pe|bhim|paytm|cash|card|cc|net ?banking|neft|imps|rtgs|wallet|amazon pay|cheque|yesterday|today|ago|last (mon|tues|wednes|thurs|fri|satur|sun)day)\b/iu;

const HASHTAG_RE = /(^|[^\p{L}\p{N}_&])#[\p{L}\p{N}_&'-]{1,40}/gu;

/** Turn new tag names into real tags; a name someone else just created is matched instead. */
async function saveNewTags(picked: PickedTag[]): Promise<PickedTag[]> {
  if (picked.every((t) => t.id)) return picked;
  let existing: TagBrief[] | null = null;
  const out: PickedTag[] = [];
  for (const t of picked) {
    if (t.id) {
      out.push(t);
      continue;
    }
    try {
      const created = await tagsApi.create({ name: t.name });
      out.push({ id: created.id, name: created.name, color: created.color });
    } catch (err) {
      existing ??= await tagsApi.list();
      const match = existing.find((e) => tagKey(e.name) === tagKey(t.name));
      if (!match) throw err;
      out.push({ id: match.id, name: match.name, color: match.color });
    }
  }
  return out;
}

const FIELD_LABELS: Record<string, string> = { amount: "amount", date: "date", category: "category" };

interface TransactionFormProps {
  categories: Category[];
  initial?: Transaction | null;
  /** SW-22: values parsed from a sentence, used to pre-fill a new transaction. */
  prefill?: ParsedTransaction | null;
  onSubmit: (payload: TransactionPayload, idempotencyKey?: string) => Promise<void>;
  onCancel: () => void;
  /** The user's tags, offered in the tag picker. */
  tags?: TagBrief[];
  /** Called after new tags were created while saving, so lists can refresh. */
  onTagsCreated?: () => void;
}

export function TransactionForm({
  categories,
  initial,
  prefill,
  onSubmit,
  onCancel,
  tags: allTags = [],
  onTagsCreated,
}: TransactionFormProps) {
  const [error, setError] = useState<string | null>(null);
  const idempotency = useRef<{ payload: string; key: string } | null>(null);
  const [pickedTags, setPickedTags] = useState<PickedTag[]>(
    () =>
      initial?.tags.map((t) => ({ id: t.id, name: t.name, color: t.color })) ??
      prefill?.tags?.map((t) => ({ id: t.id, name: t.name, color: t.color })) ??
      [],
  );
  // #tags typed into the description become picked tags (see the description reader below).
  const addParsedTags = (found: PickedTag[]) =>
    setPickedTags((current) => {
      const keys = new Set(current.map((t) => tagKey(t.name)));
      return [...current, ...found.filter((t) => !keys.has(tagKey(t.name)))].slice(0, 10);
    });
  const ai = useAiStatus();
  const isNew = !initial;
  const prefillCategory =
    prefill?.category && categories.some((c) => c.id === prefill.category?.id) ? prefill.category.id : "";
  const {
    register,
    handleSubmit,
    watch,
    setValue,
    getValues,
    formState: { errors, isSubmitting },
  } = useForm<FormValues>({
    resolver: zodResolver(schema),
    defaultValues: {
      transaction_type: initial?.transaction_type ?? prefill?.transaction_type ?? "expense",
      amount: initial?.amount ?? prefill?.amount ?? "",
      description: initial?.description ?? prefill?.description ?? "",
      category_id: initial?.category_id ?? prefillCategory,
      transaction_date: initial?.transaction_date ?? prefill?.transaction_date ?? todayISO(),
      payment_method: initial?.payment_method ?? prefill?.payment_method ?? "",
      notes: initial?.notes ?? "",
    },
  });

  const type = watch("transaction_type");
  const description = watch("description");
  const categoryId = watch("category_id");
  const options = useMemo(() => categories.filter((c) => c.transaction_type === type), [categories, type]);

  // Clear the category if it doesn't match the newly selected type.
  useEffect(() => {
    const current = getValues("category_id");
    if (current && !options.some((o) => o.id === current)) {
      setValue("category_id", "");
    }
  }, [options, getValues, setValue]);

  // ---- SW-12: category suggestion (new transactions only) -----------------------------
  // Works without AI too: the server first looks at the user's own past transactions.
  const debouncedDescription = useDebounce(description.trim(), 600);
  const [suggestion, setSuggestion] = useState<CategorySuggestion | null>(null);

  useEffect(() => {
    if (!isNew || debouncedDescription.length < 3) {
      setSuggestion(null);
      return;
    }
    let cancelled = false;
    const { amount, payment_method } = getValues();
    aiApi
      .suggestCategory({
        description: debouncedDescription,
        transaction_type: type,
        amount: AMOUNT_RE.test(amount.trim()) ? amount.trim() : null,
        payment_method: (payment_method || null) as PaymentMethod | null,
      })
      .then((s) => {
        if (!cancelled) setSuggestion(s.category ? s : null);
      })
      .catch(() => {
        if (!cancelled) setSuggestion(null); // suggestions are optional
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedDescription, type, isNew, getValues]);

  const suggestedCategory =
    suggestion?.category && suggestion.category.id !== categoryId && options.some((o) => o.id === suggestion.category?.id)
      ? suggestion.category
      : null;

  // ---- SW-22: read details typed into the description -------------------------------------
  // "300/- auto from home to office via gpay" -> Amount 300, Payment method UPI, description
  // "Auto from Home to Office". Runs whenever the description mentions an amount, a payment
  // method or a date. Fills boxes that are empty or still hold a value SpendWise filled in
  // earlier (so changing "500" to "300" in the description updates the amount); never
  // overwrites a value the user typed. Undo restores what was typed.
  type Filled = "amount" | "payment_method" | "transaction_date";
  const [readNote, setReadNote] = useState<{ original: string; filled: Filled[] } | null>(null);
  const [mismatch, setMismatch] = useState<string | null>(null);
  const undone = useRef(new Set<string>()); // descriptions the user chose to keep as typed
  const autoFilled = useRef<Partial<Record<Filled, string>>>({}); // values SpendWise put in each box

  useEffect(() => {
    if (!isNew || prefill || !DETAILS_RE.test(debouncedDescription) || undone.current.has(debouncedDescription)) return;
    let cancelled = false;
    aiApi
      .parse(debouncedDescription)
      .then((parsed) => {
        if (cancelled || getValues("description").trim() !== debouncedDescription) return;
        const opts = { shouldValidate: true, shouldDirty: true };
        if (parsed.tags?.length) {
          addParsedTags(parsed.tags.map((t) => ({ id: t.id, name: t.name, color: t.color })));
          const withoutTags = debouncedDescription.replace(HASHTAG_RE, "$1").replace(/\s+/g, " ").trim();
          if (withoutTags) setValue("description", withoutTags, opts);
        }
        const filled: Filled[] = [];
        // A box is ours to (re)fill if it's empty/default or still holds what we put there.
        const ours = (field: Filled, current: string, empty: string) =>
          current.trim() === empty || current === autoFilled.current[field];
        const fill = (field: Filled, value: string) => {
          if (getValues(field) !== value) {
            setValue(field, value, opts);
            filled.push(field);
          }
          autoFilled.current[field] = value;
        };

        if (parsed.amount && ours("amount", getValues("amount"), "")) {
          fill("amount", parsed.amount);
          if (parsed.transaction_type !== getValues("transaction_type")) setValue("transaction_type", parsed.transaction_type, opts);
        }
        if (parsed.payment_method && ours("payment_method", getValues("payment_method"), "")) {
          fill("payment_method", parsed.payment_method);
        }
        if (parsed.transaction_date && parsed.transaction_date !== todayISO() &&
            ours("transaction_date", getValues("transaction_date"), todayISO())) {
          fill("transaction_date", parsed.transaction_date);
        }

        // Tidy the description only when the form now agrees with every detail found in it.
        const agrees =
          (!parsed.amount || getValues("amount").trim() === parsed.amount) &&
          (!parsed.payment_method || getValues("payment_method") === parsed.payment_method);
        setMismatch(
          parsed.amount && !agrees && getValues("amount").trim() !== parsed.amount
            ? `Your description says ${parsed.amount}, but Amount is ${getValues("amount").trim()}. Check which is right.`
            : null,
        );
        if (filled.length === 0) return;
        if (agrees && parsed.description && parsed.description !== debouncedDescription) {
          setValue("description", parsed.description, opts);
        }
        setReadNote((prev) => ({
          original: prev?.original ?? debouncedDescription,
          filled: [...new Set([...(prev?.filled ?? []), ...filled])],
        }));
      })
      .catch(() => {
        /* optional helper: leave the form as typed */
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedDescription, isNew, prefill, getValues, setValue]);

  const undoRead = () => {
    if (!readNote) return;
    undone.current.add(readNote.original);
    const opts = { shouldValidate: true, shouldDirty: true };
    setValue("description", readNote.original, opts);
    if (readNote.filled.includes("amount")) setValue("amount", "", opts);
    if (readNote.filled.includes("payment_method")) setValue("payment_method", "", opts);
    if (readNote.filled.includes("transaction_date")) setValue("transaction_date", todayISO(), opts);
    autoFilled.current = {};
    setReadNote(null);
    setMismatch(null);
  };
  const filledLabels = (readNote?.filled ?? []).map(
    (f) => ({ amount: "amount", payment_method: "payment method", transaction_date: "date" })[f],
  );

  // ---- SW-16: receipt scanning --------------------------------------------------------
  const fileInput = useRef<HTMLInputElement>(null);
  const [scanning, setScanning] = useState(false);
  const [scanNote, setScanNote] = useState<string | null>(null);

  const handleReceipt = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(null);
    setScanNote(null);
    setScanning(true);
    try {
      const scan = await aiApi.scanReceipt(file);
      if (!scan.readable) {
        setError(scan.message ?? "Couldn't read this receipt. Enter the details yourself.");
        return;
      }
      const opts = { shouldValidate: true, shouldDirty: true };
      setValue("transaction_type", "expense", opts);
      if (scan.amount) setValue("amount", scan.amount, opts);
      if (scan.payment_method) setValue("payment_method", scan.payment_method, opts);
      if (scan.merchant) setValue("description", scan.merchant, opts);
      if (scan.transaction_date) setValue("transaction_date", scan.transaction_date, opts);
      const scannedCategory = scan.category;
      if (scannedCategory && categories.some((c) => c.id === scannedCategory.id)) {
        setValue("category_id", scannedCategory.id, opts);
      }
      setScanNote(`Filled in from your receipt. Check the details, then save.${scan.message ? ` ${scan.message}` : ""}`);
    } catch (err) {
      setError(getErrorMessage(err, "Couldn't scan the receipt."));
    } finally {
      setScanning(false);
    }
  };

  const submit = async (values: FormValues) => {
    setError(null);
    try {
      const savedTags = await saveNewTags(pickedTags);
      if (savedTags.some((t, i) => t.id !== pickedTags[i]?.id)) {
        setPickedTags(savedTags);
        onTagsCreated?.();
      }
      const payload: TransactionPayload = {
        transaction_type: values.transaction_type,
        amount: values.amount,
        description: values.description,
        category_id: values.category_id,
        transaction_date: values.transaction_date,
        payment_method: (values.payment_method || null) as PaymentMethod | null,
        notes: values.notes.trim() || null,
        tag_ids: savedTags.map((t) => t.id as string),
      };
      let idempotencyKey: string | undefined;
      if (isNew) {
        const serialized = JSON.stringify(payload);
        if (idempotency.current?.payload !== serialized) {
          idempotency.current = { payload: serialized, key: crypto.randomUUID() };
        }
        idempotencyKey = idempotency.current.key;
      }
      await onSubmit(payload, idempotencyKey);
    } catch (err) {
      setError(getErrorMessage(err));
    }
  };

  return (
    <form onSubmit={handleSubmit(submit)} className="space-y-4" noValidate>
      <ErrorAlert message={error} />

      {prefill && (
        <p className="flex items-start gap-2 rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-700" role="status">
          <Icon name="sparkles" className="mt-0.5 h-4 w-4 shrink-0 text-brand-700" />
          <span>
            Filled in from your description. Check the details, then save.
            {prefill.missing.length > 0 && (
              <> Please add the {prefill.missing.map((m) => FIELD_LABELS[m] ?? m).join(" and ")}.</>
            )}
          </span>
        </p>
      )}

      {/* SW-35: hidden until photos can be read (Tesseract installed, SW-31); it then
          reappears by itself. PDF reading stays available in the backend. */}
      {isNew && !prefill && ai?.receipt_scanning && ai.receipt_photos && (
        <div className="rounded-lg border border-dashed border-brand-600/40 bg-brand-50 px-3 py-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-slate-700">Have a bill or receipt? Upload a photo or PDF to fill this in.</p>
            <input
              ref={fileInput}
              type="file"
              accept={`${RECEIPT_IMAGE_TYPES},${RECEIPT_PDF}`}
              className="sr-only"
              onChange={handleReceipt}
              aria-label="Receipt file"
            />
            <button type="button" className="btn-secondary" onClick={() => fileInput.current?.click()} disabled={scanning}>
              <Icon name="camera" className="h-4 w-4" />
              {scanning ? "Reading receipt..." : "Scan receipt"}
            </button>
          </div>
        </div>
      )}
      {scanNote && (
        <p className="flex items-start gap-2 rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-700" role="status">
          <Icon name="sparkles" className="mt-0.5 h-4 w-4 shrink-0 text-brand-700" />
          {scanNote}
        </p>
      )}

      <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-100 p-1" role="radiogroup" aria-label="Transaction type">
        {(["expense", "income"] as const).map((t) => (
          <label
            key={t}
            className={`cursor-pointer rounded-md py-2 text-center text-sm font-medium transition ${
              type === t ? "bg-white text-slate-900 shadow-sm" : "text-slate-500 hover:text-slate-700"
            }`}
          >
            <input type="radio" value={t} className="sr-only" {...register("transaction_type")} />
            {t === "expense" ? "Expense" : "Income"}
          </label>
        ))}
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="amount" className="label">Amount</label>
          <input id="amount" inputMode="decimal" placeholder="0.00" className={`input ${errors.amount ? "input-error" : ""}`} {...register("amount")} />
          {errors.amount && <p className="field-error">{errors.amount.message}</p>}
        </div>
        <div>
          <label htmlFor="transaction_date" className="label">Date</label>
          <input id="transaction_date" type="date" className={`input ${errors.transaction_date ? "input-error" : ""}`} {...register("transaction_date")} />
          {errors.transaction_date && <p className="field-error">{errors.transaction_date.message}</p>}
        </div>
      </div>

      <div>
        <label htmlFor="description" className="label">Description</label>
        <input id="description" placeholder="e.g. Grocery shopping" className={`input ${errors.description ? "input-error" : ""}`} {...register("description")} />
        {errors.description && <p className="field-error">{errors.description.message}</p>}
        {readNote && (
          <p className="mt-2 flex flex-wrap items-center gap-x-2 text-sm text-slate-600" aria-live="polite">
            <Icon name="sparkles" className="h-4 w-4 text-brand-700" />
            Filled in the {filledLabels.join(" and ")} from your description.
            <button type="button" className="font-medium text-brand-700 hover:underline" onClick={undoRead}>
              Undo
            </button>
          </p>
        )}
        {mismatch && (
          <p className="mt-1 flex items-start gap-2 text-sm text-[#8a5a00]" role="status">
            <Icon name="alert" className="mt-0.5 h-4 w-4 shrink-0" />
            {mismatch}
          </p>
        )}
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="category_id" className="label">Category</label>
          <select id="category_id" className={`input ${errors.category_id ? "input-error" : ""}`} {...register("category_id")}>
            <option value="">Select a category</option>
            {options.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
                {c.is_system ? "" : " (custom)"}
              </option>
            ))}
          </select>
          {errors.category_id && <p className="field-error">{errors.category_id.message}</p>}
          {suggestedCategory && (
            <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm" aria-live="polite">
              <span className="inline-flex items-center gap-1 text-slate-600">
                <Icon name="sparkles" className="h-4 w-4 text-brand-700" />
                Suggested: <span className="font-medium text-slate-900">{suggestedCategory.name}</span>
              </span>
              <span className="text-xs text-slate-500">
                {suggestion?.source === "history" ? "same as last time" : "based on your past transactions"}
              </span>
              <button
                type="button"
                className="font-medium text-brand-700 hover:underline"
                onClick={() => setValue("category_id", suggestedCategory.id, { shouldValidate: true, shouldDirty: true })}
              >
                Use
              </button>
            </div>
          )}
        </div>
        <div>
          <label htmlFor="payment_method" className="label">Payment method (optional)</label>
          <select id="payment_method" className="input" {...register("payment_method")}>
            <option value="">Not specified</option>
            {Object.entries(PAYMENT_METHOD_LABELS).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
        </div>
      </div>

      <div>
        <span className="label">Tags (optional)</span>
        <TagPicker allTags={allTags} value={pickedTags} onChange={setPickedTags} />
        <p className="mt-1 text-xs text-slate-500">
          Group spending across categories, like a trip or an event. Tip: type #goa-trip in the description.
        </p>
      </div>

      <div>
        <label htmlFor="notes" className="label">Notes (optional)</label>
        <textarea id="notes" rows={2} className={`input ${errors.notes ? "input-error" : ""}`} {...register("notes")} />
        {errors.notes && <p className="field-error">{errors.notes.message}</p>}
      </div>

      <div className="flex justify-end gap-2 pt-2">
        <button type="button" className="btn-secondary" onClick={onCancel} disabled={isSubmitting}>Cancel</button>
        <button type="submit" className="btn-primary" disabled={isSubmitting || scanning}>
          {isSubmitting ? "Saving..." : initial ? "Save changes" : "Add transaction"}
        </button>
      </div>
    </form>
  );
}
