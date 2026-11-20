/**
 * Deterministic demo data for UI-02 (inventory, keywords, intent, clusters).
 * Fictional content only; no search volume (GSC does not provide it).
 */
import type {
  ContentItem,
  IntentClassification,
  KeywordRecord,
  SearchIntent,
  SiteId,
  TopicCluster,
  WpStatus,
} from "@/types/domain";

const T = "tenant-demo-001";

export interface KiSiteData {
  inventory: ContentItem[];
  keywords: KeywordRecord[];
  intents: IntentClassification[];
  clusters: TopicCluster[];
}

interface SiteSpec {
  siteId: SiteId;
  prefix: string;
  brand: string;
  seed: number;
  contentCount: number;
  modsPerCluster: number;
  clusters: { name: string; topic: string; base: string; category: string }[];
}

const MODS: { m: string; intent: SearchIntent }[] = [
  { m: "خرید", intent: "transactional" },
  { m: "قیمت", intent: "commercial" },
  { m: "بهترین", intent: "commercial" },
  { m: "راهنمای انتخاب", intent: "informational" },
  { m: "مقایسه", intent: "commercial" },
  { m: "BRAND", intent: "navigational" },
  { m: "نحوه نگهداری", intent: "informational" },
  { m: "ارزان", intent: "transactional" },
  { m: "انواع", intent: "informational" },
  { m: "سفارش آنلاین", intent: "transactional" },
];

const EVIDENCE: Record<SearchIntent, string[]> = {
  informational: ["واژه‌های پرسشی یا آموزشی در عبارت", "نتایج غالب: مقاله و راهنما (نمایشی)"],
  commercial: ["واژه‌های مقایسه یا ارزیابی", "نتایج غالب: فهرست بهترین‌ها (نمایشی)"],
  transactional: ["واژه‌های خرید یا سفارش", "نتایج غالب: صفحه محصول (نمایشی)"],
  navigational: ["نام برند در عبارت", "نتیجه اول: صفحه اصلی برند (نمایشی)"],
};

const TITLES = ["راهنمای کامل", "بررسی", "۱۰ نکته درباره", "همه چیز درباره", "خرید"];
const STATUSES: WpStatus[] = ["publish", "publish", "publish", "draft", "pending", "private"];

function rng(seed: number) {
  let s = seed;
  return () => {
    s = (s * 1103515245 + 12345) % 2147483648;
    return s / 2147483648;
  };
}

function build(spec: SiteSpec): KiSiteData {
  const r = rng(spec.seed);
  const { siteId, prefix } = spec;
  const pad = (n: number) => String(n).padStart(3, "0");
  const clusters: TopicCluster[] = [];
  const keywords: KeywordRecord[] = [];
  const intents: IntentClassification[] = [];
  const inventory: ContentItem[] = [];

  for (let i = 0; i < spec.contentCount; i++) {
    const c = spec.clusters[i % spec.clusters.length]!;
    inventory.push({
      id: `${prefix}-ct-${pad(i + 1)}`,
      siteId,
      tenantId: T,
      title: `${TITLES[i % TITLES.length]} ${c.base}${i >= spec.clusters.length ? ` (${i + 1})` : ""}`,
      slug: `/${prefix}-${i % 7 === 0 ? "page" : "post"}-${i + 1}`,
      type: i % 7 === 0 ? "page" : "post",
      wpStatus: STATUSES[Math.floor(r() * STATUSES.length)]!,
      category: c.category,
      modifiedAt: new Date(Date.UTC(2026, 10, 18) - Math.floor(r() * 200) * 86400000).toISOString(),
      gscClicks: r() < 0.15 ? null : Math.floor(r() * 900),
      primaryKeywordId: null,
      focusKeyword: null,
    });
  }

  let kwIndex = 0;
  spec.clusters.forEach((c, ci) => {
    const clusterId = `${prefix}-cl-${pad(ci + 1)}`;
    const ids: string[] = [];
    for (let mi = 0; mi < spec.modsPerCluster; mi++) {
      const mod = MODS[mi % MODS.length]!;
      const id = `${prefix}-kw-${pad(++kwIndex)}`;
      const keyword = mod.m === "BRAND" ? `${c.base} ${spec.brand}` : `${mod.m} ${c.base}`;
      const content = inventory[(ci + mi * spec.clusters.length) % inventory.length]!;
      const association = mi === 0 ? "primary" : mi < 4 ? "secondary" : "unassigned";
      if (association === "primary" && !content.primaryKeywordId) {
        content.primaryKeywordId = id;
        content.focusKeyword = keyword;
      }
      const impressions = Math.floor(200 + r() * 9000);
      const ctr = +(0.4 + r() * 8).toFixed(2);
      keywords.push({
        id,
        siteId,
        tenantId: T,
        keyword,
        association,
        contentId: association === "unassigned" ? null : content.id,
        clusterId,
        gsc:
          r() < 0.1
            ? null
            : {
                impressions,
                clicks: Math.round((impressions * ctr) / 100),
                ctr,
                position: +(1 + r() * 40).toFixed(1),
              },
        opportunityScore: Math.floor(r() * 100),
        status: r() < 0.15 ? "new" : r() < 0.1 ? "ignored" : "tracked",
        searchVolume: null,
      });
      ids.push(id);
      const confidence = +(0.55 + r() * 0.42).toFixed(2);
      intents.push({
        id: `${prefix}-in-${pad(kwIndex)}`,
        siteId,
        tenantId: T,
        targetType: "keyword",
        targetId: id,
        suggested: mod.intent,
        confidence,
        explanation: `عبارت «${keyword}» با الگوی ${mod.intent === "navigational" ? "جستجوی برند" : `«${mod.m}»`} مطابقت دارد (توضیح نمایشی).`,
        evidence: EVIDENCE[mod.intent],
        review: confidence > 0.9 ? "approved" : "suggested",
        finalIntent: mod.intent,
      });
    }
    clusters.push({
      id: clusterId,
      siteId,
      tenantId: T,
      name: c.name,
      primaryTopic: c.topic,
      keywordIds: ids,
      confidence: +(0.6 + r() * 0.38).toFixed(2),
      status: ci % 3 === 0 ? "approved" : "suggested",
    });
  });

  inventory.slice(0, Math.min(8, inventory.length)).forEach((c, i) => {
    const intent: SearchIntent = c.title.startsWith("خرید") ? "transactional" : "informational";
    intents.push({
      id: `${prefix}-in-c${pad(i + 1)}`,
      siteId,
      tenantId: T,
      targetType: "content",
      targetId: c.id,
      suggested: intent,
      confidence: +(0.5 + r() * 0.45).toFixed(2),
      explanation: `ساختار و عنوان صفحه «${c.title}» نشان‌دهنده هدف ${intent === "transactional" ? "تراکنشی" : "اطلاعاتی"} است (توضیح نمایشی).`,
      evidence: EVIDENCE[intent],
      review: "suggested",
      finalIntent: intent,
    });
  });

  return { inventory, keywords, intents, clusters };
}

