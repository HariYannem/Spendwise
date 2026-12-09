import { apiClient } from "./client";
import type { MonthlyReport } from "../types";

export const reportsApi = {
  /** Email me the monthly review for a month now (sent in the background). */
  async sendMonthlyReview(month: string): Promise<{ detail: string }> {
    const { data } = await apiClient.post<{ detail: string }>("/reports/monthly-review/send", null, { params: { month } });
    return data;
  },
  async monthly(month: string): Promise<MonthlyReport> {
    const { data } = await apiClient.get<MonthlyReport>("/reports/monthly", { params: { month } });
    return data;
  },
  /** Downloads the month's transactions as a CSV file (sent with the auth header). */
  async downloadCsv(month: string): Promise<void> {
    const response = await apiClient.get<Blob>("/reports/monthly/export", {
      params: { month },
      responseType: "blob",
    });
    const url = URL.createObjectURL(response.data);
    const link = document.createElement("a");
    link.href = url;
    link.download = `spendwise-${month}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },
};
