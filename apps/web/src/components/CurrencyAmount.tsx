import bynSymbol from "../assets/byn-symbol.svg";

type CurrencyAmountProps = {
  amountMinor: number;
  currency: string;
  minorUnits?: number;
};

const numberFormat = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function CurrencyAmount({
  amountMinor,
  currency,
  minorUnits = 2,
}: CurrencyAmountProps) {
  const amount = amountMinor / 10 ** minorUnits;
  const formatted = new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: minorUnits,
    maximumFractionDigits: minorUnits,
  }).format(amount);

  if (currency === "BYN") {
    return (
      <span className="currency-amount">
        {formatted}
        <img className="currency-symbol" src={bynSymbol} alt="Белорусский рубль" />
      </span>
    );
  }

  return <span>{formatted} {currency}</span>;
}
