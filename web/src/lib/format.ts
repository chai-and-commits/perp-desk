// Tabular, sign-explicit formatting. Colour is never the only cue: always show a sign or a side word.
export const usd = (n: number | null | undefined, dp = 2) =>
  n == null
    ? "—"
    : `${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp })}`;
export const signedUsd = (n: number | null | undefined) => (n == null ? "—" : `${n > 0 ? "+" : ""}${usd(n)}`);
export const num = (n: number | null | undefined, dp = 4) =>
  n == null ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: dp });
export const pct = (n: number | null | undefined, dp = 4) => (n == null ? "—" : `${(n * 100).toFixed(dp)}%`);
export const ts = (s: string | null | undefined) =>
  s ? new Date(s).toISOString().replace("T", " ").slice(0, 19) + "Z" : "—";
