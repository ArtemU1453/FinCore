import type {
  PublicKeyCredentialCreationOptionsJSON,
  PublicKeyCredentialRequestOptionsJSON,
} from "./passkeys";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "/api/v1";

export type AuthStatus = {
  owner_configured: boolean;
  setup_enabled: boolean;
};

export type Currency = {
  code: string;
  name: string;
  symbol_key: string;
  minor_units: number;
};

export type Account = {
  id: string;
  name: string;
  account_type: string;
  currency_code: string;
  opening_balance_minor: number;
  balance_minor: number;
  balance_byn_minor?: number | null;
  balance_byn_rate_date?: string | null;
  balance_byn_is_manual_override?: boolean | null;
  opening_date: string;
  is_active: boolean;
  notes: string | null;
};

export type Category = {
  id: string;
  parent_id: string | null;
  name: string;
  category_type: "income" | "expense";
  icon: string | null;
  is_active: boolean;
};

export type BudgetLine = {
  category_id: string;
  category_name: string;
  limit_minor: number;
  spent_minor: number;
  remaining_minor: number;
  usage_percent: string;
};

export type Budget = {
  id: string;
  name: string;
  period_type: "monthly" | "custom";
  start_date: string;
  end_date: string;
  currency_code: string;
  total_limit_minor: number | null;
  total_spent_minor: number;
  total_remaining_minor: number | null;
  usage_percent: string | null;
  unconverted_allocations: number;
  is_complete: boolean;
  is_active: boolean;
  limits: BudgetLine[];
};

export type BudgetCreatePayload = {
  name: string;
  period_type: "monthly" | "custom";
  start_date: string;
  end_date: string;
  currency_code: string;
  total_limit_minor?: number;
  limits: Array<{ category_id: string; limit_minor: number }>;
};

export type ExchangeRate = {
  id: string;
  base_currency: string;
  quote_currency: string;
  rate: string;
  rate_date: string;
  source: string;
  is_manual_override: boolean;
  note: string | null;
  created_at: string;
};

export type ExchangeRateSyncResult = {
  provider: string;
  received: number;
  inserted: number;
  updated: number;
  skipped: number;
  latest_rate_date: string | null;
};

export type TransactionPayload = {
  transaction_type: "income" | "expense" | "transfer";
  account_id: string;
  target_account_id?: string;
  amount_minor: number;
  currency_code: string;
  category_id?: string;
  occurred_at: string;
  local_date: string;
  time_zone: string;
  description?: string;
};

export type ExchangePayload = {
  transaction_type: "fx_exchange";
  source_account_id: string;
  target_account_id: string;
  source_amount_minor: number;
  target_amount_minor: number;
  fee_amount_minor: number;
  fee_category_id?: string;
  occurred_at: string;
  local_date: string;
  time_zone: string;
  description?: string;
};

export type Transaction = {
  id: string;
  transaction_type: "income" | "expense" | "transfer" | "fx_exchange";
  status: string;
  occurred_at: string;
  local_date: string;
  time_zone: string;
  description: string | null;
  movements: Array<{
    account_id: string;
    amount_minor: number;
    currency_code: string;
  }>;
  exchange_source_amount_minor?: number | null;
  exchange_target_amount_minor?: number | null;
  exchange_rate?: string | number | null;
  exchange_fee_minor?: number;
  exchange_fee_currency_code?: string | null;
};


export type BudgetLimit = {
  category_id: string;
  category_name: string;
  limit_minor: number;
  spent_minor: number;
  remaining_minor: number;
  usage_percent: string;
};

export type Budget = {
  id: string;
  name: string;
  period_type: "monthly" | "custom";
  start_date: string;
  end_date: string;
  currency_code: string;
  total_limit_minor: number | null;
  total_spent_minor: number;
  total_remaining_minor: number | null;
  usage_percent: string | null;
  unconverted_allocations: number;
  is_complete: boolean;
  is_active: boolean;
  limits: BudgetLimit[];
};

