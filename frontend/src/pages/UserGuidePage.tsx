import type { ReactNode } from "react";
import { Link } from "react-router";
import { PageHeader } from "../components/common/Feedback";
import { Icon } from "../components/common/Icon";

function GuideSection({
  id,
  title,
  children,
  link,
}: {
  id: string;
  title: string;
  children: ReactNode;
  link?: { to: string; label: string };
}) {
  return (
    <section id={id} className="card scroll-mt-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
          <div className="mt-3 space-y-3 text-sm leading-6 text-slate-600">{children}</div>
        </div>
        {link && (
          <Link to={link.to} className="btn-secondary shrink-0">
            {link.label} <span aria-hidden="true">→</span>
          </Link>
        )}
      </div>
    </section>
  );
}

export function UserGuidePage() {
  return (
    <div className="space-y-6">
      <PageHeader
        title="SpendWise user guide"
        subtitle="A quick guide to recording transactions, planning budgets and understanding your finances."
      />

      <div className="rounded-xl border border-brand-600/20 bg-brand-50 p-5 sm:p-6">
        <div className="flex items-start gap-3">
          <Icon name="sparkles" className="mt-1 h-5 w-5 shrink-0 text-brand-700" />
          <div>
            <h2 className="font-semibold text-slate-900">A good place to start</h2>
            <p className="mt-1 text-sm leading-6 text-slate-600">
              Add your income and expenses first. SpendWise uses your transactions to build your dashboard,
              reports, budget progress and spending insights.
            </p>
            <Link to="/transactions" className="btn-primary mt-4 inline-flex">
              Go to transactions
            </Link>
          </div>
        </div>
      </div>

      <nav aria-label="Guide contents" className="card">
        <h2 className="text-base font-semibold text-slate-900">In this guide</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          {[
            ["transactions", "Transactions"],
            ["dashboard", "Dashboard"],
            ["budgets", "Budgets"],
            ["goals", "Savings goals"],
            ["reports", "Reports"],
            ["assistant", "Assistant"],
            ["settings", "Settings"],
          ].map(([id, label]) => (
            <a key={id} href={`#${id}`} className="rounded-full border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">
              {label}
            </a>
          ))}
        </div>
      </nav>

      <GuideSection id="transactions" title="1. Record and manage transactions" link={{ to: "/transactions", label: "Open transactions" }}>
        <p>
          Select <strong>Add transaction</strong>, choose income or expense, and enter the amount, description,
          category, date and (optionally) payment method or notes. Review the details and save. You can edit or
          delete transactions later from the list.
        </p>
        <p>
          If <strong>Quick add</strong> is available, describe a payment in a sentence, such as “paid 450 for lunch
          yesterday on UPI.” It can prefill transaction details; check them before saving. Category suggestions
          are also suggestions, so confirm the category is right.
        </p>
        <p>
          If receipt scanning is enabled, use <strong>Scan receipt</strong> in the add form. Check the extracted
          amount, date and category before saving. Availability depends on your app setup.
        </p>
        <p>
          Search and filter the transaction list by details such as date, category, payment method or amount to
          find a specific entry.
        </p>
      </GuideSection>

      <GuideSection id="dashboard" title="2. Read your dashboard" link={{ to: "/dashboard", label: "Open dashboard" }}>
        <p>
          The dashboard summarizes income, expenses and spending by category, alongside recent activity, budget
          alerts and savings-goal progress. Use the month picker to view another month.
        </p>
        <p>
          Insights highlight patterns in recorded data. The month-end forecast is an estimate based on spending
          patterns, not a guarantee of future expenses.
        </p>
      </GuideSection>

      <GuideSection id="budgets" title="3. Set monthly budgets" link={{ to: "/budgets", label: "Open budgets" }}>
        <p>
          Create a budget by choosing a month, expense category and limit. SpendWise tracks spending in that
          category and shows how much is left, including alerts as you approach or exceed the limit.
        </p>
        <p>
          <strong>Suggest budgets</strong> uses recent spending to propose limits for your review. <strong>Copy last month</strong>
          brings forward budgets that do not already exist for the selected month. You can edit or delete budgets at any time.
        </p>
      </GuideSection>

      <GuideSection id="goals" title="4. Track savings goals" link={{ to: "/goals", label: "Open savings goals" }}>
        <p>
          Create a goal with a name and target amount, then use deposit or withdraw to keep its progress up to
          date. Edit the target or delete the goal from its card.
        </p>
        <p>
          Goal progress reflects what you record in SpendWise; it does not move money between bank accounts.
        </p>
      </GuideSection>

      <GuideSection id="reports" title="5. Explore reports and export data" link={{ to: "/reports", label: "Open reports" }}>
        <p>
          Choose a month to see income, expenses, net savings, daily spending, category breakdowns, top expenses,
          budget performance and a six-month trend.
        </p>
        <p>
          Select <strong>Export CSV</strong> to download that month’s transaction data. Reports reflect transactions
          recorded in SpendWise.
        </p>
      </GuideSection>

      <GuideSection id="assistant" title="6. Ask the assistant" link={{ to: "/assistant", label: "Open assistant" }}>
        <p>
          Ask questions such as “How much did I spend on food last month?”, “Am I on track with my budgets?” or
          “Where can I cut down costs?” The assistant can answer using your SpendWise data and show which data it used.
        </p>
        <p>
          The assistant is read-only: it cannot add, edit or delete transactions, budgets or goals. If it is
          unavailable, you can still manage and review your finances on the other pages.
        </p>
      </GuideSection>

      <GuideSection id="settings" title="7. Manage your profile and categories" link={{ to: "/settings", label: "Open settings" }}>
        <p>
          Settings lets you update your name, preferred currency, password and categories. Changing preferred
          currency changes how amounts are displayed; it does not convert amounts already recorded.
        </p>
        <p>
          Choose categories consistently so your budgets and spending breakdowns remain useful. Check the category
          when adding a transaction, especially when using an automatic suggestion.
        </p>
      </GuideSection>

      <p className="px-1 text-sm text-slate-500">
        Tip: Keep transactions up to date and review automatically filled details. Forecasts and insights are
        based on what has been recorded, so missing or incorrect entries can affect them.
      </p>
    </div>
  );
}
