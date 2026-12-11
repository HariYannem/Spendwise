// Thin typed wrapper over Playwright's APIRequestContext for the Spendwise REST API.
import type { APIRequestContext } from "@playwright/test";
import { ENV } from "./env";

export interface ApiResult<T = any> {
  status: number;
  body: T;
  text: string;
  ms: number;
}

export interface TxInput {
  category: string; // category name, e.g. "Travel"
  description?: string;
  amount?: string;
  type?: "expense" | "income";
  date?: string;
  tagIds?: string[];
  paymentMethod?: string;
}

export class ApiClient {
  private categories?: Record<string, string>;

  constructor(
    private readonly request: APIRequestContext,
    public readonly token: string | null,
    public readonly email = "",
    public readonly password = "",
  ) {}

  async call<T = any>(method: string, path: string, opts: { data?: unknown; headers?: Record<string, string>; rawBody?: string } = {}): Promise<ApiResult<T>> {
    const headers: Record<string, string> = { ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}), ...opts.headers };
    if (opts.rawBody !== undefined) headers["Content-Type"] = "application/json";
    const started = Date.now();
    const res = await this.request.fetch(`${ENV.apiUrl}${path}`, {
      method,
      headers,
      data: opts.rawBody !== undefined ? opts.rawBody : opts.data,
      failOnStatusCode: false,
    });
    const ms = Date.now() - started;
    const text = await res.text();
    let body: any = text;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      /* not JSON (e.g. CSV) */
    }
    return { status: res.status(), body, text, ms };
  }

  /** Call and require a status; the error message carries the response for the failure analysis. */
  async expect<T = any>(status: number, method: string, path: string, opts: { data?: unknown; headers?: Record<string, string> } = {}): Promise<T> {
    const r = await this.call<T>(method, path, opts);
    if (r.status !== status) throw new Error(`Expected ${status} from ${method} ${path}, got ${r.status}: ${r.text.slice(0, 300)}`);
    return r.body;
  }

  async categoryId(name: string): Promise<string> {
    if (!this.categories) {
      const list = await this.expect<{ id: string; name: string }[]>(200, "GET", "/categories");
      this.categories = Object.fromEntries(list.map((c) => [c.name, c.id]));
    }
    const id = this.categories[name];
    if (!id) throw new Error(`TEST DATA: no category named "${name}" for this user`);
    return id;
  }

  createTag(body: Record<string, unknown>) {
    return this.expect(201, "POST", "/tags", { data: body });
  }

  async txBody(t: TxInput) {
    return {
      category_id: await this.categoryId(t.category),
      description: t.description ?? `${t.category} expense`,
      amount: t.amount ?? "100.00",
      transaction_type: t.type ?? "expense",
      transaction_date: t.date ?? "2026-11-15",
      ...(t.paymentMethod ? { payment_method: t.paymentMethod } : {}),
      ...(t.tagIds ? { tag_ids: t.tagIds } : {}),
    };
  }

  async createTx(t: TxInput) {
    return this.expect(201, "POST", "/transactions", { data: await this.txBody(t) });
  }

  tagTransactions(tagId: string, add: string[] = [], remove: string[] = []) {
    return this.expect(200, "POST", `/tags/${tagId}/transactions`, { data: { add, remove } });
  }

  async ask(question: string): Promise<{ reply: string; data_used: { tool: string }[] }> {
    return this.expect(200, "POST", "/ai/chat", { data: { messages: [{ role: "user", content: question }] } });
  }
}
