import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { authApi } from "../api/auth";
import { reportsApi } from "../api/reports";
import { getErrorMessage } from "../api/client";
import { CategoryManager } from "../components/categories/CategoryManager";
import { ErrorAlert, PageHeader, SuccessAlert } from "../components/common/Feedback";
import { useAuth } from "../contexts/AuthContext";
import { SUPPORTED_CURRENCIES } from "../types";

const profileSchema = z.object({
  name: z.string().trim().min(1, "Name is required").max(100),
  preferred_currency: z.string(),
});
type ProfileValues = z.infer<typeof profileSchema>;

const passwordSchema = z
  .object({
    current_password: z.string().min(1, "Enter your current password"),
    new_password: z
      .string()
      .min(8, "At least 8 characters")
      .max(128)
      .regex(/[A-Za-z]/, "Include at least one letter")
      .regex(/\d/, "Include at least one number"),
    confirm_password: z.string(),
  })
  .refine((v) => v.new_password === v.confirm_password, { message: "Passwords do not match", path: ["confirm_password"] });
type PasswordValues = z.infer<typeof passwordSchema>;

function ProfileForm() {
  const { user, setUser } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<ProfileValues>({
    resolver: zodResolver(profileSchema),
    defaultValues: { name: user?.name ?? "", preferred_currency: user?.preferred_currency ?? "INR" },
  });

  const submit = async (values: ProfileValues) => {
    setError(null);
    setSaved(null);
    try {
      const updated = await authApi.updateProfile(values);
      setUser(updated);
      setSaved("Profile updated.");
    } catch (err) {
      setError(getErrorMessage(err));
    }
  };

  return (
    <form onSubmit={handleSubmit(submit)} className="card space-y-4" noValidate>
      <h2 className="text-base font-semibold text-slate-900">Profile</h2>
      <SuccessAlert message={saved} />
      <ErrorAlert message={error} />
      <div>
        <label htmlFor="p-email" className="label">Email</label>
        <input id="p-email" className="input" value={user?.email ?? ""} disabled />
      </div>
      <div>
        <label htmlFor="p-name" className="label">Name</label>
        <input id="p-name" className={`input ${errors.name ? "input-error" : ""}`} {...register("name")} />
        {errors.name && <p className="field-error">{errors.name.message}</p>}
      </div>
      <div>
        <label htmlFor="p-currency" className="label">Preferred currency</label>
        <select id="p-currency" className="input" {...register("preferred_currency")}>
          {SUPPORTED_CURRENCIES.map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </select>
        <p className="mt-1 text-xs text-slate-500">Changes how amounts are displayed. Stored amounts are not converted.</p>
      </div>
      <button type="submit" className="btn-primary" disabled={isSubmitting}>{isSubmitting ? "Saving..." : "Save profile"}</button>
    </form>
  );
}

type NotificationSetting = "email_alerts" | "monthly_review" | "bill_reminders";

function Switch({ on, labelId, disabled, onClick }: { on: boolean; labelId: string; disabled: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-labelledby={labelId}
      disabled={disabled}
      onClick={onClick}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:opacity-60 ${
        on ? "bg-brand-700" : "bg-slate-300"
      }`}
    >
      <span className={`inline-block h-5 w-5 rounded-full bg-white shadow transition-transform ${on ? "translate-x-5" : "translate-x-0.5"}`} />
    </button>
  );
}

function lastMonth(): string {
  const d = new Date();
  d.setDate(1);
  d.setMonth(d.getMonth() - 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function NotificationsCard() {
  const { user, setUser } = useAuth();
  const [saving, setSaving] = useState<NotificationSetting | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const toggle = async (key: NotificationSetting) => {
    setSaving(key);
    setError(null);
    try {
      setUser(await authApi.updateProfile({ [key]: !(user?.[key] ?? true) }));
    } catch (err) {
      setError(getErrorMessage(err));
    } finally {
      setSaving(null);
    }
  };

  const sendReview = async () => {
    setSending(true);
    setError(null);
    setSent(null);
    try {
      setSent((await reportsApi.sendMonthlyReview(lastMonth())).detail);
    } catch (err) {
      setError(getErrorMessage(err));
    } finally {
      setSending(false);
    }
  };

  const rows: { key: NotificationSetting; title: string; text: string }[] = [
    {
      key: "email_alerts",
      title: "Budget & spending alerts",
      text: "When a budget reaches its warning level or goes over, a payment is much larger than usual, the same amount is charged twice in a day, or a regular payment's price goes up.",
    },
    {
      key: "bill_reminders",
      title: "Bill reminders",
      text: "A few days before a regular payment (rent, subscriptions, bills) is usually due.",
    },
    {
      key: "monthly_review",
      title: "Monthly review email",
      text: "On the 1st: last month's income and spending, top categories, budgets, goals, and suggested budgets for the new month.",
    },
  ];

  return (
    <div className="card space-y-4">
      <div>
        <h2 className="text-base font-semibold text-slate-900">Notifications</h2>
        <p className="mt-0.5 text-xs text-slate-500">Emails go to {user?.email}.</p>
      </div>
      <ErrorAlert message={error} />
      <SuccessAlert message={sent} />
      {rows.map((r) => (
        <div key={r.key} className="flex items-start justify-between gap-4">
          <div>
            <p id={`${r.key}-label`} className="text-sm font-medium text-slate-800">{r.title}</p>
            <p className="mt-0.5 text-xs text-slate-500">{r.text}</p>
          </div>
          <Switch on={user?.[r.key] ?? true} labelId={`${r.key}-label`} disabled={saving !== null} onClick={() => void toggle(r.key)} />
        </div>
      ))}
      <button type="button" className="btn-secondary text-sm" onClick={() => void sendReview()} disabled={sending}>
        {sending ? "Sending..." : "Send me last month's review now"}
      </button>
    </div>
  );
}

function PasswordForm() {
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<PasswordValues>({
    resolver: zodResolver(passwordSchema),
    defaultValues: { current_password: "", new_password: "", confirm_password: "" },
  });

  const submit = async (values: PasswordValues) => {
    setError(null);
    setSaved(null);
    try {
      await authApi.changePassword(values.current_password, values.new_password);
      reset();
      setSaved("Password changed.");
    } catch (err) {
      setError(getErrorMessage(err));
    }
  };

  return (
    <form onSubmit={handleSubmit(submit)} className="card space-y-4" noValidate>
      <h2 className="text-base font-semibold text-slate-900">Change password</h2>
      <SuccessAlert message={saved} />
      <ErrorAlert message={error} />
      <div>
        <label htmlFor="pw-current" className="label">Current password</label>
        <input id="pw-current" type="password" autoComplete="current-password" className={`input ${errors.current_password ? "input-error" : ""}`} {...register("current_password")} />
        {errors.current_password && <p className="field-error">{errors.current_password.message}</p>}
      </div>
      <div>
        <label htmlFor="pw-new" className="label">New password</label>
        <input id="pw-new" type="password" autoComplete="new-password" className={`input ${errors.new_password ? "input-error" : ""}`} {...register("new_password")} />
        {errors.new_password && <p className="field-error">{errors.new_password.message}</p>}
      </div>
      <div>
        <label htmlFor="pw-confirm" className="label">Confirm new password</label>
        <input id="pw-confirm" type="password" autoComplete="new-password" className={`input ${errors.confirm_password ? "input-error" : ""}`} {...register("confirm_password")} />
        {errors.confirm_password && <p className="field-error">{errors.confirm_password.message}</p>}
      </div>
      <button type="submit" className="btn-primary" disabled={isSubmitting}>{isSubmitting ? "Saving..." : "Change password"}</button>
    </form>
  );
}

export function SettingsPage() {
  return (
    <div className="space-y-6">
      <PageHeader title="Settings" subtitle="Manage your profile, security and categories" />
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <ProfileForm />
        <PasswordForm />
      </div>
      <NotificationsCard />
      <CategoryManager />
    </div>
  );
}
