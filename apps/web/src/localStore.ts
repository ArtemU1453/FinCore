import type {
  Account,
  Analytics,
  Budget,
  Category,
  Currency,
  ExchangePayload,
  ExchangeRate,
  Receipt,
  Transaction,
  TransactionPayload,
} from "./api";

export type PendingTransaction = {
  idempotencyKey: string;
  payload: TransactionPayload | ExchangePayload;
  createdAt: number;
  attempts: number;
  lastError?: string;
};

type CacheMap = {
  accounts: Account[];
  currencies: Currency[];
  categories: Category[];
  transactions: Transaction[];
  exchangeRates: ExchangeRate[];
  budgets: Budget[];
  analytics: Analytics;
  receipts: Receipt[];
};

type CacheRecord = {
  key: keyof CacheMap;
  value: CacheMap[keyof CacheMap];
  updatedAt: number;
};

const DATABASE_NAME = "fincore-local";
const DATABASE_VERSION = 2;
let databasePromise: Promise<IDBDatabase> | null = null;

function openDatabase(): Promise<IDBDatabase> {
  if (databasePromise) return databasePromise;
  databasePromise = new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains("cache")) {
        database.createObjectStore("cache", { keyPath: "key" });
      }
      if (!database.objectStoreNames.contains("pendingTransactions")) {
        database.createObjectStore("pendingTransactions", { keyPath: "idempotencyKey" });
      }
      if (!database.objectStoreNames.contains("syncMeta")) {
        database.createObjectStore("syncMeta", { keyPath: "key" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Не удалось открыть локальную базу."));
  });
  return databasePromise;
}

function transactionDone(transaction: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error ?? new Error("Ошибка локальной базы."));
    transaction.onabort = () => reject(transaction.error ?? new Error("Операция локальной базы отменена."));
  });
}

export async function setCache<K extends keyof CacheMap>(
  key: K,
  value: CacheMap[K],
): Promise<void> {
  const database = await openDatabase();
  const transaction = database.transaction("cache", "readwrite");
  transaction.objectStore("cache").put({ key, value, updatedAt: Date.now() } satisfies CacheRecord);
  await transactionDone(transaction);
}

export async function getCache<K extends keyof CacheMap>(key: K): Promise<CacheMap[K] | null> {
  const database = await openDatabase();
  const transaction = database.transaction("cache", "readonly");
  const request = transaction.objectStore("cache").get(key);
  const record = await new Promise<CacheRecord | undefined>((resolve, reject) => {
    request.onsuccess = () => resolve(request.result as CacheRecord | undefined);
    request.onerror = () => reject(request.error);
  });
  await transactionDone(transaction);
  return record ? (record.value as CacheMap[K]) : null;
}

export async function enqueueTransaction(item: PendingTransaction): Promise<void> {
  const database = await openDatabase();
  const transaction = database.transaction("pendingTransactions", "readwrite");
  transaction.objectStore("pendingTransactions").put(item);
  await transactionDone(transaction);
}

export async function listPendingTransactions(): Promise<PendingTransaction[]> {
  const database = await openDatabase();
  const transaction = database.transaction("pendingTransactions", "readonly");
  const request = transaction.objectStore("pendingTransactions").getAll();
  const records = await new Promise<PendingTransaction[]>((resolve, reject) => {
    request.onsuccess = () => resolve(request.result as PendingTransaction[]);
    request.onerror = () => reject(request.error);
  });
  await transactionDone(transaction);
  return records.sort((a, b) => a.createdAt - b.createdAt);
}

export async function removePendingTransaction(idempotencyKey: string): Promise<void> {
  const database = await openDatabase();
  const transaction = database.transaction("pendingTransactions", "readwrite");
  transaction.objectStore("pendingTransactions").delete(idempotencyKey);
  await transactionDone(transaction);
}

export async function markPendingAttempt(
  item: PendingTransaction,
  message: string,
): Promise<void> {
  await enqueueTransaction({
    ...item,
    attempts: item.attempts + 1,
    lastError: message,
  });
}

export async function clearCache(): Promise<void> {
  const database = await openDatabase();
  const transaction = database.transaction("cache", "readwrite");
  transaction.objectStore("cache").clear();
  await transactionDone(transaction);
}

export async function clearLocalData(): Promise<void> {
  const database = await openDatabase();
  const transaction = database.transaction(["cache", "pendingTransactions", "syncMeta"], "readwrite");
  transaction.objectStore("cache").clear();
  transaction.objectStore("pendingTransactions").clear();
  transaction.objectStore("syncMeta").clear();
  await transactionDone(transaction);
}


async function getSyncMeta<T>(key: string): Promise<T | null> {
  const database = await openDatabase();
  const transaction = database.transaction("syncMeta", "readonly");
  const request = transaction.objectStore("syncMeta").get(key);
  const record = await new Promise<{ key: string; value: T } | undefined>((resolve, reject) => {
    request.onsuccess = () => resolve(request.result as { key: string; value: T } | undefined);
    request.onerror = () => reject(request.error);
  });
  await transactionDone(transaction);
  return record?.value ?? null;
}

async function setSyncMeta<T>(key: string, value: T): Promise<void> {
  const database = await openDatabase();
  const transaction = database.transaction("syncMeta", "readwrite");
  transaction.objectStore("syncMeta").put({ key, value });
  await transactionDone(transaction);
}

export async function getSyncDeviceId(): Promise<string> {
  const existing = await getSyncMeta<string>("deviceId");
  if (existing) return existing;
  const deviceId = crypto.randomUUID();
  await setSyncMeta("deviceId", deviceId);
  return deviceId;
}

export async function getSyncCursor(): Promise<number> {
  return (await getSyncMeta<number>("cursor")) ?? 0;
}

export async function setSyncCursor(cursor: number): Promise<void> {
  await setSyncMeta("cursor", cursor);
}
