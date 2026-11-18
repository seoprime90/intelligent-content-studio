/** Demo sites and site-scoped Keyword Intelligence data. Fictional domains (.example). */
import type { Site, SiteDashboardData, SiteTrendPoint } from "@/types/domain";

const T = "tenant-demo-001";

export const DEMO_SITES: Site[] = [
  {
    siteId: "site-shop",
    tenantId: T,
    name: "فروشگاه نمونه آلفا",
    domain: "alpha-shop.example",
    status: "active",
    connections: { wordpress: "demo_connected", rankmath: "demo_connected", gsc: "demo_connected" },
    lastSyncAt: "2026-11-18T08:30:00Z",
  },
  {
    siteId: "site-blog",
    tenantId: T,
    name: "مجله نمونه بتا",
    domain: "beta-mag.example",
    status: "active",
    connections: { wordpress: "demo_connected", rankmath: "not_connected", gsc: "error" },
    lastSyncAt: "2026-11-16T14:10:00Z",
  },
  {
    siteId: "site-new",
    tenantId: T,
    name: "سایت تازه گاما",
    domain: "gamma-new.example",
    status: "active",
    connections: { wordpress: "not_connected", rankmath: "not_connected", gsc: "not_connected" },
    lastSyncAt: null,
  },
  {
    siteId: "site-old",
    tenantId: T,
    name: "سایت آرشیوی دلتا",
    domain: "delta-archive.example",
    status: "inactive",
    connections: { wordpress: "demo_connected", rankmath: "demo_connected", gsc: "not_connected" },
    lastSyncAt: "2026-09-02T10:00:00Z",
  },
];

function trend(base: number, ctr: number, pos: number, growth: number): SiteTrendPoint[] {
  return Array.from({ length: 12 }, (_, i) => {
    const d = new Date(Date.UTC(2026, 7, 31) + i * 7 * 86400000);
    const wave = 1 + Math.sin(i / 1.7) * 0.08;
    const impressions = Math.round(base * (1 + growth * i) * wave);
    const c = +(ctr + Math.sin(i / 2) * 0.3 + growth * i * 4).toFixed(2);
    return {
      date: d.toISOString().slice(0, 10),
      impressions,
      clicks: Math.round((impressions * c) / 100),
      ctr: c,
      position: +(pos - growth * i * 20 + Math.cos(i / 2) * 0.4).toFixed(1),
    };
  });
}

/** Keyed by siteId. A site without an entry has no demo data yet (empty state). */
export const DEMO_SITE_DASHBOARDS: Record<string, SiteDashboardData> = {
  "site-shop": {
    siteId: "site-shop",
    tenantId: T,
    kpis: {
      indexed_pages: 1284,
      keywords: 5630,
      clusters: 142,
      content_opportunities: 38,
      update_opportunities: 57,
      internal_links: 23,
    },
    trend: trend(48000, 3.1, 14.2, 0.03),
    activity: [
      {
        id: "a1",
        siteId: "site-shop",
        tenantId: T,
        action: "خوشه جدید ساخته شد",
        target: "کفش کوهنوردی",
        at: "2026-11-18T07:40:00Z",
      },
      {
        id: "a2",
        siteId: "site-shop",
        tenantId: T,
        action: "افت رتبه شناسایی شد",
        target: "کوله‌پشتی سفری",
        at: "2026-11-17T16:05:00Z",
      },
      {
        id: "a3",
        siteId: "site-shop",
        tenantId: T,
        action: "پیشنهاد پیوند داخلی",
        target: "راهنمای سایز کفش",
        at: "2026-11-17T09:20:00Z",
      },
    ],
    opportunities: [
      {
        id: "o1",
        siteId: "site-shop",
        tenantId: T,
        kind: "new_content",
        keyword: "بهترین کفش کوهنوردی زنانه",
        detail: "۲٬۴۰۰ جستجوی ماهانه، بدون صفحه هدف",
        impact: "high",
      },
      {
        id: "o2",
        siteId: "site-shop",
        tenantId: T,
        kind: "update",
        keyword: "خرید چادر مسافرتی",
        detail: "رتبه از ۴ به ۱۱ رسیده",
        impact: "high",
      },
      {
        id: "o3",
        siteId: "site-shop",
        tenantId: T,
        kind: "internal_link",
        keyword: "جوراب کوهنوردی",
        detail: "۶ صفحه مرتبط بدون پیوند",
        impact: "medium",
      },
    ],
  },
  "site-blog": {
    siteId: "site-blog",
    tenantId: T,
    kpis: {
      indexed_pages: 412,
      keywords: 1870,
      clusters: 46,
      content_opportunities: 14,
      update_opportunities: 21,
      internal_links: 9,
    },
    trend: trend(15000, 2.2, 21.5, -0.01),
    activity: [
      {
        id: "b1",
        siteId: "site-blog",
        tenantId: T,
        action: "خطای اتصال GSC (نمایشی)",
        target: "beta-mag.example",
        at: "2026-11-16T14:10:00Z",
      },
      {
        id: "b2",
        siteId: "site-blog",
        tenantId: T,
        action: "مقاله برای به‌روزرسانی علامت خورد",
        target: "راهنمای سفر شمال",
        at: "2026-11-15T11:00:00Z",
      },
    ],
    opportunities: [
      {
        id: "p1",
        siteId: "site-blog",
        tenantId: T,
        kind: "update",
        keyword: "سفر ارزان به شمال",
        detail: "CTR زیر میانگین با نمایش بالا",
        impact: "medium",
      },
      {
        id: "p2",
        siteId: "site-blog",
        tenantId: T,
        kind: "new_content",
        keyword: "جاهای دیدنی رامسر",
        detail: "رقبا پوشش داده‌اند",
        impact: "low",
      },
    ],
  },
  "site-old": {
    siteId: "site-old",
    tenantId: T,
    kpis: {
      indexed_pages: 96,
      keywords: 310,
      clusters: 12,
      content_opportunities: 2,
      update_opportunities: 18,
      internal_links: 0,
    },
    trend: trend(3000, 1.4, 32, -0.02),
    activity: [],
    opportunities: [],
  },
};
