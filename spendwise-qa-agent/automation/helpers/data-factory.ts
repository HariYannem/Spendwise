// Test data: unique throwaway users and the documented Goa-trip scenario.
import crypto from "node:crypto";
import type { APIRequestContext } from "@playwright/test";
import { ApiClient } from "./api-client";
import { QA_EMAIL_DOMAIN } from "./db";
import { ENV } from "./env";

export function uniqueEmail(label = "user") {
  return `${ENV.testUserEmailPrefix}${label}_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}@${QA_EMAIL_DOMAIN}`;
}

/** A fresh user per test keeps tests independent and parallel-safe. The password is random per run. */
export async function registerUser(request: APIRequestContext, label = "user"): Promise<ApiClient> {
  const email = uniqueEmail(label);
  const password = `Qa${crypto.randomBytes(9).toString("base64url")}9`;
  const anon = new ApiClient(request, null);
  const r = await anon.call("POST", "/auth/register", { data: { name: "QA Agent", email, password } });
  if (r.status !== 201) throw new Error(`TEST DATA: could not register a test user (${r.status}): ${r.text.slice(0, 200)}`);
  return new ApiClient(request, r.body.access_token, email, password);
}

export const GOA = { name: "Goa trip", start_date: "2026-12-19", end_date: "2026-12-30", budget: "40000.00" };

/** Goa trip (19-30 Dec, budget 40,000): 4 trip expenses (the flight never mentions Goa) and, in the same
 *  dates, untagged rent. With tagged=false the trip exists but nothing is tagged yet. */
export async function seedGoaTrip(api: ApiClient, { tagged = true } = {}) {
  const trip = await api.createTag(GOA);
  const tagIds = tagged ? [trip.id] : undefined;
  const flight = await api.createTx({ category: "Travel", description: "Flight tickets IndiGo - holiday", amount: "9859.00", date: "2026-12-19", tagIds });
  const hotel = await api.createTx({ category: "Travel", description: "Hotel booking MakeMyTrip - Goa", amount: "9805.00", date: "2026-12-27", tagIds });
  const dinner = await api.createTx({ category: "Food & Dining", description: "Beach shack dinner", amount: "2400.00", date: "2026-12-21", tagIds });
  const scooter = await api.createTx({ category: "Transportation", description: "Scooter rental", amount: "1500.00", date: "2026-12-22", tagIds });
  const rent = await api.createTx({ category: "Housing", description: "House rent", amount: "22000.00", date: "2026-12-20" });
  return { trip, flight, hotel, dinner, scooter, rent };
}