const SPECS: SiteSpec[] = [
  {
    siteId: "site-shop",
    prefix: "shop",
    brand: "آلفا",
    seed: 11,
    contentCount: 60,
    modsPerCluster: 10,
    clusters: [
      { name: "کفش کوهنوردی", topic: "کفش", base: "کفش کوهنوردی", category: "کفش" },
      { name: "کوله‌پشتی", topic: "کوله", base: "کوله‌پشتی سفری", category: "کوله" },
      { name: "چادر", topic: "کمپینگ", base: "چادر مسافرتی", category: "کمپینگ" },
      { name: "کیسه خواب", topic: "کمپینگ", base: "کیسه خواب", category: "کمپینگ" },
      { name: "پوشاک", topic: "لباس", base: "کاپشن کوهنوردی", category: "پوشاک" },
      { name: "جوراب", topic: "لباس", base: "جوراب کوهنوردی", category: "پوشاک" },
      { name: "باتوم", topic: "تجهیزات", base: "باتوم کوهنوردی", category: "تجهیزات" },
      { name: "چراغ", topic: "تجهیزات", base: "چراغ پیشانی", category: "تجهیزات" },
    ],
  },
  {
    siteId: "site-blog",
    prefix: "blog",
    brand: "بتا",
    seed: 23,
    contentCount: 25,
    modsPerCluster: 9,
    clusters: [
      { name: "سفر شمال", topic: "سفر داخلی", base: "تور شمال", category: "سفر" },
      { name: "رامسر", topic: "سفر داخلی", base: "هتل رامسر", category: "سفر" },
      { name: "آشپزی", topic: "سبک زندگی", base: "دستور غذای محلی", category: "آشپزی" },
      { name: "عکاسی", topic: "سرگرمی", base: "دوربین عکاسی", category: "عکاسی" },
    ],
  },
  {
    siteId: "site-old",
    prefix: "old",
    brand: "دلتا",
    seed: 37,
    contentCount: 8,
    modsPerCluster: 5,
    clusters: [
      { name: "آرشیو اخبار", topic: "اخبار", base: "اخبار فناوری", category: "اخبار" },
      { name: "آموزش", topic: "آموزش", base: "آموزش اکسل", category: "آموزش" },
    ],
  },
];

/** Keyed by siteId. `site-new` intentionally has no entry (empty state). */
export const DEMO_KI_DATA: Record<SiteId, KiSiteData> = Object.fromEntries(
  SPECS.map((s) => [s.siteId, build(s)]),
);
