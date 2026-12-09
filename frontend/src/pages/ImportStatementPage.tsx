import { useState, type ChangeEvent } from "react";
import { Link } from "react-router";
import { getErrorMessage } from "../api/client";
import { importsApi, type StatementImport } from "../api/imports";
import { ActionList } from "../components/ai/ActionCard";
import { ErrorAlert, PageHeader } from "../components/common/Feedback";
import { Spinner } from "../components/common/Spinner";
import { useCurrency } from "../hooks/useCurrency";
import { formatDate } from "../utils/dates";

/** Upload a bank statement; every new row becomes a card to confirm (one by one or all at once). */
export function ImportStatementPage() {
  const { format } = useCurrency();
  const [result, setResult] = useState<StatementImport | null>(null);
  const [reading, setReading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const onFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow choosing the same file again
    if (!file) return;
    setReading(true);
    setError(null);
    setResult(null);
    try {
      setResult(await importsApi.statement(file));
    } catch (err) {
      setError(getErrorMessage(err, "Couldn't read this statement."));
    } finally {
      setReading(false);
    }
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Import bank statement"
        subtitle="Upload the CSV statement from your bank (text PDFs work too). Each new transaction becomes a card; nothing is saved until you confirm."
        actions={
          <Link to="/transactions" className="btn-secondary">
            Back to transactions
          </Link>
        }
      />

      <div className="card space-y-3">
        <label className="block">
          <span className="label">Statement file</span>
          <input type="file" accept=".csv,.txt,.pdf,text/csv,application/pdf" className="input" onChange={(e) => void onFile(e)} disabled={reading} />
        </label>
        <p className="text-xs text-slate-500">
          In your bank's net banking, download the account statement as CSV (sometimes called "Delimited" or "Excel/CSV").
          Up to 2 MB and 1,000 rows. Rows you've already added in SpendWise are skipped.
        </p>
        {reading && (
          <p className="flex items-center gap-2 text-sm text-slate-500" role="status">
            <Spinner className="h-4 w-4" /> Reading your statement...
          </p>
        )}
        <ErrorAlert message={error} />
      </div>

      {result && (
        <div className="card space-y-3">
          <div>
            <h2 className="text-base font-semibold text-slate-900">{result.file_name}</h2>
            <p className="text-sm text-slate-600">
              {result.rows_read} rows read · <strong>{result.actions.length} new</strong> to review
              {result.duplicates.length > 0 && ` · ${result.duplicates.length} already in SpendWise (skipped)`}
              {result.unreadable > 0 && ` · ${result.unreadable} couldn't be read`}
            </p>
          </div>

          {result.actions.length === 0 ? (
            <p className="text-sm text-slate-600">Nothing new to add from this file.</p>
          ) : (
            // key: a new upload starts with fresh card states
            <ActionList key={result.file_name + result.actions.length} actions={result.actions} />
          )}

          {result.duplicates.length > 0 && (
            <details className="text-sm text-slate-600">
              <summary className="cursor-pointer select-none">Skipped as already in SpendWise ({result.duplicates.length})</summary>
              <ul className="mt-1 list-disc space-y-0.5 pl-5">
                {result.duplicates.map((d, i) => (
                  <li key={i}>
                    {formatDate(d.date)} · {d.description} · {format(d.amount)} ({d.transaction_type})
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
