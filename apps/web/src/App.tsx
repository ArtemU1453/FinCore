import { useEffect, useMemo, useState, type ChangeEvent, type FormEvent } from "react";

import { api, ApiError, type Account, type Analytics, type AuthStatus, type Budget, type BudgetCreatePayload, type Category, type Currency, type ExchangePayload, type ExchangeRate, type Receipt, type ReceiptItem, type ReceiptItemPayload, type ReceiptItemUpdatePayload, type ReceiptUpdatePayload, type Transaction, type TransactionPayload } from "./api";
import { CurrencyAmount } from "./components/CurrencyAmount";
import {
  clearCache,
  enqueueTransaction,
  getSyncCursor,
  getSyncDeviceId,
  getCache,
  listPendingTransactions,
  markPendingAttempt,
  removePendingTransaction,
  setCache,
  setSyncCursor,
  type PendingTransaction,
} from "./localStore";
import { authenticateWithPasskey, registerPasskey, supportsPasskeys } from "./passkeys";

type View = "overview" | "transactions" | "budgets" | "analytics" | "receipts" | "settings";
type TransactionType = "income" | "expense" | "transfer" | "exchange";

type BudgetLineDraft = { categoryId: string; amount: string };

function parseAmount(value: string, minorUnits: number, allowNegative = false): number {
  const normalized = value.trim().replace(/\s/g, "").replace(",", ".");
  const match = normalized.match(/^(-?)(\d+)(?:\.(\d*))?$/);
  if (!match) throw new Error("Введите сумму в формате 1250,50.");

  const [, sign, whole, fraction = ""] = match;
  if (fraction.length > minorUnits) {
    throw new Error(`Для этой валюты допустимо не более ${minorUnits} знаков после запятой.`);
  }
  if (sign && !allowNegative) throw new Error("Сумма должна быть положительной.");

  const scale = 10n ** BigInt(minorUnits);
  const fractionMinor = BigInt((fraction + "0".repeat(minorUnits)).slice(0, minorUnits) || "0");
  const amount = BigInt(whole) * scale + fractionMinor;
  const signed = sign ? -amount : amount;
  const number = Number(signed);
  if (!Number.isSafeInteger(number)) throw new Error("Слишком большая сумма.");
  return number;
}

function localDateAndZone(now = new Date()): { localDate: string; timeZone: string } {
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Minsk";
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return {
    localDate: `${values.year}-${values.month}-${values.day}`,
    timeZone,
  };
}

