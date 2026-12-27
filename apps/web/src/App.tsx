import { CurrencyAmount } from "./components/CurrencyAmount";

export default function App() {
  return (
    <main className="app-shell">
      <header className="topbar">
        <div className="brand-mark">F</div>
        <div>
          <p className="eyebrow">PERSONAL FINANCE</p>
          <h1>FinCore</h1>
        </div>
      </header>

      <section className="welcome-card" aria-labelledby="welcome-title">
        <p className="eyebrow">ФИНАНСОВАЯ СИСТЕМА</p>
        <h2 id="welcome-title">Контроль начинается с точных данных.</h2>
        <p className="muted">
          Рабочий каркас приложения создан. Следующий этап — финансовое ядро,
          счета и операции. Пока здесь нет фиктивных балансов и тестовых денег.
        </p>
        <div className="currency-preview">
          <span className="muted">Базовая валюта</span>
          <strong><CurrencyAmount amountMinor={125050} currency="BYN" /></strong>
        </div>
      </section>

      <section className="status-panel" aria-label="Статус проекта">
        <div className="status-dot" />
        <div>
          <strong>Основа приложения</strong>
          <p className="muted">Интерфейсный каркас · данные ещё не подключены</p>
        </div>
      </section>
    </main>
  );
}
