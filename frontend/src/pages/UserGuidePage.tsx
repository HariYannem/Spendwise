import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router";
import { getErrorMessage } from "../api/client";
import { guideApi } from "../api/guide";
import { ErrorAlert, PageHeader } from "../components/common/Feedback";
import { Icon } from "../components/common/Icon";
import { PageLoader, Spinner } from "../components/common/Spinner";
import { GuideSources } from "../components/guide/GuideSources";
import { RichText } from "../components/guide/RichText";
import { useApi } from "../hooks/useApi";
import type { GuideAnswer, GuideSection } from "../types";

const ASK_EXAMPLES = ["How do I copy budgets to next month?", "How do I export my transactions?", "What does Near limit mean?"];

function SectionCard({ section, number }: { section: GuideSection; number: number }) {
  return (
    <section id={section.id} className="card scroll-mt-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold text-slate-900">
            {number}. {section.title}
          </h2>
          <div className="mt-3 space-y-3 text-sm leading-6 text-slate-600">
            {section.paragraphs.map((p, i) => (
              <p key={i}>
                <RichText text={p} />
              </p>
            ))}
          </div>
          {section.steps.map((list) => (
            <div key={list.title} className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-4">
              <h3 className="text-sm font-semibold text-slate-900">{list.title}</h3>
              <ol className="mt-2 list-decimal space-y-1 pl-5 text-sm leading-6 text-slate-600">
                {list.items.map((item, i) => (
                  <li key={i}>
                    <RichText text={item} />
                  </li>
                ))}
              </ol>
            </div>
          ))}
        </div>
        {section.link && (
          <Link to={section.link.to} className="btn-secondary shrink-0">
            {section.link.label} <span aria-hidden="true">→</span>
          </Link>
        )}
      </div>
    </section>
  );
}

/** Ask a question about using SpendWise; answered from this guide (RAG). */
function AskTheGuide() {
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [answer, setAnswer] = useState<GuideAnswer | null>(null);
  const [error, setError] = useState<string | null>(null);

  const ask = async (text: string) => {
    const q = text.trim();
    if (!q || asking) return;
    setQuestion(q);
    setAsking(true);
    setError(null);
    try {
      setAnswer(await guideApi.ask(q));
    } catch (err) {
      setError(getErrorMessage(err, "Couldn't search the guide. Try again."));
    } finally {
      setAsking(false);
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void ask(question);
  };

  return (
    <section aria-label="Ask about SpendWise" className="card">
      <div className="flex items-center gap-2">
        <Icon name="sparkles" className="h-5 w-5 text-brand-700" />
        <h2 className="text-base font-semibold text-slate-900">Ask how to do something</h2>
      </div>
      <p className="mt-1 text-sm text-slate-500">Answers come from this guide, with a link to the right section.</p>
      <form onSubmit={onSubmit} className="mt-3 flex gap-2">
        <label htmlFor="guide-question" className="sr-only">Your question</label>
        <input
          id="guide-question"
          className="input flex-1"
          value={question}
          maxLength={500}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="e.g. How do I copy budgets to next month?"
          disabled={asking}
        />
        <button type="submit" className="btn-primary" disabled={asking || !question.trim()}>
          {asking ? <Spinner className="h-4 w-4" /> : "Ask"}
        </button>
      </form>
      {!answer && !asking && (
        <div className="mt-3 flex flex-wrap gap-2">
          {ASK_EXAMPLES.map((q) => (
            <button
              key={q}
              type="button"
              className="rounded-full border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
              onClick={() => void ask(q)}
            >
              {q}
            </button>
          ))}
        </div>
      )}
      <div className="mt-3">
        <ErrorAlert message={error} />
      </div>
      {answer && (
        <div className="mt-3 rounded-lg bg-slate-50 p-4 text-sm text-slate-800" aria-live="polite">
          <p className="whitespace-pre-wrap">{answer.answer}</p>
          <GuideSources sources={answer.sources} />
        </div>
      )}
    </section>
  );
}

export function UserGuidePage() {
  const { data: guide, loading, error, reload } = useApi(() => guideApi.get(), []);
  const location = useLocation();

  // Jump to the section in the URL (e.g. /guide#budgets) once the content has loaded.
  useEffect(() => {
    if (!guide || !location.hash) return;
    document.getElementById(location.hash.slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [guide, location.hash]);

  if (loading && !guide) return <PageLoader />;
  if (!guide) return <ErrorAlert message={error ?? "Couldn't load the user guide."} onRetry={reload} />;

  return (
    <div className="space-y-6">
      <PageHeader title={guide.title} subtitle={guide.subtitle} />

      {guide.start && (
        <div className="rounded-xl border border-brand-600/20 bg-brand-50 p-5 sm:p-6">
          <div className="flex items-start gap-3">
            <Icon name="sparkles" className="mt-1 h-5 w-5 shrink-0 text-brand-700" />
            <div>
              <h2 className="font-semibold text-slate-900">{guide.start.title}</h2>
              <p className="mt-1 text-sm leading-6 text-slate-600">
                <RichText text={guide.start.text} />
              </p>
              {guide.start.link && (
                <Link to={guide.start.link.to} className="btn-primary mt-4 inline-flex">
                  {guide.start.link.label}
                </Link>
              )}
            </div>
          </div>
        </div>
      )}

      <AskTheGuide />

      <nav aria-label="Guide contents" className="card">
        <h2 className="text-base font-semibold text-slate-900">In this guide</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          {guide.sections.map((s) => (
            <a key={s.id} href={`#${s.id}`} className="rounded-full border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">
              {s.title}
            </a>
          ))}
          {guide.faqs.length > 0 && (
            <a href="#faqs" className="rounded-full border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">
              Common questions
            </a>
          )}
        </div>
      </nav>

      {guide.sections.map((s, i) => (
        <SectionCard key={s.id} section={s} number={i + 1} />
      ))}

      {guide.faqs.length > 0 && (
        <section id="faqs" className="card scroll-mt-6">
          <h2 className="text-lg font-semibold text-slate-900">Common questions</h2>
          <div className="mt-2 divide-y divide-slate-100">
            {guide.faqs.map((f) => (
              <details key={f.id} className="py-3">
                <summary className="cursor-pointer text-sm font-medium text-slate-900">{f.question}</summary>
                <p className="mt-2 text-sm leading-6 text-slate-600">
                  <RichText text={f.answer} />
                </p>
              </details>
            ))}
          </div>
        </section>
      )}

      {guide.closing_tip && (
        <p className="px-1 text-sm text-slate-500">
          Tip: <RichText text={guide.closing_tip} />
        </p>
      )}
    </div>
  );
}
