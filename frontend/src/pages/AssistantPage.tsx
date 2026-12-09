import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type KeyboardEvent } from "react";
import { aiApi } from "../api/ai";
import { getErrorMessage } from "../api/client";
import { ActionList } from "../components/ai/ActionCard";
import { EmptyState, ErrorAlert, PageHeader } from "../components/common/Feedback";
import { Icon } from "../components/common/Icon";
import { PageLoader, Spinner } from "../components/common/Spinner";
import { GuideSources } from "../components/guide/GuideSources";
import { useAiStatus } from "../hooks/useAiStatus";
import type { ChatMessage, ChatResponse } from "../types";

interface Turn extends ChatMessage {
  dataUsed?: ChatResponse["data_used"];
  sources?: ChatResponse["sources"];
  answeredBy?: ChatResponse["answered_by"];
  actions?: ChatResponse["actions"];
}

const EXAMPLES = [
  "Where can I cut down costs next month?",
  "Am I spending too much on food?",
  "Can I afford a ₹15,000 phone?",
  "How much do I have left this month?",
  "Which subscriptions do I have?",
  "Give me a summary of this month",
  "How do I copy budgets to next month?",
  "Add 450 for Swiggy yesterday on UPI",
  "Set my food budget to 8000",
  "Change the Swiggy one to 500",
  "Delete the last transaction",
  "Rs.450.00 debited from A/c XX1234 on 06-12-26 to VPA swiggy@ybl",
];

/** SW-14: read-only chat assistant over the user's own data. */
export function AssistantPage() {
  const ai = useAiStatus();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  // Grow the message box with its text (pasted SMS etc.) so the whole message can be read before
  // sending; it only scrolls once it reaches about half the screen.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    const max = Math.round(window.innerHeight * 0.5);
    el.style.height = `${Math.min(el.scrollHeight + 2, max)}px`;
    el.style.overflowY = el.scrollHeight + 2 > max ? "auto" : "hidden";
  }, [input]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns, sending]);

  const send = async (text: string) => {
    const question = text.trim();
    if (!question || sending) return;
    const history: Turn[] = [...turns, { role: "user", content: question }];
    setTurns(history);
    setInput("");
    setError(null);
    setSending(true);
    try {
      const res = await aiApi.chat(history.map(({ role, content }) => ({ role, content })));
      setTurns([
        ...history,
        {
          role: "assistant",
          content: res.reply,
          dataUsed: res.data_used,
          sources: res.sources,
          answeredBy: res.answered_by,
          actions: res.actions,
        },
      ]);
    } catch (err) {
      setError(getErrorMessage(err, "The assistant couldn't answer. Try again."));
      setTurns(turns); // drop the unanswered question so it can be re-sent
      setInput(question);
    } finally {
      setSending(false);
    }
  };

  const attach = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow the same file again
    if (!file || sending) return;
    const history: Turn[] = [...turns, { role: "user", content: `📎 ${file.name}` }];
    setTurns(history);
    setError(null);
    setSending(true);
    try {
      const res = await aiApi.chatAttachment(file);
      setTurns([...history, { role: "assistant", content: res.reply, dataUsed: res.data_used, actions: res.actions }]);
    } catch (err) {
      setError(getErrorMessage(err, "Couldn't read this file. Upload a photo or PDF of the receipt."));
      setTurns(turns);
    } finally {
      setSending(false);
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void send(input);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send(input);
    }
  };

  if (ai === null) return <PageLoader />;

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Assistant"
        subtitle="Ask about your spending, budgets and goals, or how to use SpendWise. It can also prepare a transaction, budget or goal deposit for you; nothing is saved until you press Confirm."
        actions={
          turns.length > 0 && (
            <button type="button" className="btn-secondary" onClick={() => setTurns([])} disabled={sending}>
              New chat
            </button>
          )
        }
      />

      {!ai.enabled ? (
        <EmptyState
          title="The assistant isn't available right now"
          description={ai.message ?? "AI features are switched off."}
        />
      ) : (
        <div className="card flex min-h-[60vh] flex-col">
          <div className="flex-1 space-y-4 overflow-y-auto pb-4" aria-live="polite">
            {turns.length === 0 && (
              <div className="py-6 text-center">
                <Icon name="chat" className="mx-auto h-8 w-8 text-brand-700" />
                <p className="mt-2 text-sm text-slate-600">Try asking:</p>
                <div className="mt-3 flex flex-wrap justify-center gap-2">
                  {EXAMPLES.map((q) => (
                    <button key={q} type="button" className="rounded-full border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50" onClick={() => void send(q)}>
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {turns.map((t, i) => (
              <div key={i} className={`flex ${t.role === "user" ? "justify-end" : "justify-start"}`}>
                <div
                  className={`max-w-[85%] rounded-2xl px-4 py-2.5 text-sm ${
                    t.role === "user" ? "bg-brand-700 text-white" : "bg-slate-100 text-slate-900"
                  }`}
                >
                  <p className="whitespace-pre-wrap">{t.content}</p>
                  {t.answeredBy === "agent" && (
                    <p className="mt-1 text-[11px] text-slate-500" title="Answered by the AI agent, using only your own data">
                      AI answer · check important figures
                    </p>
                  )}
                  {t.actions && t.actions.length > 0 && <ActionList actions={t.actions} />}
                  {t.sources && t.sources.length > 0 && <GuideSources sources={t.sources} />}
                  {t.dataUsed && t.dataUsed.length > 0 && (
                    <details className="mt-2 text-xs text-slate-500">
                      <summary className="cursor-pointer select-none hover:text-slate-700">Data used</summary>
                      <ul className="mt-1 list-disc space-y-0.5 pl-4">
                        {t.dataUsed.map((d, j) => (
                          <li key={j}>{d.description}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
              </div>
            ))}

            {sending && (
              <div className="flex items-center gap-2 text-sm text-slate-500" role="status">
                <Spinner className="h-4 w-4" /> Looking at your data...
              </div>
            )}
            <div ref={endRef} />
          </div>

          <ErrorAlert message={error} />
          <form onSubmit={onSubmit} className="mt-3 flex items-end gap-2 border-t border-slate-100 pt-3">
            <input
              ref={fileRef}
              type="file"
              accept="image/*,application/pdf,.pdf"
              className="hidden"
              onChange={(e) => void attach(e)}
              aria-label="Attach a receipt"
            />
            <button
              type="button"
              className="btn-secondary px-3"
              onClick={() => fileRef.current?.click()}
              disabled={sending}
              title="Attach a receipt or bill (photo or PDF)"
              aria-label="Attach a receipt or bill"
            >
              <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
              </svg>
            </button>
            <label htmlFor="chat-input" className="sr-only">Your question</label>
            <textarea
              ref={inputRef}
              id="chat-input"
              rows={1}
              maxLength={4000}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Ask about your finances, paste a bank SMS, or attach a receipt..."
              className="input min-h-[42px] flex-1 resize-none leading-relaxed"
              disabled={sending}
            />
            <button type="submit" className="btn-primary" disabled={sending || !input.trim()} aria-label="Send">
              <Icon name="send" className="h-4 w-4" />
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
