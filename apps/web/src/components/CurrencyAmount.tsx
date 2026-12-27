type CurrencyAmountProps = {
  amountMinor: string | number;
  currency: string;
  minorUnits?: number;
};

export function CurrencyAmount({
  amountMinor,
  currency,
  minorUnits = 2,
}: CurrencyAmountProps) {
  if (typeof amountMinor === "number" && !Number.isSafeInteger(amountMinor)) {
    throw new RangeError("amountMinor must be a safe integer or an integer string.");
  }

  const minor = BigInt(amountMinor);
  const scale = 10n ** BigInt(minorUnits);
  const negative = minor < 0n;
  const absolute = negative ? -minor : minor;
  const whole = absolute / scale;
  const fraction = absolute % scale;
  const formattedWhole = new Intl.NumberFormat("ru-RU", {
    maximumFractionDigits: 0,
  }).format(whole);
  const formattedFraction = minorUnits > 0
    ? `,${fraction.toString().padStart(minorUnits, "0")}`
    : "";
  const formatted = `${negative ? "−" : ""}${formattedWhole}${formattedFraction}`;

  if (currency === "BYN") {
    return (
      <span className="currency-amount">
        {formatted}
        <span className="currency-symbol" role="img" aria-label="Знак белорусского рубля" />
      </span>
    );
  }

  return <span>{formatted} {currency}</span>;
}