function dateInTimeZone(timeZone: string, now = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}`;
}

function toLocalDateTimeInput(value: string): string {
  const date = new Date(value);
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

function amountInputFromMinor(amountMinor: number, minorUnits: number): string {
  return (amountMinor / 10 ** minorUnits).toFixed(minorUnits);
}

function monthRange(value: string): { start: string; end: string } {
  const [year, month] = value.split("-").map(Number);
  const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const monthText = String(month).padStart(2, "0");
  return {
    start: `${year}-${monthText}-01`,
    end: `${year}-${monthText}-${String(lastDay).padStart(2, "0")}`,
  };
}

function rateLabel(value: string): string {
  return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 8 }).format(Number(value));
}

function dateLabel(value: string): string {
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(new Date(`${value}T12:00:00`));
}

function transactionLabel(type: TransactionType | "fx_exchange"): string {
  if (type === "income") return "Доход";
  if (type === "expense") return "Расход";
  if (type === "exchange" || type === "fx_exchange") return "Обмен валют";
  return "Перевод";
}

export default function App() {
  const [booting, setBooting] = useState(true);
  const [authenticated, setAuthenticated] = useState(false);
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null);
  const [view, setView] = useState<View>("overview");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [isOnline, setIsOnline] = useState(navigator.onLine);
  const [pendingTransactions, setPendingTransactions] = useState<PendingTransaction[]>([]);

  const [password, setPassword] = useState("");
  const [setupMode, setSetupMode] = useState(false);

  const [accounts, setAccounts] = useState<Account[]>([]);
  const [currencies, setCurrencies] = useState<Currency[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [transactions, setTransactions] = useState<Transaction[]>([]);
  const [exchangeRates, setExchangeRates] = useState<ExchangeRate[]>([]);
  const [budgets, setBudgets] = useState<Budget[]>([]);
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [selectedReceiptId, setSelectedReceiptId] = useState<string | null>(null);
  const [reviewedReceiptId, setReviewedReceiptId] = useState<string | null>(null);
  const [receiptMerchant, setReceiptMerchant] = useState("");
  const [receiptDate, setReceiptDate] = useState(() => toLocalDateTimeInput(new Date().toISOString()));
  const [receiptCurrency, setReceiptCurrency] = useState("BYN");
  const [receiptTotal, setReceiptTotal] = useState("");
  const [receiptAccountId, setReceiptAccountId] = useState("");
  const [receiptItemName, setReceiptItemName] = useState("");
  const [receiptItemQuantity, setReceiptItemQuantity] = useState("1");
  const [receiptItemUnit, setReceiptItemUnit] = useState("");
  const [receiptItemPrice, setReceiptItemPrice] = useState("");
  const [receiptItemDiscount, setReceiptItemDiscount] = useState("0");
  const [receiptItemTotal, setReceiptItemTotal] = useState("");
  const [receiptItemCategoryId, setReceiptItemCategoryId] = useState("");
  const [analytics, setAnalytics] = useState<Analytics | null>(null);
  const [analyticsFrom, setAnalyticsFrom] = useState(() => `${dateInTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone).slice(0, 4)}-01-01`);
  const [analyticsTo, setAnalyticsTo] = useState(() => dateInTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone));
  const [analyticsCurrency, setAnalyticsCurrency] = useState("BYN");
  const [showBudgetForm, setShowBudgetForm] = useState(false);
  const [budgetName, setBudgetName] = useState("");
  const [budgetPeriodType, setBudgetPeriodType] = useState<"monthly" | "custom">("monthly");
  const [budgetMonth, setBudgetMonth] = useState(() => dateInTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone).slice(0, 7));
  const [budgetStartDate, setBudgetStartDate] = useState(() => monthRange(dateInTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone).slice(0, 7)).start);
  const [budgetEndDate, setBudgetEndDate] = useState(() => monthRange(dateInTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone).slice(0, 7)).end);
  const [budgetCurrency, setBudgetCurrency] = useState("BYN");
  const [budgetTotalLimit, setBudgetTotalLimit] = useState("");
  const [budgetLines, setBudgetLines] = useState<BudgetLineDraft[]>([{ categoryId: "", amount: "" }]);
  const [rateSyncMessage, setRateSyncMessage] = useState("");
  const [rateCurrency, setRateCurrency] = useState("EUR");
  const [rateValue, setRateValue] = useState("");
  const [rateDate, setRateDate] = useState(() => dateInTimeZone("Europe/Minsk"));
  const [rateNote, setRateNote] = useState("");
  const [passkeys, setPasskeys] = useState<Array<{
    credential_id: string;
    name: string;
    device_type: string;
    backed_up: boolean;
    created_at: string;
    last_used_at: string | null;
  }>>([]);

  const [showAccountForm, setShowAccountForm] = useState(false);
  const [accountName, setAccountName] = useState("");
  const [accountType, setAccountType] = useState("bank");
  const [accountCurrency, setAccountCurrency] = useState("BYN");
  const [openingBalance, setOpeningBalance] = useState("0");

  const [showTransactionForm, setShowTransactionForm] = useState(false);
  const [transactionType, setTransactionType] = useState<TransactionType>("expense");
  const [accountId, setAccountId] = useState("");
  const [targetAccountId, setTargetAccountId] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [amount, setAmount] = useState("");
  const [targetAmount, setTargetAmount] = useState("");
  const [feeAmount, setFeeAmount] = useState("");
  const [feeCategoryId, setFeeCategoryId] = useState("");
  const [description, setDescription] = useState("");

  const [showCategoryForm, setShowCategoryForm] = useState(false);
  const [categoryName, setCategoryName] = useState("");
  const [newCategoryType, setNewCategoryType] = useState<"income" | "expense">("expense");

  const passkeySupported = useMemo(() => supportsPasskeys(), []);

  const currencyFor = (code: string) => currencies.find((item) => item.code === code);
  const selectedAccount = accounts.find((item) => item.id === accountId);
  const selectedCurrency = currencyFor(selectedAccount?.currency_code ?? "BYN");
  const selectedTargetAccount = accounts.find((item) => item.id === targetAccountId);
  const targetCurrency = currencyFor(selectedTargetAccount?.currency_code ?? "BYN");
  const totalBYN = accounts.reduce(
    (sum, account) => sum + (account.balance_byn_minor ?? 0),
    0,
  );
  const unconvertedAccounts = accounts.filter(
    (account) => account.balance_byn_minor === null || account.balance_byn_minor === undefined,
  ).length;

  async function loadDashboard(): Promise<boolean> {
    let loadedFromServer = false;
    try {
      const [nextAccounts, nextCurrencies, nextCategories, nextTransactions, nextPasskeys, nextExchangeRates, nextBudgets, nextAnalytics, nextReceipts] =
        await Promise.all([
          api.accounts(),
          api.currencies(),
          api.categories(),
          api.transactions(),
          api.passkeys(),
          api.exchangeRates(),
          api.budgets(),
          api.analytics(analyticsFrom, analyticsTo, analyticsCurrency),
          api.receipts(),
        ]);
      setAccounts(nextAccounts);
      setCurrencies(nextCurrencies);
      setCategories(nextCategories);
      setTransactions(nextTransactions);
      setExchangeRates(nextExchangeRates);
      setBudgets(nextBudgets);
      setReceipts(nextReceipts);
      setAnalytics(nextAnalytics);
      setPasskeys(nextPasskeys);
      await Promise.all([
        setCache("accounts", nextAccounts),
        setCache("currencies", nextCurrencies),
        setCache("categories", nextCategories),
        setCache("transactions", nextTransactions),
        setCache("exchangeRates", nextExchangeRates),
        setCache("budgets", nextBudgets),
        setCache("analytics", nextAnalytics),
        setCache("receipts", nextReceipts),
      ]);
      loadedFromServer = true;
      if (!accountId && nextAccounts[0]) setAccountId(nextAccounts[0].id);
      if (!accountCurrency && nextCurrencies[0]) setAccountCurrency(nextCurrencies[0].code);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setAuthenticated(false);
        await clearCache();
        throw reason;
      }
      const [cachedAccounts, cachedCurrencies, cachedCategories, cachedTransactions, cachedExchangeRates, cachedBudgets, cachedAnalytics, cachedReceipts] =
        await Promise.all([
          getCache("accounts"),
          getCache("currencies"),
          getCache("categories"),
          getCache("transactions"),
          getCache("exchangeRates"),
          getCache("budgets"),
          getCache("analytics"),
          getCache("receipts"),
        ]);
      if (!cachedAccounts || !cachedCurrencies || !cachedCategories || !cachedTransactions) {
        throw reason;
      }
      setAccounts(cachedAccounts);
      setCurrencies(cachedCurrencies);
      setCategories(cachedCategories);
      setTransactions(cachedTransactions);
      setExchangeRates(cachedExchangeRates ?? []);
      setBudgets(cachedBudgets ?? []);
      setReceipts(cachedReceipts ?? []);
      setAnalytics(cachedAnalytics);
      if (!accountId && cachedAccounts[0]) setAccountId(cachedAccounts[0].id);
      if (!accountCurrency && cachedCurrencies[0]) setAccountCurrency(cachedCurrencies[0].code);
    }
    setPendingTransactions(await listPendingTransactions());
    return loadedFromServer;
  }

  async function syncRemoteChanges() {
    if (!navigator.onLine || !authenticated) return;
    try {
      const deviceId = await getSyncDeviceId();
      await api.registerSyncDevice(deviceId, "FinCore Web");
      let cursor = await getSyncCursor();
      let nextCursor = cursor;
      let receivedChanges = false;
      let pages = 0;
      let hasMore = true;
      while (hasMore && pages < 20) {
        const page = await api.pullSyncChanges(deviceId, nextCursor, 250);
        receivedChanges = receivedChanges || page.changes.length > 0;
        nextCursor = page.next_cursor;
        hasMore = page.has_more;
        pages += 1;
        if (hasMore && nextCursor === cursor) {
          throw new Error("Сервер синхронизации вернул повторяющийся курсор.");
        }
        cursor = nextCursor;
      }
      if (receivedChanges) {
        const refreshed = await loadDashboard();
        if (!refreshed) return;
      }
      await setSyncCursor(nextCursor);
      await api.acknowledgeSyncCursor(deviceId, nextCursor);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setAuthenticated(false);
        await clearCache();
        return;
      }
      setError(reason instanceof Error ? reason.message : "Не удалось получить изменения с сервера.");
    }
  }

  async function syncPendingQueue(force = false) {
    if (!navigator.onLine || (!authenticated && !force)) return;
    const pending = await listPendingTransactions();
    let hasSynced = false;
    for (const item of pending) {
      try {
        if (item.payload.transaction_type === "fx_exchange") {
          await api.createExchange(item.payload, item.idempotencyKey);
        } else {
          await api.createTransaction(item.payload, item.idempotencyKey);
        }
        await removePendingTransaction(item.idempotencyKey);
        hasSynced = true;
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 401) {
          setAuthenticated(false);
          await clearCache();
          setError("Сессия истекла. Войдите снова, чтобы продолжить синхронизацию. Очередь операций сохранена.");
          break;
        }
        const message = reason instanceof Error ? reason.message : "Не удалось синхронизировать операцию.";
        await markPendingAttempt(item, message);
        break;
      }
    }
    setPendingTransactions(await listPendingTransactions());
    if (hasSynced) await loadDashboard();
    await syncRemoteChanges();
  }
  useEffect(() => {
    let active = true;
    async function bootstrap() {
      try {
        const status = await api.authStatus();
        if (!active) return;
        setAuthStatus(status);
        setSetupMode(!status.owner_configured && status.setup_enabled);
        try {
          await api.authMe();
          if (!active) return;
          setAuthenticated(true);
          await loadDashboard();
          await syncPendingQueue(true);
        } catch {
          if (active) setAuthenticated(false);
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Не удалось подключиться к FinCore.");
      } finally {
        if (active) setBooting(false);
      }
    }
    void bootstrap();
    return () => {
      active = false;
    };
    // Initial session check only. Dashboard refreshes are explicit after mutations.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function runAction(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409 && selectedReceiptId) {
        try {
          const refreshed = await refreshReceiptList();
          const latestReceipt = refreshed.find((receipt) => receipt.id === selectedReceiptId);
          if (latestReceipt) handleSelectReceipt(latestReceipt);
          setReviewedReceiptId(null);
        } catch {
          // Preserve the original conflict message if the refresh also fails.
        }
      }
      setError(reason instanceof Error ? reason.message : "Операция не выполнена.");
    } finally {
      setBusy(false);
    }
  }

  async function finishAuthentication() {
    setAuthenticated(true);
    await loadDashboard();
    await syncPendingQueue(true);
    setView("overview");
    setPassword("");
  }

  function handlePasswordSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction(async () => {
      if (setupMode) await api.setup(password);
      else await api.login(password);
      await finishAuthentication();
      if (setupMode) {
        setAuthStatus({ owner_configured: true, setup_enabled: false });
        setSetupMode(false);
      }
    });
  }

  function handlePasskeyLogin() {
    void runAction(async () => {
      await authenticateWithPasskey(
        api.passkeyAuthenticationOptions,
        api.verifyPasskeyAuthentication,
      );
      await finishAuthentication();
    });
  }

  function handleSelectReceipt(receipt: Receipt) {
    setSelectedReceiptId(receipt.id);
    setReviewedReceiptId(null);
    setReceiptMerchant(receipt.merchant_name ?? "");
    setReceiptDate(
      receipt.purchased_at
        ? toLocalDateTimeInput(receipt.purchased_at)
        : receipt.local_date
          ? ""
          : toLocalDateTimeInput(new Date().toISOString()),
    );
    const currencyCode = receipt.currency_code ?? "BYN";
    setReceiptCurrency(currencyCode);
    setReceiptTotal(
      receipt.total_minor !== null
        ? amountInputFromMinor(
            receipt.total_minor,
            currencyFor(currencyCode)?.minor_units ?? 2,
          )
        : "",
    );
    setReceiptAccountId(
      accounts.find((account) => account.currency_code === currencyCode)?.id ?? "",
    );
    setReceiptItemCategoryId(
      categories.find((category) => category.category_type === "expense")?.id ?? "",
    );
  }

  async function refreshReceiptList(): Promise<Receipt[]> {
    const nextReceipts = await api.receipts();
    setReceipts(nextReceipts);
    await setCache("receipts", nextReceipts);
    return nextReceipts;
  }

  function handleReceiptUpload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    void runAction(async () => {
      const created = await api.uploadReceipt(file);
      await refreshReceiptList();
      handleSelectReceipt(created);
      setView("receipts");
    });
  }

  function handleAnalyzeReceipt(receiptId: string, force = false) {
    void runAction(async () => {
      const analyzed = await api.analyzeReceipt(receiptId, force);
      await refreshReceiptList();
      handleSelectReceipt(analyzed);
    });
  }

  function currentReceiptVersion(): number {
    const current = receipts.find((receipt) => receipt.id === selectedReceiptId);
    if (!current) throw new Error("Чек не найден в актуальном списке. Обновите список чеков.");
    return current.version;
  }

  function handleSaveReceiptDetails(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedReceiptId) return;
    void runAction(async () => {
      const currency = currencyFor(receiptCurrency);
      if (!currency) throw new Error("Выберите валюту чека.");
      const purchasedAt = new Date(receiptDate);
      if (Number.isNaN(purchasedAt.getTime())) {
        throw new Error("Укажите корректные дату и время покупки.");
      }
      const { localDate, timeZone } = localDateAndZone(purchasedAt);
      const payload: ReceiptUpdatePayload = {
        merchant_name: receiptMerchant.trim() || null,
        purchased_at: purchasedAt.toISOString(),
        local_date: localDate,
        time_zone: timeZone,
        currency_code: receiptCurrency,
        total_minor: parseAmount(receiptTotal, currency.minor_units),
      };
      await api.updateReceipt(selectedReceiptId, payload, currentReceiptVersion());
      setReviewedReceiptId(null);
      await refreshReceiptList();
    });
  }

  function handleAddReceiptItem(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedReceiptId) return;
    void runAction(async () => {
      const currency = currencyFor(receiptCurrency);
      if (!currency) throw new Error("Выберите валюту чека.");
      if (!receiptItemCategoryId) throw new Error("Назначьте категорию расхода.");
      const payload: ReceiptItemPayload = {
        name: receiptItemName.trim(),
        quantity: receiptItemQuantity,
        unit: receiptItemUnit.trim() || null,
        unit_price_minor: receiptItemPrice.trim()
          ? parseAmount(receiptItemPrice, currency.minor_units)
          : null,
        discount_minor: parseAmount(receiptItemDiscount || "0", currency.minor_units),
        total_minor: parseAmount(receiptItemTotal, currency.minor_units),
        category_id: receiptItemCategoryId,
      };
      await api.addReceiptItem(selectedReceiptId, payload, currentReceiptVersion());
      setReviewedReceiptId(null);
      await refreshReceiptList();
      setReceiptItemName("");
      setReceiptItemQuantity("1");
      setReceiptItemUnit("");
      setReceiptItemPrice("");
      setReceiptItemDiscount("0");
      setReceiptItemTotal("");
    });
  }

  function handleUpdateReceiptItem(
    itemId: string,
    payload: ReceiptItemUpdatePayload,
  ) {
    if (!selectedReceiptId) return;
    void runAction(async () => {
      await api.updateReceiptItem(selectedReceiptId, itemId, payload, currentReceiptVersion());
      setReviewedReceiptId(null);
      await refreshReceiptList();
    });
  }

  function handleDeleteReceiptItem(itemId: string) {
    if (!selectedReceiptId) return;
    void runAction(async () => {
      await api.deleteReceiptItem(selectedReceiptId, itemId, currentReceiptVersion());
      setReviewedReceiptId(null);
      await refreshReceiptList();
    });
  }

  function handleConfirmReceipt() {
    if (!selectedReceiptId) return;
    void runAction(async () => {
      if (reviewedReceiptId !== selectedReceiptId) {
        throw new Error("Сначала подтвердите, что проверили все данные и товарные позиции чека.");
      }
      if (!receiptAccountId) throw new Error("Выберите счёт для списания.");
      await api.confirmReceipt(selectedReceiptId, receiptAccountId, currentReceiptVersion());
      await loadDashboard();
    });
  }

  function handleRejectReceipt() {
    if (!selectedReceiptId) return;
    void runAction(async () => {
      await api.rejectReceipt(selectedReceiptId, currentReceiptVersion());
      await refreshReceiptList();
    });
  }

  function handleRefreshAnalytics() {
    void runAction(async () => {
      const result = await api.analytics(analyticsFrom, analyticsTo, analyticsCurrency);
      setAnalytics(result);
      await setCache("analytics", result);
    });
  }

  function handleCreateBudget(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction(async () => {
      const currency = currencyFor(budgetCurrency);
      if (!currency) throw new Error("Выберите валюту бюджета.");
      if (!budgetName.trim()) throw new Error("Укажите название бюджета.");

      const totalLimitMinor = budgetTotalLimit.trim()
        ? parseAmount(budgetTotalLimit, currency.minor_units)
        : undefined;
      const filledLines = budgetLines.filter(
        (line) => line.categoryId.trim() || line.amount.trim(),
      );
      if (filledLines.some((line) => !line.categoryId || !line.amount.trim())) {
        throw new Error("Заполните категорию и лимит для каждой строки бюджета.");
      }
      const limits = filledLines.map((line) => ({
        category_id: line.categoryId,
        limit_minor: parseAmount(line.amount, currency.minor_units),
      }));
      if (totalLimitMinor === undefined && limits.length === 0) {
        throw new Error("Укажите общий лимит или хотя бы один лимит по категории.");
      }
      if (
        totalLimitMinor !== undefined
        && limits.reduce((sum, item) => sum + item.limit_minor, 0) > totalLimitMinor
      ) {
        throw new Error("Сумма лимитов категорий не может превышать общий лимит.");
      }

      const payload: BudgetCreatePayload = {
        name: budgetName.trim(),
        period_type: budgetPeriodType,
        start_date: budgetStartDate,
        end_date: budgetEndDate,
        currency_code: budgetCurrency,
        total_limit_minor: totalLimitMinor,
        limits,
      };
      await api.createBudget(payload);
      const nextBudgets = await api.budgets();
      setBudgets(nextBudgets);
      await setCache("budgets", nextBudgets);
      setBudgetName("");
      setBudgetTotalLimit("");
      setBudgetLines([{ categoryId: "", amount: "" }]);
      setShowBudgetForm(false);
      setView("budgets");
    });
  }

  function handleArchiveBudget(budgetId: string, expectedVersion: number) {
    void runAction(async () => {
      await api.archiveBudget(budgetId, expectedVersion);
      const nextBudgets = await api.budgets();
      setBudgets(nextBudgets);
      await setCache("budgets", nextBudgets);
    });
  }

  function handleSyncRates() {
    void runAction(async () => {
      const summary = await api.syncExchangeRates();
      await loadDashboard();
      setRateSyncMessage(
        `НБРБ: добавлено ${summary.inserted}, обновлено ${summary.updated}. Дата курса: ${summary.latest_rate_date ?? "нет данных"}.`,
      );
    });
  }

  function handleCreateRateOverride(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction(async () => {
      const normalizedRate = rateValue.trim().replace(",", ".");
      if (!/^\d+(?:\.\d{1,12})?$/.test(normalizedRate) || /^0(?:\.0+)?$/.test(normalizedRate)) {
        throw new Error("Введите положительный курс, например 3,750000.");
      }
      if (!rateDate) throw new Error("Укажите дату действия курса.");
      await api.createExchangeRateOverride({
        base_currency: rateCurrency,
        rate: normalizedRate,
        rate_date: rateDate,
        note: rateNote.trim() || undefined,
      });
      await loadDashboard();
      setRateValue("");
      setRateNote("");
      setRateSyncMessage(`Ручной курс ${rateCurrency}/BYN сохранён с ${dateLabel(rateDate)}.`);
    });
  }

  function handleExport(format: "json" | "csv" | "archive") {
    void runAction(async () => {
      if (!navigator.onLine) throw new Error("Для экспорта требуется подключение к FinCore.");
      const { blob, filename } = await api.downloadExport(format);
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    });
  }

  function handleLogout() {
    void runAction(async () => {
      if (pendingTransactions.length > 0) {
        setError("Есть операции, ожидающие синхронизации. Они останутся на этом устройстве, но перед выходом лучше дождаться отправки.");
      }
      await api.logout();
      await clearCache();
      setAuthenticated(false);
      setAccounts([]);
      setCurrencies([]);
      setCategories([]);
      setTransactions([]);
      setExchangeRates([]);
      setBudgets([]);
      setReceipts([]);
      setSelectedReceiptId(null);
      setAnalytics(null);
      setPasskeys([]);
      setPassword("");
    });
  }

  function handleCreateAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction(async () => {
      const currency = currencyFor(accountCurrency);
      const minorUnits = currency?.minor_units ?? 2;
      if (!navigator.onLine) throw new Error("Создание счёта требует подключения к серверу.");
      await api.createAccount({
        name: accountName,
        account_type: accountType,
        currency_code: accountCurrency,
        opening_balance_minor: parseAmount(openingBalance || "0", minorUnits, true),
        opening_date: localDateAndZone().localDate,
      });
      setAccountName("");
      setOpeningBalance("0");
      setShowAccountForm(false);
      await loadDashboard();
    });
  }

  function handleCreateTransaction(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction(async () => {
      if (!selectedAccount || !selectedCurrency) throw new Error("Выберите счёт.");
      const now = new Date();
      const { localDate, timeZone } = localDateAndZone(now);
      const idempotencyKey = crypto.randomUUID();
      let payload: TransactionPayload | ExchangePayload;

      if (transactionType === "exchange") {
        if (!selectedTargetAccount || !targetCurrency) {
          throw new Error("Выберите счёт зачисления.");
        }
        if (selectedTargetAccount.currency_code === selectedAccount.currency_code) {
          throw new Error("Для обмена выберите счёт в другой валюте.");
        }
        const sourceAmountMinor = parseAmount(amount, selectedCurrency.minor_units);
        const targetAmountMinor = parseAmount(targetAmount, targetCurrency.minor_units);
        const feeAmountMinor = feeAmount.trim()
          ? parseAmount(feeAmount, selectedCurrency.minor_units)
          : 0;
        if (feeAmountMinor > 0 && !feeCategoryId) {
          throw new Error("Для комиссии выберите категорию расходов.");
        }
        payload = {
          transaction_type: "fx_exchange",
          source_account_id: selectedAccount.id,
          target_account_id: selectedTargetAccount.id,
          source_amount_minor: sourceAmountMinor,
          target_amount_minor: targetAmountMinor,
          fee_amount_minor: feeAmountMinor,
          fee_category_id: feeAmountMinor > 0 ? feeCategoryId : undefined,
          occurred_at: now.toISOString(),
          local_date: localDate,
          time_zone: timeZone,
          description: description.trim() || undefined,
        };
      } else {
        const standardPayload = {
          transaction_type: transactionType,
          account_id: accountId,
          amount_minor: parseAmount(amount, selectedCurrency.minor_units),
          currency_code: selectedAccount.currency_code,
          occurred_at: now.toISOString(),
          local_date: localDate,
          time_zone: timeZone,
          description: description.trim() || undefined,
        };
        if (transactionType === "transfer") {
          if (!targetAccountId) throw new Error("Выберите счёт-получатель.");
          payload = { ...standardPayload, target_account_id: targetAccountId };
        } else {
          if (!categoryId) throw new Error("Выберите категорию.");
          payload = { ...standardPayload, category_id: categoryId };
        }
      }

      let queuedLocally = !navigator.onLine;
      if (!queuedLocally) {
        try {
          if (payload.transaction_type === "fx_exchange") {
            await api.createExchange(payload, idempotencyKey);
          } else {
            await api.createTransaction(payload, idempotencyKey);
          }
        } catch (reason) {
          if (reason instanceof ApiError && reason.status < 500) throw reason;
          queuedLocally = true;
        }
      }
      if (queuedLocally) {
        await enqueueTransaction({
          idempotencyKey,
          payload,
          createdAt: Date.now(),
          attempts: 0,
        });
        setPendingTransactions(await listPendingTransactions());
      }
      setAmount("");
      setTargetAmount("");
      setFeeAmount("");
      setFeeCategoryId("");
      setDescription("");
      setShowTransactionForm(false);
      await loadDashboard();
    });
  }

  function handleAddPasskey() {
    void runAction(async () => {
      await registerPasskey(api.passkeyRegistrationOptions, api.verifyPasskeyRegistration);
      setPasskeys(await api.passkeys());
    });
  }

  function handleDeletePasskey(credentialId: string) {
    void runAction(async () => {
      if (!navigator.onLine) throw new Error("Управление Passkey требует подключения к серверу.");
      await api.deletePasskey(credentialId);
      setPasskeys(await api.passkeys());
    });
  }


  useEffect(() => {
    const handleOnline = () => {
      setIsOnline(true);
      void syncPendingQueue();
    };
    const handleOffline = () => setIsOnline(false);
    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);
    return () => {
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
    };
  }, [authenticated]);

  if (booting) {
    return (
      <main className="app-shell centered-state">
        <img className="brand-mark" src="/fincore-icon.svg" alt="" />
        <p>Подключаем FinCore…</p>
      </main>
    );
  }

  if (!authenticated) {
    return (
      <main className="app-shell auth-shell">
        <header className="topbar">
          <div className="brand-mark">F</div>
          <div>
            <p className="eyebrow">PERSONAL FINANCE</p>
            <h1>FinCore</h1>
          </div>
        </header>

        <section className="auth-card">
          <p className="eyebrow">{setupMode ? "ПЕРВЫЙ ЗАПУСК" : "ЛИЧНОЕ ПРОСТРАНСТВО"}</p>
          <h2>{setupMode ? "Создайте пароль владельца" : "Ваши финансы. Под вашим контролем."}</h2>
          <p className="muted">
            {setupMode
              ? "Пароль будет использоваться для защищённого входа. Минимум 12 символов."
              : "Войдите, чтобы открыть счета, операции и финансовую сводку."}
          </p>

          {authStatus && !authStatus.owner_configured && !authStatus.setup_enabled && (
            <div className="notice">
              Первичная настройка выключена. В закрытой среде временно включите
              FINCORE_ALLOW_SETUP=true, создайте пароль владельца и сразу отключите настройку.
            </div>
          )}

          <form className="form-stack" onSubmit={handlePasswordSubmit}>
            <label>
              Пароль
              <input
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                minLength={12}
                maxLength={128}
                autoComplete={setupMode ? "new-password" : "current-password"}
                placeholder="Не менее 12 символов"
                required
              />
            </label>
            <button className="primary-button" type="submit" disabled={busy || password.length < 12}>
              {busy ? "Подождите…" : setupMode ? "Создать защищённый доступ" : "Войти"}
            </button>
          </form>

          {passkeySupported && authStatus?.owner_configured && (
            <>
              <div className="auth-divider"><span>или</span></div>
              <button className="secondary-button" type="button" onClick={handlePasskeyLogin} disabled={busy}>
                <span className="face-id-icon">◉</span>
                Войти с Face ID / Passkey
              </button>
            </>
          )}

          {error && <p className="error-message" role="alert">{error}</p>}
          <p className="security-note">Пароль хранится только в виде криптографического хеша. Биометрия остаётся на устройстве.</p>
        </section>
      </main>
    );
  }

  return (
    <main className="app-shell dashboard-shell">
      <header className="dashboard-header">
        <div className="brand-lockup">
          <div className="brand-mark">F</div>
          <div>
            <p className="eyebrow">PERSONAL FINANCE</p>
            <h1>FinCore</h1>
          </div>
        </div>
        <button className="icon-button" type="button" onClick={handleLogout} aria-label="Выйти" title="Выйти">
          ↗
        </button>
      </header>

      {!isOnline && (
        <div className="offline-banner" role="status">
          Нет соединения. Новые операции сохраняются на устройстве.
        </div>
      )}
      {pendingTransactions.length > 0 && (
        <div className="sync-banner" role="status">
          <span>{pendingTransactions.length} операций ожидают синхронизации</span>
          {isOnline && <button className="text-button" onClick={() => void syncPendingQueue()}>Синхронизировать</button>}
        </div>
      )}

      <nav className="main-nav" aria-label="Разделы приложения">
        <button className={view === "overview" ? "nav-item active" : "nav-item"} onClick={() => setView("overview")}>Обзор</button>
        <button className={view === "transactions" ? "nav-item active" : "nav-item"} onClick={() => setView("transactions")}>Операции</button>
        <button className={view === "budgets" ? "nav-item active" : "nav-item"} onClick={() => setView("budgets")}>Бюджеты</button>
        <button className={view === "analytics" ? "nav-item active" : "nav-item"} onClick={() => setView("analytics")}>Аналитика</button>
        <button className={view === "receipts" ? "nav-item active" : "nav-item"} onClick={() => setView("receipts")}>Чеки</button>
        <button className={view === "settings" ? "nav-item active" : "nav-item"} onClick={() => setView("settings")}>Настройки</button>
      </nav>

      {error && <div className="inline-error" role="alert">{error}</div>}

      {view === "overview" && (
        <>
          <section className="balance-card">
            <div className="balance-card-top">
              <p className="eyebrow">СУММАРНЫЙ ОСТАТОК В BYN</p>
              <span className="live-indicator"><i /> Данные счетов</span>
            </div>
            <div className="total-balance">
              <CurrencyAmount amountMinor={totalBYN} currency="BYN" minorUnits={2} />
            </div>
            <p className="balance-caption">
              {accounts.length} {accounts.length === 1 ? "счёт" : "счетов"} · по последним доступным курсам
            </p>
            {unconvertedAccounts > 0 && (
              <p className="balance-caption balance-warning">
                {unconvertedAccounts} {unconvertedAccounts === 1 ? "счёт не включён" : "счёта не включены"}: нет сохранённого курса
              </p>
            )}
            <div className="quick-actions">
              <button className="primary-button" onClick={() => setShowTransactionForm(true)}>+ Новая операция</button>
              <button className="glass-button" onClick={() => setShowAccountForm((value) => !value)}>Добавить счёт</button>
            </div>
          </section>

          {showAccountForm && (
            <section className="surface-card form-card">
              <div className="section-heading">
                <div><p className="eyebrow">НОВЫЙ СЧЁТ</p><h3>Добавить счёт</h3></div>
                <button className="text-button" onClick={() => setShowAccountForm(false)}>Закрыть</button>
              </div>
              <form className="form-grid" onSubmit={handleCreateAccount}>
                <label className="wide-field">Название
                  <input value={accountName} onChange={(event) => setAccountName(event.target.value)} placeholder="Например, Основная карта" required maxLength={120} />
                </label>
                <label>Тип
                  <select value={accountType} onChange={(event) => setAccountType(event.target.value)}>
                    <option value="bank">Банковский</option>
                    <option value="card">Карта</option>
                    <option value="cash">Наличные</option>
                    <option value="savings">Накопительный</option>
                    <option value="other">Другой</option>
                  </select>
                </label>
                <label>Валюта
                  <select value={accountCurrency} onChange={(event) => setAccountCurrency(event.target.value)}>
                    {currencies.map((currency) => <option key={currency.code} value={currency.code}>{currency.code} · {currency.name}</option>)}
                  </select>
                </label>
                <label className="wide-field">Начальный остаток
                  <input inputMode="decimal" value={openingBalance} onChange={(event) => setOpeningBalance(event.target.value)} placeholder="0,00" />
                </label>
                <button className="primary-button wide-field" type="submit" disabled={busy || !isOnline}>Сохранить счёт</button>
              {!isOnline && <p className="form-hint wide-field">Счета пока создаются только при подключении к серверу.</p>}
              </form>
            </section>
          )}

          <section className="section-block">
            <div className="section-heading">
              <div><p className="eyebrow">СТРУКТУРА ДЕНЕГ</p><h3>Мои счета</h3></div>
              <button className="text-button" onClick={() => setShowAccountForm(true)}>+ Добавить</button>
            </div>
            {accounts.length === 0 ? (
              <div className="empty-state">
                <div className="empty-icon">＋</div>
                <strong>Счетов пока нет</strong>
                <p>Добавьте первый счёт и укажите фактический остаток.</p>
                <button className="primary-button" onClick={() => setShowAccountForm(true)}>Добавить первый счёт</button>
              </div>
            ) : (
              <div className="account-list">
                {accounts.map((account) => (
                  <article className="account-row" key={account.id}>
                    <div className="account-icon">{account.account_type === "cash" ? "◌" : account.account_type === "savings" ? "⌑" : "▤"}</div>
                    <div className="account-meta">
                      <strong>{account.name}</strong>
                      <span>{account.currency_code} · {accountTypeLabel(account.account_type)}</span>
                    </div>
                    <div className="account-balance-wrap">
                      <strong className="account-balance">
                        <CurrencyAmount amountMinor={account.balance_minor} currency={account.currency_code} minorUnits={currencyFor(account.currency_code)?.minor_units ?? 2} />
                      </strong>
                      {account.currency_code !== "BYN" && account.balance_byn_minor !== null && account.balance_byn_minor !== undefined && (
                        <span className="account-equivalent">
                          ≈ <CurrencyAmount amountMinor={account.balance_byn_minor} currency="BYN" minorUnits={2} />
                          {account.balance_byn_rate_date && <small> · курс {dateLabel(account.balance_byn_rate_date)}</small>}
                        </span>
                      )}
                      {account.currency_code !== "BYN" && (account.balance_byn_minor === null || account.balance_byn_minor === undefined) && (
                        <span className="account-equivalent account-rate-missing">Нет курса для пересчёта</span>
                      )}
                    </div>
                  </article>
                ))}
              </div>
            )}
          </section>

          <section className="section-block">
            <div className="section-heading">
              <div><p className="eyebrow">ПОСЛЕДНИЕ ДВИЖЕНИЯ</p><h3>Недавние операции</h3></div>
              <button className="text-button" onClick={() => setView("transactions")}>Все операции</button>
            </div>
            {pendingTransactions.length > 0 && <PendingList items={pendingTransactions} />}
          <TransactionList transactions={transactions.slice(0, 5)} currencies={currencies} accounts={accounts} />
          </section>
        </>
      )}

      {view === "transactions" && (
        <>
          <div className="page-title-row">
            <div><p className="eyebrow">ФИНАНСОВАЯ ИСТОРИЯ</p><h2 className="page-title">Операции</h2></div>
            <button className="primary-button" onClick={() => setShowTransactionForm(true)}>+ Добавить</button>
          </div>
          {showTransactionForm && (
            <section className="surface-card form-card">
              <div className="section-heading">
                <div><p className="eyebrow">НОВАЯ ЗАПИСЬ</p><h3>Финансовая операция</h3></div>
                <button className="text-button" onClick={() => setShowTransactionForm(false)}>Закрыть</button>
              </div>
              <form className="form-grid" onSubmit={handleCreateTransaction}>
                <label className="wide-field">Тип операции
                  <select
                      value={transactionType}
                      onChange={(event) => {
                        setTransactionType(event.target.value as TransactionType);
                        setCategoryId("");
                        setFeeCategoryId("");
                        setTargetAmount("");
                        setFeeAmount("");
                        setShowCategoryForm(false);
                      }}
                    >
                    <option value="expense">Расход</option>
                    <option value="income">Доход</option>
                    <option value="transfer">Перевод между своими счетами</option>
                    <option value="exchange">Обмен валют</option>
                  </select>
                </label>
                <label className="wide-field">{transactionType === "exchange" ? "Счёт списания" : "Счёт"}
                  <select
                    value={accountId}
                    onChange={(event) => {
                      setAccountId(event.target.value);
                      setTargetAccountId("");
                      setTargetAmount("");
                      setFeeAmount("");
                      setFeeCategoryId("");
                    }}
                    required
                  >
                    <option value="">Выберите счёт</option>
                    {accounts.map((account) => <option key={account.id} value={account.id}>{account.name} · {account.currency_code}</option>)}
                  </select>
                </label>
                {(transactionType === "transfer" || transactionType === "exchange") ? (
                  <label className="wide-field">{transactionType === "exchange" ? "Счёт зачисления" : "Счёт-получатель"}
                    <select value={targetAccountId} onChange={(event) => { setTargetAccountId(event.target.value); setTargetAmount(""); }} required>
                      <option value="">Выберите счёт</option>
                      {accounts.filter((account) =>
                        account.id !== accountId && (
                          transactionType === "exchange"
                            ? account.currency_code !== selectedAccount?.currency_code
                            : account.currency_code === selectedAccount?.currency_code
                        )
                      ).map((account) => <option key={account.id} value={account.id}>{account.name} · {account.currency_code}</option>)}
                    </select>
                  </label>
                ) : (
                  <label className="wide-field">Категория
                    <div className="select-with-action">
                      <select value={categoryId} onChange={(event) => setCategoryId(event.target.value)} required>
                        <option value="">Выберите категорию</option>
                        {categories.filter((category) => category.category_type === transactionType).map((category) => <option key={category.id} value={category.id}>{category.name}</option>)}
                      </select>
                      <button className="small-add-button" type="button" onClick={() => { setNewCategoryType(transactionType); setShowCategoryForm((value) => !value); }}>+</button>
                    </div>
                  </label>
                )}
                <label className="wide-field">{transactionType === "exchange" ? `Сумма обмена (${selectedAccount?.currency_code ?? "BYN"})` : `Сумма (${selectedAccount?.currency_code ?? "BYN"})`}
                  <input inputMode="decimal" value={amount} onChange={(event) => setAmount(event.target.value)} placeholder="0,00" required />
                </label>
                {transactionType === "exchange" && (
                  <>
                    <label className="wide-field">Сумма зачисления ({selectedTargetAccount?.currency_code ?? "валюта счёта"})
                      <input inputMode="decimal" value={targetAmount} onChange={(event) => setTargetAmount(event.target.value)} placeholder="0,00" required />
                    </label>
                    <label className="wide-field">Комиссия ({selectedAccount?.currency_code ?? "BYN"}, если есть)
                      <input inputMode="decimal" value={feeAmount} onChange={(event) => setFeeAmount(event.target.value)} placeholder="0,00" />
                    </label>
                    <label className="wide-field">Категория комиссии
                      <select value={feeCategoryId} onChange={(event) => setFeeCategoryId(event.target.value)}>
                        <option value="">Выберите, если есть комиссия</option>
                        {categories.filter((category) => category.category_type === "expense").map((category) => <option key={category.id} value={category.id}>{category.name}</option>)}
                      </select>
                    </label>
                  </>
                )}
                <label className="wide-field">Комментарий
                  <input value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Необязательно" maxLength={240} />
                </label>
                {showCategoryForm && transactionType !== "transfer" && transactionType !== "exchange" && (
                  <div className="nested-form wide-field">
                    <label>Новая категория
                      <input value={categoryName} onChange={(event) => setCategoryName(event.target.value)} placeholder="Название категории" required />
                    </label>
                    <button className="secondary-button" type="button" onClick={() => setShowCategoryForm(false)}>Отмена</button>
                    <button className="primary-button" type="button" disabled={!isOnline} onClick={() => {
                      if (!categoryName.trim()) { setError("Введите название категории."); return; }
                      void runAction(async () => {
                        if (!navigator.onLine) throw new Error("Создание категории требует подключения к серверу.");
                        const category = await api.createCategory({ name: categoryName, category_type: newCategoryType });
                        setCategories((current) => [...current, category]);
                        setCategoryId(category.id);
                        setCategoryName("");
                        setShowCategoryForm(false);
                      });
                    }}>Создать категорию</button>
                  </div>
                )}
                <button className="primary-button wide-field" type="submit" disabled={busy || accounts.length === 0}>Провести операцию</button>
                <p className="form-hint wide-field">
                  {transactionType === "exchange"
                    ? "Обмен фиксирует обе суммы и фактический курс. Комиссия списывается отдельно с исходного счёта."
                    : "Переводы между своими счетами не учитываются как доход или расход."}
                </p>
              </form>
            </section>
          )}
          {pendingTransactions.length > 0 && <PendingList items={pendingTransactions} />}
          <TransactionList transactions={transactions} currencies={currencies} accounts={accounts} />
        </>
      )}

      {view === "budgets" && (
        <>
          <div className="page-title-row">
            <div><p className="eyebrow">ПЛАНИРОВАНИЕ РАСХОДОВ</p><h2 className="page-title">Бюджеты</h2></div>
            <button className="primary-button" onClick={() => setShowBudgetForm((value) => !value)}>
              {showBudgetForm ? "Закрыть" : "+ Новый бюджет"}
            </button>
          </div>

          {showBudgetForm && (
            <section className="surface-card form-card">
              <div className="section-heading">
                <div><p className="eyebrow">НОВЫЙ ЛИМИТ</p><h3>Создать бюджет</h3></div>
              </div>
              <form className="form-grid" onSubmit={handleCreateBudget}>
                <label className="wide-field">Название
                  <input value={budgetName} onChange={(event) => setBudgetName(event.target.value)} placeholder="Например, Основные расходы" required />
                </label>
                <label>Период
                  <select
                    value={budgetPeriodType}
                    onChange={(event) => {
                      const nextType = event.target.value as "monthly" | "custom";
                      setBudgetPeriodType(nextType);
                      if (nextType === "monthly") {
                        const range = monthRange(budgetMonth);
                        setBudgetStartDate(range.start);
                        setBudgetEndDate(range.end);
                      } else {
                        const today = dateInTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone);
                        setBudgetStartDate(today);
                        setBudgetEndDate(today);
                      }
                    }}
                  >
                    <option value="monthly">Календарный месяц</option>
                    <option value="custom">Произвольный период</option>
                  </select>
                </label>
                <label>Валюта
                  <select value={budgetCurrency} onChange={(event) => setBudgetCurrency(event.target.value)}>
                    {currencies.map((currency) => <option key={currency.code} value={currency.code}>{currency.code} · {currency.name}</option>)}
                  </select>
                </label>
                {budgetPeriodType === "monthly" ? (
                  <label className="wide-field">Месяц
                    <input
                      type="month"
                      value={budgetMonth}
                      onChange={(event) => {
                        if (!event.target.value) return;
                        setBudgetMonth(event.target.value);
                        const range = monthRange(event.target.value);
                        setBudgetStartDate(range.start);
                        setBudgetEndDate(range.end);
                      }}
                      required
                    />
                  </label>
                ) : (
                  <>
                    <label>Начало периода
                      <input type="date" value={budgetStartDate} onChange={(event) => setBudgetStartDate(event.target.value)} required />
                    </label>
                    <label>Конец периода
                      <input type="date" value={budgetEndDate} onChange={(event) => setBudgetEndDate(event.target.value)} required />
                    </label>
                  </>
                )}
                <label className="wide-field">Общий лимит ({budgetCurrency}, необязательно)
                  <input inputMode="decimal" value={budgetTotalLimit} onChange={(event) => setBudgetTotalLimit(event.target.value)} placeholder="Например, 2500,00" />
                </label>

                <div className="wide-field budget-line-editor-group">
                  <div className="section-heading">
                    <div><p className="eyebrow">КАТЕГОРИИ</p><h3>Лимиты по расходам</h3></div>
                    <button className="text-button" type="button" onClick={() => setBudgetLines((current) => [...current, { categoryId: "", amount: "" }])}>+ Добавить</button>
                  </div>
                  {budgetLines.map((line, index) => (
                    <div className="budget-line-editor" key={index}>
                      <select
                        aria-label="Категория бюджета"
                        value={line.categoryId}
                        onChange={(event) => setBudgetLines((current) => current.map((item, itemIndex) => itemIndex === index ? { ...item, categoryId: event.target.value } : item))}
                      >
                        <option value="">Категория расходов</option>
                        {categories.filter((category) => category.category_type === "expense").map((category) => <option key={category.id} value={category.id}>{category.name}</option>)}
                      </select>
                      <input
                        aria-label="Лимит категории"
                        inputMode="decimal"
                        value={line.amount}
                        onChange={(event) => setBudgetLines((current) => current.map((item, itemIndex) => itemIndex === index ? { ...item, amount: event.target.value } : item))}
                        placeholder="Лимит"
                      />
                      <button className="small-add-button remove-budget-line" type="button" aria-label="Удалить строку" onClick={() => setBudgetLines((current) => current.filter((_, itemIndex) => itemIndex !== index))}>×</button>
                    </div>
                  ))}
                  <p className="form-hint">Можно задать только общий лимит, только категории или оба уровня сразу.</p>
                </div>
                <button className="primary-button wide-field" type="submit" disabled={busy || !isOnline}>Сохранить бюджет</button>
                {!isOnline && <p className="form-hint wide-field">Создание бюджета требует подключения к серверу.</p>}
              </form>
            </section>
          )}

          <section className="budget-list">
            {budgets.length === 0 ? (
              <div className="empty-state">
                <strong>Бюджетов пока нет</strong>
                <p>Создайте месячный или произвольный бюджет и задайте общий либо категорийные лимиты.</p>
              </div>
            ) : (
              budgets.map((budget) => {
                const minorUnits = currencyFor(budget.currency_code)?.minor_units ?? 2;
                const usage = Math.max(0, Number(budget.usage_percent ?? "0"));
                const progress = Math.min(100, usage);
                return (
                  <article className="surface-card budget-card" key={budget.id}>
                    <div className="section-heading">
                      <div>
                        <p className="eyebrow">{budget.period_type === "monthly" ? "МЕСЯЧНЫЙ БЮДЖЕТ" : "ПРОИЗВОЛЬНЫЙ ПЕРИОД"}</p>
                        <h3>{budget.name}</h3>
                      </div>
                      <button className="text-button" onClick={() => handleArchiveBudget(budget.id, budget.version)} disabled={busy}>В архив</button>
                    </div>
                    <p className="muted">{dateLabel(budget.start_date)} — {dateLabel(budget.end_date)} · {budget.currency_code}</p>
                    <div className="budget-summary-values">
                      <div><span>Потрачено</span><strong><CurrencyAmount amountMinor={budget.total_spent_minor} currency={budget.currency_code} minorUnits={minorUnits} /></strong></div>
                      {budget.total_limit_minor !== null && (
                        <>
                          <div><span>Лимит</span><strong><CurrencyAmount amountMinor={budget.total_limit_minor} currency={budget.currency_code} minorUnits={minorUnits} /></strong></div>
                          <div><span>Осталось</span><strong className={budget.total_remaining_minor !== null && budget.total_remaining_minor < 0 ? "budget-over-limit" : ""}><CurrencyAmount amountMinor={budget.total_remaining_minor ?? 0} currency={budget.currency_code} minorUnits={minorUnits} /></strong></div>
                        </>
                      )}
                    </div>
                    {budget.total_limit_minor !== null && (
                      <div className="budget-progress" role="progressbar" aria-valuenow={Math.round(progress)} aria-valuemin={0} aria-valuemax={100}>
                        <span style={{ width: `${progress}%` }} />
                      </div>
                    )}
                    {budget.unconverted_allocations > 0 && (
                      <p className="budget-warning" role="status">
                        {budget.unconverted_allocations} расходных записей не удалось пересчитать по историческому курсу. Итог неполный.
                      </p>
                    )}
                    {budget.limits.length > 0 && (
                      <div className="budget-category-lines">
                        {budget.limits.map((line) => (
                          <div className="budget-category-line" key={line.category_id}>
                            <div><strong>{line.category_name}</strong><span>{line.usage_percent}% использовано</span></div>
                            <div className="budget-category-amounts">
                              <CurrencyAmount amountMinor={line.spent_minor} currency={budget.currency_code} minorUnits={minorUnits} />
                              <span>/</span>
                              <CurrencyAmount amountMinor={line.limit_minor} currency={budget.currency_code} minorUnits={minorUnits} />
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </article>
                );
              })
            )}
          </section>
        </>
      )}


      {view === "analytics" && (
        <>
          <div className="page-title-row">
            <div><p className="eyebrow">ДВИЖЕНИЕ ДЕНЕГ</p><h2 className="page-title">Аналитика</h2></div>
          </div>
          <section className="surface-card analytics-filters">
            <label>С даты
              <input type="date" value={analyticsFrom} onChange={(event) => setAnalyticsFrom(event.target.value)} />
            </label>
            <label>По дату
              <input type="date" value={analyticsTo} onChange={(event) => setAnalyticsTo(event.target.value)} />
            </label>
            <label>Валюта отчёта
              <select value={analyticsCurrency} onChange={(event) => setAnalyticsCurrency(event.target.value)}>
                {currencies.map((currency) => <option key={currency.code} value={currency.code}>{currency.code}</option>)}
              </select>
            </label>
            <button className="primary-button" onClick={handleRefreshAnalytics} disabled={busy || !isOnline}>Обновить</button>
          </section>

          {analytics ? (
            <>
              <section className="analytics-summary-grid">
                <article className="surface-card analytics-summary-card">
                  <span>Доходы</span>
                  <strong className="analytics-income"><CurrencyAmount amountMinor={analytics.income_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></strong>
                </article>
                <article className="surface-card analytics-summary-card">
                  <span>Расходы</span>
                  <strong className="analytics-expense"><CurrencyAmount amountMinor={analytics.expense_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></strong>
                </article>
                <article className="surface-card analytics-summary-card">
                  <span>Чистый поток</span>
                  <strong className={analytics.net_minor < 0 ? "budget-over-limit" : "analytics-income"}><CurrencyAmount amountMinor={analytics.net_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></strong>
                </article>
                <article className="surface-card analytics-summary-card">
                  <span>Доля сбережений</span>
                  <strong>{analytics.savings_rate_percent === null ? "—" : `${analytics.savings_rate_percent}%`}</strong>
                </article>
              </section>

              {!analytics.is_complete && (
                <p className="budget-warning analytics-warning" role="status">
                  {analytics.unconverted_allocations} записей не удалось пересчитать по историческому курсу. Суммы в отчёте неполные.
                </p>
              )}

              <section className="surface-card analytics-section">
                <div className="section-heading">
                  <div><p className="eyebrow">ПО МЕСЯЦАМ</p><h3>Доходы и расходы</h3></div>
                  <div className="analytics-legend"><span><i className="legend-income" /> Доходы</span><span><i className="legend-expense" /> Расходы</span></div>
                </div>
                {analytics.monthly.map((point) => {
                  const max = Math.max(1, ...analytics.monthly.flatMap((item) => [item.income_minor, item.expense_minor]));
                  return (
                    <div className="analytics-month-row" key={point.period}>
                      <strong>{point.period}</strong>
                      <div className="analytics-month-bars">
                        <div className="analytics-bar-track"><span className="analytics-bar-income" style={{ width: `${point.income_minor / max * 100}%` }} /></div>
                        <div className="analytics-bar-track"><span className="analytics-bar-expense" style={{ width: `${point.expense_minor / max * 100}%` }} /></div>
                      </div>
                      <div className="analytics-month-values">
                        <span className="analytics-income"><CurrencyAmount amountMinor={point.income_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></span>
                        <span className="analytics-expense"><CurrencyAmount amountMinor={point.expense_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></span>
                      </div>
                    </div>
                  );
                })}
              </section>

              <section className="surface-card analytics-section">
                <div className="section-heading">
                  <div><p className="eyebrow">РАСХОДЫ</p><h3>По категориям</h3></div>
                </div>
                {analytics.expense_categories.length === 0 ? (
                  <p className="muted">За выбранный период расходов нет.</p>
                ) : analytics.expense_categories.map((item) => (
                  <div className="analytics-category-row" key={item.category_id}>
                    <div className="analytics-category-heading"><strong>{item.category_name}</strong><span>{item.share_percent}%</span></div>
                    <div className="analytics-category-track"><span style={{ width: `${Math.min(100, Number(item.share_percent))}%` }} /></div>
                    <strong><CurrencyAmount amountMinor={item.amount_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></strong>
                  </div>
                ))}
              </section>

              <section className="surface-card analytics-section">
                <div className="section-heading">
                  <div><p className="eyebrow">ДОХОДЫ</p><h3>По категориям</h3></div>
                </div>
                {analytics.income_categories.length === 0 ? (
                  <p className="muted">За выбранный период доходов нет.</p>
                ) : analytics.income_categories.map((item) => (
                  <div className="analytics-category-row" key={item.category_id}>
                    <div className="analytics-category-heading"><strong>{item.category_name}</strong><span>{item.share_percent}%</span></div>
                    <div className="analytics-category-track income-track"><span style={{ width: `${Math.min(100, Number(item.share_percent))}%` }} /></div>
                    <strong><CurrencyAmount amountMinor={item.amount_minor} currency={analytics.currency_code} minorUnits={currencyFor(analytics.currency_code)?.minor_units ?? 2} /></strong>
                  </div>
                ))}
              </section>
            </>
          ) : (
            <div className="empty-state"><strong>Нет данных аналитики</strong><p>Подключитесь к сети и обновите отчёт.</p></div>
          )}
        </>
      )}

      {view === "receipts" && (
        <>
          <div className="page-title-row">
            <div><p className="eyebrow">ДОКУМЕНТЫ И ПОКУПКИ</p><h2 className="page-title">Чеки</h2></div>
            <label className={isOnline && !busy ? "primary-button receipt-upload-button" : "primary-button receipt-upload-button disabled"}>
              + Загрузить чек
              <input
                type="file"
                accept="image/*,application/pdf"
                capture="environment"
                onChange={handleReceiptUpload}
                disabled={!isOnline || busy}
              />
            </label>
          </div>
          <div className="receipts-layout">
            <section className="receipt-list">
              {receipts.length === 0 ? (
                <div className="empty-state">
                  <strong>Чеков пока нет</strong>
                  <p>Загрузите фотографию или PDF. Оригиналы хранятся отдельно от публичных файлов приложения.</p>
                </div>
              ) : receipts.map((receipt) => (
                <button
                  type="button"
                  className={selectedReceiptId === receipt.id ? "receipt-list-card selected" : "receipt-list-card"}
                  key={receipt.id}
                  onClick={() => handleSelectReceipt(receipt)}
                >
                  <span className="receipt-list-top">
                    <strong>{receipt.merchant_name || receipt.original_filename}</strong>
                    <span className={`receipt-status receipt-status-${receipt.status}`}>
                      {receipt.status === "confirmed" ? "Проведён" : receipt.status === "rejected" ? "Отклонён" : receipt.status === "needs_review" ? "Проверка" : "Загружен"}
                    </span>
                  </span>
                  <span>{receipt.local_date ? dateLabel(receipt.local_date) : "Дата не указана"}</span>
                  <span className="receipt-list-bottom">
                    <small>{receipt.items.length} поз.</small>
                    <strong>
                      {receipt.total_minor !== null && receipt.currency_code
                        ? <CurrencyAmount amountMinor={receipt.total_minor} currency={receipt.currency_code} minorUnits={currencyFor(receipt.currency_code)?.minor_units ?? 2} />
                        : "Сумма не указана"}
                    </strong>
                  </span>
                </button>
              ))}
            </section>

            <section className="receipt-detail">
              {(() => {
                const selectedReceipt = receipts.find((receipt) => receipt.id === selectedReceiptId);
                if (!selectedReceipt) {
                  return <div className="empty-state"><strong>Выберите чек</strong><p>Данные и товарные позиции появятся здесь.</p></div>;
                }
                const minorUnits = currencyFor(receiptCurrency)?.minor_units ?? 2;
                const isClosed = selectedReceipt.status === "confirmed" || selectedReceipt.status === "rejected";
                const itemsTotal = selectedReceipt.items.reduce((sum, item) => sum + (item.total_minor ?? 0), 0);
                return (
                  <>
                    <div className="section-heading receipt-detail-heading">
                      <div>
                        <p className="eyebrow">ПРОВЕРКА ДОКУМЕНТА</p>
                        <h3>{selectedReceipt.merchant_name || selectedReceipt.original_filename}</h3>
                      </div>
                      <a className="text-button" href={api.receiptFileUrl(selectedReceipt.id)} target="_blank" rel="noreferrer">Оригинал ↗</a>
                    </div>
                    <div className="receipt-ocr-note">
                      <p>
                        {selectedReceipt.ocr_status === "not_started"
                          ? "Чек загружен. Можно автоматически распознать его и затем проверить результат."
                          : `Статус распознавания: ${selectedReceipt.ocr_status}`}
                      </p>
                      {!isClosed && (
                        <button
                          className="text-button"
                          type="button"
                          onClick={() => handleAnalyzeReceipt(selectedReceipt.id, selectedReceipt.ocr_status === "completed")}
                          disabled={busy || !isOnline || selectedReceipt.ocr_status === "pending"}
                        >
                          {selectedReceipt.ocr_status === "completed" ? "Повторить распознавание" : "Распознать чек автоматически"}
                        </button>
                      )}
                      {selectedReceipt.ocr_error && <p className="budget-warning">{selectedReceipt.ocr_error}</p>}
                      {(selectedReceipt.recognition_data?.warnings ?? []).map((warning, index) => (
                        <p className="budget-warning" key={`${selectedReceipt.id}-warning-${index}`}>{warning}</p>
                      ))}
                    </div>

                    <form className="form-grid receipt-details-form" onSubmit={handleSaveReceiptDetails}>
                      <label className="wide-field">Магазин
                        <input value={receiptMerchant} onChange={(event) => { setReviewedReceiptId(null); setReceiptMerchant(event.target.value); }} disabled={isClosed} placeholder="Название магазина" />
                      </label>
                      <label>Дата и время
                        <input type="datetime-local" value={receiptDate} onChange={(event) => { setReviewedReceiptId(null); setReceiptDate(event.target.value); }} disabled={isClosed} required />
                      </label>
                      <label>Валюта
                        <select value={receiptCurrency} onChange={(event) => { setReviewedReceiptId(null); setReceiptCurrency(event.target.value); setReceiptAccountId(""); }} disabled={isClosed}>
                          {currencies.map((currency) => <option key={currency.code} value={currency.code}>{currency.code}</option>)}
                        </select>
                      </label>
                      <label className="wide-field">Итого по чеку
                        <input value={receiptTotal} onChange={(event) => { setReviewedReceiptId(null); setReceiptTotal(event.target.value); }} inputMode="decimal" disabled={isClosed} required />
                      </label>
                      {!isClosed && <button className="primary-button wide-field" type="submit" disabled={busy || !isOnline}>Сохранить данные чека</button>}
                    </form>

                    <div className="receipt-items-section">
                      <div className="section-heading">
                        <div><p className="eyebrow">ПОЗИЦИИ</p><h3>Товары и категории</h3></div>
                        <span className="muted">{selectedReceipt.items.length} поз.</span>
                      </div>
                      {selectedReceipt.items.length > 0 && selectedReceipt.items.map((item) => (
                        <ReceiptItemEditor
                          key={item.id}
                          item={item}
                          categories={categories}
                          currency={receiptCurrency}
                          minorUnits={minorUnits}
                          busy={busy || isClosed}
                          onSave={handleUpdateReceiptItem}
                          onDelete={handleDeleteReceiptItem}
                        />
                      ))}
                      {!isClosed && (
                        <form className="receipt-add-item-form" onSubmit={handleAddReceiptItem}>
                          <strong>Добавить позицию</strong>
                          <label>Название товара
                            <input value={receiptItemName} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemName(event.target.value); }} required placeholder="Например, Молоко 1 л" />
                          </label>
                          <div className="receipt-item-edit-grid">
                            <label>Количество
                              <input value={receiptItemQuantity} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemQuantity(event.target.value); }} inputMode="decimal" required />
                            </label>
                            <label>Ед.
                              <input value={receiptItemUnit} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemUnit(event.target.value); }} placeholder="шт." />
                            </label>
                            <label>Цена за ед.
                              <input value={receiptItemPrice} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemPrice(event.target.value); }} inputMode="decimal" />
                            </label>
                            <label>Скидка
                              <input value={receiptItemDiscount} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemDiscount(event.target.value); }} inputMode="decimal" />
                            </label>
                            <label>Итого
                              <input value={receiptItemTotal} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemTotal(event.target.value); }} inputMode="decimal" required />
                            </label>
                            <label>Категория
                              <select value={receiptItemCategoryId} onChange={(event) => { setReviewedReceiptId(null); setReceiptItemCategoryId(event.target.value); }} required>
                                <option value="">Выберите</option>
                                {categories.filter((category) => category.category_type === "expense").map((category) => <option key={category.id} value={category.id}>{category.name}</option>)}
                              </select>
                            </label>
                          </div>
                          <button className="primary-button" type="submit" disabled={busy || !isOnline}>Добавить товар</button>
                        </form>
                      )}
                    </div>

                    {!isClosed && (
                      <div className="receipt-confirm-panel">
                        <div className="receipt-total-check">
                          <span>Сумма позиций</span>
                          <strong><CurrencyAmount amountMinor={itemsTotal} currency={receiptCurrency} minorUnits={minorUnits} /></strong>
                          <span>Итог чека</span>
                          <strong>{selectedReceipt.total_minor === null ? "—" : <CurrencyAmount amountMinor={selectedReceipt.total_minor} currency={receiptCurrency} minorUnits={minorUnits} />}</strong>
                        </div>
                        {selectedReceipt.total_minor !== itemsTotal && (
                          <p className="budget-warning">Сумма позиций должна совпадать с итогом чека перед проведением.</p>
                        )}
                        <label className="receipt-review-confirm">
                          <input
                            type="checkbox"
                            checked={reviewedReceiptId === selectedReceipt.id}
                            onChange={(event) => setReviewedReceiptId(event.target.checked ? selectedReceipt.id : null)}
                          />
                          Я проверил магазин, дату, валюту, итог и каждую товарную позицию с её категорией.
                        </label>
                        <label>Счёт списания
                          <select value={receiptAccountId} onChange={(event) => setReceiptAccountId(event.target.value)}>
                            <option value="">Выберите счёт {receiptCurrency}</option>
                            {accounts.filter((account) => account.currency_code === receiptCurrency).map((account) => <option key={account.id} value={account.id}>{account.name}</option>)}
                          </select>
                        </label>
                        <div className="receipt-confirm-actions">
                          <button className="primary-button" type="button" onClick={handleConfirmReceipt} disabled={busy || !isOnline || reviewedReceiptId !== selectedReceipt.id || selectedReceipt.items.length === 0 || selectedReceipt.total_minor !== itemsTotal}>Провести расход</button>
                          <button className="text-button danger-text" type="button" onClick={handleRejectReceipt} disabled={busy || !isOnline}>Отклонить чек</button>
                        </div>
                      </div>
                    )}
                    {selectedReceipt.status === "confirmed" && <p className="receipt-closed-note">Чек проведён. Операция: {selectedReceipt.transaction_id}</p>}
                    {selectedReceipt.status === "rejected" && <p className="receipt-closed-note">Чек отклонён.</p>}
                  </>
                );
              })()}
            </section>
          </div>
        </>
      )}

      {view === "settings" && (
        <>
          <div className="page-title-row">
            <div><p className="eyebrow">БЕЗОПАСНОСТЬ</p><h2 className="page-title">Настройки</h2></div>
          </div>
          <section className="surface-card settings-card">
            <div className="section-heading">
              <div><p className="eyebrow">БЫСТРЫЙ ВХОД</p><h3>Face ID и Passkey</h3></div>
              <span className="status-pill">{passkeys.length} активных</span>
            </div>
            <p className="muted">Passkey позволяет входить через Face ID на iPhone или биометрию совместимого устройства. Биометрические данные не передаются FinCore.</p>
            {!passkeySupported && <p className="notice">Этот браузер или режим подключения не поддерживает WebAuthn. Для Passkey нужен HTTPS или localhost.</p>}
            {passkeySupported && <button className="primary-button settings-action" onClick={handleAddPasskey} disabled={busy}>＋ Добавить Face ID / Passkey</button>}
            {passkeys.length > 0 && (
              <div className="passkey-list">
                {passkeys.map((passkey) => (
                  <div className="passkey-row" key={passkey.credential_id}>
                    <div className="account-icon">◉</div>
                    <div className="account-meta">
                      <strong>{passkey.name}</strong>
                      <span>{passkey.device_type.replace("_", " ")} · добавлен {dateLabel(passkey.created_at.slice(0, 10))}</span>
                    </div>
                    <button className="text-button danger-text" onClick={() => handleDeletePasskey(passkey.credential_id)}>Удалить</button>
                  </div>
                ))}
              </div>
            )}
          </section>
          <section className="surface-card settings-card">
            <div className="section-heading">
              <div><p className="eyebrow">ОФИЦИАЛЬНЫЕ КУРСЫ</p><h3>Валюты к BYN</h3></div>
              <button className="secondary-button" onClick={handleSyncRates} disabled={busy || !isOnline}>Обновить НБРБ</button>
            </div>
            <p className="muted">Курс показывает количество BYN за одну единицу валюты. Ручная корректировка действует с указанной даты и сохраняется в истории.</p>
            {rateSyncMessage && <p className="success-note" role="status">{rateSyncMessage}</p>}
            {exchangeRates.length === 0 ? (
              <div className="empty-state compact-empty">
                <strong>Курсы ещё не загружены</strong>
                <p>Подключитесь к сети и запросите официальный курс НБРБ.</p>
              </div>
            ) : (
              <div className="rate-list">
                {exchangeRates.map((item) => (
                  <article className="rate-row" key={item.id}>
                    <div className="rate-meta">
                      <strong>{item.base_currency} / BYN</strong>
                      <span>{dateLabel(item.rate_date.slice(0, 10))} · {item.is_manual_override ? "Ручной курс" : "НБРБ"}</span>
                      {item.note && <small>{item.note}</small>}
                    </div>
                    <strong className="rate-value">{rateLabel(item.rate)} Br</strong>
                  </article>
                ))}
              </div>
            )}
            <div className="rate-override">
              <div className="section-heading">
                <div><p className="eyebrow">РУЧНАЯ КОРРЕКТИРОВКА</p><h3>Установить курс</h3></div>
              </div>
              <form className="form-grid" onSubmit={handleCreateRateOverride}>
                <label>Валюта
                  <select value={rateCurrency} onChange={(event) => setRateCurrency(event.target.value)}>
                    {currencies.filter((item) => item.code !== "BYN").map((item) => (
                      <option key={item.code} value={item.code}>{item.code} · {item.name}</option>
                    ))}
                  </select>
                </label>
                <label>BYN за 1 {rateCurrency}
                  <input value={rateValue} onChange={(event) => setRateValue(event.target.value)} inputMode="decimal" placeholder="3,750000" required />
                </label>
                <label>Дата действия
                  <input type="date" value={rateDate} onChange={(event) => setRateDate(event.target.value)} required />
                </label>
                <label className="wide-field">Причина / примечание
                  <input value={rateNote} onChange={(event) => setRateNote(event.target.value)} maxLength={500} placeholder="Необязательно" />
                </label>
                <button className="primary-button wide-field" type="submit" disabled={busy || !isOnline}>Сохранить ручной курс</button>
              </form>
            </div>
          </section>
          <section className="surface-card settings-card">
            <p className="eyebrow">ОСНОВНЫЕ ПАРАМЕТРЫ</p>
            <h3>Валюта отчётности</h3>
            <div className="setting-value"><CurrencyAmount amountMinor={0} currency="BYN" minorUnits={2} /><span>Белорусский рубль</span></div>
            <p className="muted">Все сводные суммы и аналитические отчёты пересчитываются в BYN по историческим официальным или ручным курсам.</p>
          </section>
          <section className="surface-card settings-card">
            <p className="eyebrow">ВАШИ ДАННЫЕ</p>
            <h3>Экспорт и резервная копия</h3>
            <p className="muted">JSON содержит финансовые данные, бюджеты и структуру чеков. ZIP дополнительно включает оригиналы загруженных чеков. Автоматические зашифрованные копии PostgreSQL и файлового хранилища создаются отдельным серверным заданием.</p>
            <div className="export-actions">
              <button className="primary-button" onClick={() => handleExport("archive")} disabled={busy || !isOnline}>Скачать полный архив ZIP</button>
              <button className="secondary-button" onClick={() => handleExport("json")} disabled={busy || !isOnline}>Экспорт JSON</button>
              <button className="secondary-button" onClick={() => handleExport("csv")} disabled={busy || !isOnline}>Экспорт операций CSV</button>
            </div>
            {!isOnline && <p className="form-hint">Экспорт доступен после восстановления подключения.</p>}
          </section>
          <button className="secondary-button logout-button" onClick={handleLogout} disabled={busy}>Выйти из FinCore</button>
        </>
      )}

      <footer className="app-footer">FinCore · личная финансовая система</footer>
    </main>
  );
}

function PendingList({ items }: { items: PendingTransaction[] }) {
  return (
    <section className="pending-list-section">
      <div className="section-heading">
        <div><p className="eyebrow">ЛОКАЛЬНАЯ ОЧЕРЕДЬ</p><h3>Ожидают синхронизации</h3></div>
        <span className="status-pill">{items.length}</span>
      </div>
      <div className="transaction-list">
        {items.map((item) => (
          <article className="transaction-row" key={item.idempotencyKey}>
            <div className="transaction-icon pending-icon">◷</div>
            <div className="transaction-meta">
              <strong>{item.payload.description || transactionLabel(item.payload.transaction_type)}</strong>
              <span>{dateLabel(item.payload.local_date)} · сохранено на устройстве</span>
            </div>
            <span className="pending-state">{item.lastError ? "Повтор" : "В очереди"}</span>
          </article>
        ))}
      </div>
    </section>
  );
}

function accountTypeLabel(type: string): string {
  const labels: Record<string, string> = {
    bank: "Банк",
    card: "Карта",
    cash: "Наличные",
    savings: "Накопительный",
    other: "Другой",
  };
  return labels[type] ?? type;
}

function TransactionList({
  transactions,
  currencies,
  accounts,
}: {
  transactions: Transaction[];
  currencies: Currency[];
  accounts: Account[];
}) {
  if (transactions.length === 0) {
    return (
      <div className="empty-state compact-empty">
        <strong>Операций пока нет</strong>
        <p>Добавьте доход, расход, перевод или обмен, чтобы начать историю.</p>
      </div>
    );
  }

  return (
    <div className="transaction-list">
      {transactions.map((transaction) => {
        const movement = transaction.movements[0];
        const targetMovement = transaction.movements[1];
        const account = accounts.find((item) => item.id === movement?.account_id);
        const targetAccount = accounts.find((item) => item.id === targetMovement?.account_id);
        const currency = currencies.find((item) => item.code === movement?.currency_code);
        const targetCurrency = currencies.find((item) => item.code === targetMovement?.currency_code);
        const feeCurrency = currencies.find((item) => item.code === transaction.exchange_fee_currency_code);
        const amountMinor = movement?.amount_minor ?? 0;
        const isIncome = transaction.transaction_type === "income";
        const isTransfer = transaction.transaction_type === "transfer";
        const isExchange = transaction.transaction_type === "fx_exchange";
        const title = transaction.description || (
          isExchange
            ? `Обмен ${movement?.currency_code ?? ""} → ${targetMovement?.currency_code ?? ""}`
            : transactionLabel(transaction.transaction_type)
        );
        return (
          <article className="transaction-row" key={transaction.id}>
            <div className={isIncome ? "transaction-icon income-icon" : isTransfer || isExchange ? "transaction-icon transfer-icon" : "transaction-icon expense-icon"}>
              {isIncome ? "↙" : isTransfer || isExchange ? "⇄" : "↗"}
            </div>
            <div className="transaction-meta">
              <strong>{title}</strong>
              <span>
                {dateLabel(transaction.local_date)} · {account?.name ?? transactionLabel(transaction.transaction_type)}
                {isExchange && targetAccount ? ` → ${targetAccount.name}` : ""}
              </span>
            </div>
            {isExchange ? (
              <div className="exchange-transaction-amount">
                <strong>
                  −<CurrencyAmount
                    amountMinor={transaction.exchange_source_amount_minor ?? Math.abs(amountMinor)}
                    currency={movement?.currency_code ?? "BYN"}
                    minorUnits={currency?.minor_units ?? 2}
                  />
                </strong>
                <strong>
                  +<CurrencyAmount
                    amountMinor={transaction.exchange_target_amount_minor ?? Math.abs(targetMovement?.amount_minor ?? 0)}
                    currency={targetMovement?.currency_code ?? "BYN"}
                    minorUnits={targetCurrency?.minor_units ?? 2}
                  />
                </strong>
                {transaction.exchange_rate != null && (
                  <small>
                    Курс: 1 {movement?.currency_code ?? ""} = {rateLabel(String(transaction.exchange_rate))} {targetMovement?.currency_code ?? ""}
                  </small>
                )}
                {(transaction.exchange_fee_minor ?? 0) > 0 && (
                  <small>
                    Комиссия: <CurrencyAmount
                      amountMinor={transaction.exchange_fee_minor ?? 0}
                      currency={transaction.exchange_fee_currency_code ?? "BYN"}
                      minorUnits={feeCurrency?.minor_units ?? 2}
                    />
                  </small>
                )}
              </div>
            ) : (
              <div className={isIncome ? "transaction-amount positive" : isTransfer ? "transaction-amount" : "transaction-amount negative"}>
                <CurrencyAmount
                  amountMinor={Math.abs(amountMinor)}
                  currency={movement?.currency_code ?? "BYN"}
                  minorUnits={currency?.minor_units ?? 2}
                />
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}


function ReceiptItemEditor({
  item,
  categories,
  currency,
  minorUnits,
  busy,
  onSave,
  onDelete,
}: {
  item: ReceiptItem;
  categories: Category[];
  currency: string;
  minorUnits: number;
  busy: boolean;
  onSave: (itemId: string, payload: ReceiptItemUpdatePayload) => void;
  onDelete: (itemId: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(item.name);
  const [quantity, setQuantity] = useState(String(item.quantity));
  const [unit, setUnit] = useState(item.unit ?? "");
  const [unitPrice, setUnitPrice] = useState(
    item.unit_price_minor === null ? "" : amountInputFromMinor(item.unit_price_minor, minorUnits),
  );
  const [discount, setDiscount] = useState(amountInputFromMinor(item.discount_minor, minorUnits));
  const [total, setTotal] = useState(
    item.total_minor === null ? "" : amountInputFromMinor(item.total_minor, minorUnits),
  );
  const [categoryId, setCategoryId] = useState(item.category_id ?? "");

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSave(item.id, {
      name: name.trim(),
      quantity,
      unit: unit.trim() || null,
      unit_price_minor: unitPrice.trim() ? parseAmount(unitPrice, minorUnits) : null,
      discount_minor: parseAmount(discount || "0", minorUnits),
      total_minor: parseAmount(total, minorUnits),
      category_id: categoryId || null,
    });
    setEditing(false);
  }

  if (!editing) {
    const categoryName = categories.find((category) => category.id === item.category_id)?.name ?? "Категория не выбрана";
    return (
      <article className="receipt-item-row">
        <div className="receipt-item-main">
          <strong>{item.name}</strong>
          <span>{item.quantity} {item.unit ?? ""} · {categoryName}</span>
          {item.category_source === "rule" && (
            <span className="receipt-confidence">Категория по вашему правилу</span>
          )}
          {item.category_source === "user" && (
            <span className="receipt-confidence">Категория подтверждена вами</span>
          )}
          {item.category_source === "ai" && item.confidence !== null && item.confidence !== undefined && (
            <span className={Number(item.confidence) < 0.75 ? "receipt-confidence-low" : "receipt-confidence"}>
              Уверенность AI: {Math.round(Number(item.confidence) * 100)}%
            </span>
          )}
        </div>
        <strong className="receipt-item-total">
          {item.total_minor === null ? "—" : <CurrencyAmount amountMinor={item.total_minor} currency={currency} minorUnits={minorUnits} />}
        </strong>
        <div className="receipt-item-actions">
          <button className="text-button" type="button" onClick={() => setEditing(true)} disabled={busy}>Изменить</button>
          <button className="text-button danger-text" type="button" onClick={() => onDelete(item.id)} disabled={busy}>Удалить</button>
        </div>
      </article>
    );
  }

  return (
    <form className="receipt-item-edit" onSubmit={save}>
      <label>Название
        <input value={name} onChange={(event) => setName(event.target.value)} required />
      </label>
      <div className="receipt-item-edit-grid">
        <label>Количество
          <input value={quantity} onChange={(event) => setQuantity(event.target.value)} inputMode="decimal" required />
        </label>
        <label>Ед.
          <input value={unit} onChange={(event) => setUnit(event.target.value)} />
        </label>
        <label>Цена за ед.
          <input value={unitPrice} onChange={(event) => setUnitPrice(event.target.value)} inputMode="decimal" />
        </label>
        <label>Скидка
          <input value={discount} onChange={(event) => setDiscount(event.target.value)} inputMode="decimal" />
        </label>
        <label>Итого
          <input value={total} onChange={(event) => setTotal(event.target.value)} inputMode="decimal" required />
        </label>
        <label>Категория
          <select value={categoryId} onChange={(event) => setCategoryId(event.target.value)} required>
            <option value="">Выберите</option>
            {categories.filter((category) => category.category_type === "expense").map((category) => (
              <option key={category.id} value={category.id}>{category.name}</option>
            ))}
          </select>
        </label>
      </div>
      <div className="receipt-item-actions">
        <button className="primary-button" type="submit" disabled={busy}>Сохранить</button>
        <button className="text-button" type="button" onClick={() => setEditing(false)}>Отмена</button>
      </div>
    </form>
  );
}