export type BudgetPayload = {
  name: string;
  period_type: "monthly" | "custom";
  start_date: string;
  end_date: string;
  currency_code: string;
  total_limit_minor?: number;
  limits: Array<{ category_id: string; limit_minor: number }>;
};

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...init.headers,
    },
  });

  if (!response.ok) {
    let message = `Ошибка запроса: ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) message = body.detail;
    } catch {
      // Keep the HTTP status message when the response has no JSON body.
    }
    throw new ApiError(message, response.status);
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

async function downloadExport(format: "json" | "csv"): Promise<{ blob: Blob; filename: string }> {
  const path = format === "json" ? "/export/json" : "/export/transactions.csv";
  const response = await fetch(`${API_BASE}${path}`, { credentials: "include" });
  if (!response.ok) {
    let message = `Ошибка экспорта: ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) message = body.detail;
    } catch {
      // Keep the HTTP status message when the response has no JSON body.
    }
    throw new ApiError(message, response.status);
  }
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const filename = disposition.match(/filename="([^"]+)"/i)?.[1]
    ?? (format === "json" ? "fincore-backup.json" : "fincore-transactions.csv");
  return { blob: await response.blob(), filename };
}

export const api = {
  budgets: () => request<Budget[]>("/budgets"),
  createBudget: (payload: BudgetPayload) => request<Budget>("/budgets", { method: "POST", body: JSON.stringify(payload) }),
  archiveBudget: (budgetId: string) => request<void>(`/budgets/${encodeURIComponent(budgetId)}`, { method: "DELETE" }),
  downloadExport,
  exchangeRates: (asOf?: string) =>
    request<ExchangeRate[]>(`/exchange-rates${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`),
  syncExchangeRates: () =>
    request<ExchangeRateSyncResult>("/exchange-rates/sync", { method: "POST" }),
  createExchangeRateOverride: (payload: {
    base_currency: string;
    rate: string;
    rate_date: string;
    note?: string;
  }) =>
    request<ExchangeRate>("/exchange-rates/overrides", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  budgets: () => request<Budget[]>("/budgets"),
  createBudget: (payload: BudgetCreatePayload) =>
    request<Budget>("/budgets", { method: "POST", body: JSON.stringify(payload) }),
  archiveBudget: (budgetId: string) =>
    request<void>(`/budgets/${encodeURIComponent(budgetId)}`, { method: "DELETE" }),
  authStatus: () => request<AuthStatus>("/auth/status"),
  authMe: () => request<{ authenticated: boolean; owner_configured: boolean }>("/auth/me"),
  setup: (password: string) =>
    request<{ authenticated: boolean }>("/auth/setup", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  login: (password: string) =>
    request<{ authenticated: boolean }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  logout: () =>
    request<{ authenticated: boolean }>("/auth/logout", { method: "POST" }),
  currencies: () => request<Currency[]>("/currencies"),
  accounts: () => request<Account[]>("/accounts"),
  createAccount: (payload: {
    name: string;
    account_type: string;
    currency_code: string;
    opening_balance_minor: number;
    opening_date: string;
  }) =>
    request<Account>("/accounts", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  categories: () => request<Category[]>("/categories"),
  createCategory: (payload: { name: string; category_type: "income" | "expense" }) =>
    request<Category>("/categories", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  transactions: () => request<Transaction[]>("/transactions?limit=30&offset=0"),
  createExchange: (payload: ExchangePayload, idempotencyKey: string) =>
    request<Transaction>("/exchanges", {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(payload),
    }),
  createTransaction: (payload: TransactionPayload, idempotencyKey: string) =>
    request<Transaction>("/transactions", {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(payload),
    }),
  passkeyRegistrationOptions: () =>
    request<{ challenge_id: string; options: PublicKeyCredentialCreationOptionsJSON }>(
      "/auth/passkeys/registration/options",
      { method: "POST" },
    ),
  verifyPasskeyRegistration: (payload: {
    challenge_id: string;
    name: string;
    credential: Record<string, unknown>;
  }) =>
    request<{ registered: boolean; credential_id: string }>("/auth/passkeys/registration/verify", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  passkeyAuthenticationOptions: () =>
    request<{ challenge_id: string; options: PublicKeyCredentialRequestOptionsJSON }>(
      "/auth/passkeys/authentication/options",
      { method: "POST" },
    ),
  verifyPasskeyAuthentication: (payload: {
    challenge_id: string;
    credential: Record<string, unknown>;
  }) =>
    request<{ authenticated: boolean }>("/auth/passkeys/authentication/verify", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  passkeys: () =>
    request<Array<{
      credential_id: string;
      name: string;
      device_type: string;
      backed_up: boolean;
      created_at: string;
      last_used_at: string | null;
    }>>("/auth/passkeys"),
  deletePasskey: (credentialId: string) =>
    request<void>(`/auth/passkeys/${encodeURIComponent(credentialId)}`, { method: "DELETE" }),
};
