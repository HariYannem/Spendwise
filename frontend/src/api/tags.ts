import { apiClient } from "./client";
import type { Tag, TagCandidates, TagPayload, TagSummary } from "../types";

export const tagsApi = {
  async list(): Promise<Tag[]> {
    const { data } = await apiClient.get<Tag[]>("/tags");
    return data;
  },
  async create(payload: Partial<TagPayload> & { name: string }): Promise<Tag> {
    const { data } = await apiClient.post<Tag>("/tags", payload);
    return data;
  },
  async update(id: string, payload: Partial<TagPayload>): Promise<Tag> {
    const { data } = await apiClient.patch<Tag>(`/tags/${id}`, payload);
    return data;
  },
  async remove(id: string): Promise<void> {
    await apiClient.delete(`/tags/${id}`);
  },
  async summary(id: string): Promise<TagSummary> {
    const { data } = await apiClient.get<TagSummary>(`/tags/${id}/summary`);
    return data;
  },
  async candidates(id: string): Promise<TagCandidates> {
    const { data } = await apiClient.get<TagCandidates>(`/tags/${id}/candidates`);
    return data;
  },
  async changeTransactions(
    id: string,
    change: { add?: string[]; remove?: string[] },
  ): Promise<{ added: number; removed: number; transaction_count: number }> {
    const { data } = await apiClient.post(`/tags/${id}/transactions`, change);
    return data;
  },
};
