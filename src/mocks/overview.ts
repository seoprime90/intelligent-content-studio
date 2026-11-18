/**
 * DEMO DATA ONLY. Not loaded from any backend. Replace with FastAPI queries later.
 */
import type { ActivityItem, ContentProject, Kpi, LifecycleStage } from "@/types/domain";

const T = "demo-tenant";

export const DEMO_KPIS: Kpi[] = [
  { id: "projects", label: "پروژه‌های فعال", value: 12, deltaPct: 8, hint: "نسبت به ماه گذشته" },
  { id: "articles", label: "مقالات در جریان تولید", value: 47, deltaPct: 14, hint: "در همه مراحل" },
  {
    id: "review",
    label: "در انتظار بازبینی",
    value: 9,
    deltaPct: -5,
    hint: "نیازمند تأیید ویراستار",
  },
  {
    id: "keywords",
    label: "کلمات کلیدی برنامه‌ریزی‌شده",
    value: 318,
    deltaPct: 22,
    hint: "در خوشه‌های فعال",
  },
];

export const DEMO_PROJECTS: ContentProject[] = [
  {
    id: "p1",
    tenantId: T,
    title: "راهنمای جامع خرید لپ‌تاپ دانشجویی",
    primaryKeyword: "لپ تاپ دانشجویی",
    stage: "review",
    owner: "سارا احمدی",
    articleCount: 6,
    updatedAt: "2026-11-18T08:10:00Z",
  },
  {
    id: "p2",
    tenantId: T,
    title: "خوشه محتوایی تغذیه ورزشی",
    primaryKeyword: "مکمل پروتئین",
    stage: "drafting",
    owner: "علی رضایی",
    articleCount: 11,
    updatedAt: "2026-11-17T15:42:00Z",
  },
  {
    id: "p3",
    tenantId: T,
    title: "سری آموزشی بازاریابی ایمیلی",
    primaryKeyword: "ایمیل مارکتینگ",
    stage: "seo_prep",
    owner: "مریم کریمی",
    articleCount: 4,
    updatedAt: "2026-11-17T11:05:00Z",
  },
  {
    id: "p4",
    tenantId: T,
    title: "مقایسه بیمه‌های درمان تکمیلی",
    primaryKeyword: "بیمه تکمیلی",
    stage: "assembly",
    owner: "سارا احمدی",
    articleCount: 3,
    updatedAt: "2026-11-16T09:30:00Z",
  },
  {
    id: "p5",
    tenantId: T,
    title: "راهنمای سفر به شمال در پاییز",
    primaryKeyword: "سفر به شمال",
    stage: "ready",
    owner: "حامد نوری",
    articleCount: 5,
    updatedAt: "2026-11-15T18:20:00Z",
  },
  {
    id: "p6",
    tenantId: T,
    title: "خوشه کلمات خانه هوشمند",
    primaryKeyword: "خانه هوشمند",
    stage: "keyword_planning",
    owner: "علی رضایی",
    articleCount: 0,
    updatedAt: "2026-11-15T10:00:00Z",
  },
];

export const DEMO_STAGE_COUNTS: Record<LifecycleStage, number> = {
  keyword_planning: 8,
  drafting: 14,
  assembly: 7,
  seo_prep: 6,
  review: 9,
  ready: 3,
  published: 21,
};

export const DEMO_ACTIVITY: ActivityItem[] = [
  {
    id: "a1",
    tenantId: T,
    actor: "سارا احمدی",
    action: "پیش‌نویس را برای بازبینی ارسال کرد",
    target: "لپ‌تاپ‌های زیر ۳۰ میلیون",
    at: "2026-11-18T08:10:00Z",
  },
  {
    id: "a2",
    tenantId: T,
    actor: "مریم کریمی",
    action: "متادیتای سئو را تکمیل کرد",
    target: "نرخ باز شدن ایمیل",
    at: "2026-11-17T16:02:00Z",
  },
  {
    id: "a3",
    tenantId: T,
    actor: "علی رضایی",
    action: "۱۲ کلمه کلیدی به خوشه افزود",
    target: "تغذیه ورزشی",
    at: "2026-11-17T13:40:00Z",
  },
  {
    id: "a4",
    tenantId: T,
    actor: "حامد نوری",
    action: "مقاله را آماده انتشار علامت زد",
    target: "جاده چالوس در پاییز",
    at: "2026-11-16T19:15:00Z",
  },
];
