const nf = new Intl.NumberFormat("fa-IR");
const df = new Intl.DateTimeFormat("fa-IR", {
  month: "long",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  timeZone: "Asia/Tehran",
});

export const faNumber = (n: number) => nf.format(n);
export const faDate = (iso: string) => df.format(new Date(iso));
