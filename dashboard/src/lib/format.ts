export function money(n: number, currency = "USD"): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    maximumFractionDigits: n && Math.abs(n) < 1 ? Math.min(16, 5 - Math.floor(Math.log10(Math.abs(n)))) : 2,
  }).format(n);
}

export function pct(n: number, digits = 2): string {
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}%`;
}

export function shortDate(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function pnlTone(v: number): "pos" | "neg" | "neu" {
  if (v > 0) return "pos";
  if (v < 0) return "neg";
  return "neu";
}
