import { apiClient } from "./client";
import type { GuideAnswer, GuideContent } from "../types";

export const guideApi = {
  async get(): Promise<GuideContent> {
    const { data } = await apiClient.get<GuideContent>("/guide");
    return data;
  },
  /** Answers a "how do I...?" question from the user guide (RAG). */
  async ask(question: string): Promise<GuideAnswer> {
    const { data } = await apiClient.post<GuideAnswer>("/guide/ask", { question }, { timeout: 120000 });
    return data;
  },
};
