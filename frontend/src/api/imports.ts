import { apiClient } from "./client";
import type { ProposedAction } from "../types";

export interface StatementImport {
  file_name: string;
  rows_read: number;
  /** One card per new transaction; nothing is saved until confirmed. */
  actions: ProposedAction[];
  /** Rows that match a transaction already in SpendWise. */
  duplicates: { date: string; description: string; amount: string; transaction_type: string }[];
  unreadable: number;
}

export const importsApi = {
  async statement(file: File): Promise<StatementImport> {
    const form = new FormData();
    form.append("file", file);
    const { data } = await apiClient.post<StatementImport>("/imports/statement", form, {
      headers: { "Content-Type": "multipart/form-data" },
      timeout: 120000,
    });
    return data;
  },
};
