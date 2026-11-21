# Intelligent Content Studio

Build the initial foundation (Phase M0 + UI foundation of M1) for ICPE — Intelligent Content Production Engine, an internal-first, professional AI-assisted content operations platform.

APPROVED ARCHITECTURE DECISIONS
- Frontend: TanStack Start + React + TypeScript (use the native Lovable stack; do not migrate to Next.js).
- Backend: external Python 3.13+ FastAPI service. Do not implement business logic in the frontend or create a Lovable Cloud/Supabase backend.
- Database: external PostgreSQL, tenant-aware from day one, even though V1 UX is single-tenant.
- Future orchestration: LangGraph; automation: n8n (hybrid); model gateway: 9Router.
- External services planned: WordPress, Rank Math, Google Search Console, MinIO, Redis.
- This task is foundation and UI scaffolding only. Do not implement integrations, real authentication, database schemas, AI calls, publishing, workflows, or production backend yet. Use clearly identified mock/demo data only.

PRODUCT PURPOSE
ICPE manages the content lifecycle: SEO intelligence and keyword planning, content production, content + image assembly, SEO/link preparation, review/approval, and publishing readiness. Persian is the primary content language. The product is internal-use V1, single-tenant in UX, but must not bake tenant assumptions into future data/API design.

PHASE SCOPE
1. Create a coherent application shell and design system.
2. Build a polished, responsive admin dashboard with Persian RTL as the default direction and locale. Ensure correct RTL layout, navigation, tables, forms, icons, spacing, and text alignment. Use a professional editorial/AI operations visual language, not a generic landing page.
3. Add a persistent sidebar/navigation with these sections and sensible placeholder pages:
   - نمای کلی (Overview)
   - هوشمندی کلمات کلیدی (Keyword Intelligence)
   - پروژه‌های محتوا (Content Projects)
   - تولید محتوا (Content Production)
   - رسانه و تصاویر (Media Library)
   - سئو و آماده‌سازی انتشار (SEO & Publishing Preparation)
   - گردش‌کارها (Workflows)
   - اتصال‌ها (Integrations)
   - گزارش‌ها (Reports)
   - تنظیمات (Settings)
4. Overview page: useful KPI cards with explicitly demo values, recent content projects table, lifecycle/status distribution, recent activity, and a clear system-services panel showing integrations as "Not connected" or "Planned" (never pretend they are connected).
5. Add a top bar with page title/breadcrumb, global search UI (non-functional placeholder), notification affordance (non-functional placeholder), and user/profile menu placeholder.
6. Create reusable components and a consistent token system: typography, color, spacing, borders, radii, shadows, status badges, cards, buttons, form controls, tables, empty states, and responsive breakpoints. Use accessible contrast and keyboard-friendly controls.
7. Use a clean Persian-capable font stack; do not assume external font loading succeeds. Add a theme approach suitable for a light professional dashboard. Dark mode is optional and not required in this phase.
8. Add route structure and typed mock data separated from UI components. Keep modules feature-oriented and maintainable. Avoid a monolithic page component.
9. Add a visible "Demo data" indication wherever mock metrics/content could be mistaken for live system data.
10. Add an architecture note in the repository (e.g. docs/architecture/frontend-foundation.md) documenting the current frontend stack, external FastAPI boundary, planned services, and the fact that integrations/backend are not implemented yet.

IMPORTANT ENGINEERING CONSTRAINTS
- Do not enable Lovable Cloud or provision Supabase.
- Do not add API keys, credentials, secrets, or environment-specific URLs.
- Do not create fake working integrations or buttons that claim to perform real operations. Disabled/placeholder controls must be clearly indicated.
- Do not implement authentication by trusting client-side state. Auth will be designed with the external FastAPI backend later.
- Keep components small, typed, reusable, and accessible.
- Preserve the existing project instructions and Lovable-managed files. Do not rewrite Git history.
- Do not claim tests pass unless actually run. Run available lint/build checks if the environment supports them and report exact results.
- Do not publish or deploy the app.

Deliver a functional frontend foundation with navigation between placeholder pages, a polished Persian RTL overview dashboard, responsive behavior, mock data clearly labeled, and an architecture note. At the end, summarize files changed, routes created, checks actually run, and unresolved items.

This project was built with [Lovable](https://lovable.dev).

## Build with Lovable

Continue developing this project in the [Lovable editor](https://lovable.dev/projects/fa80ad75-ca56-4194-bf4a-e0d2837954c6).

- **Ship faster**: describe what you want to build and Lovable handles the code.
- **Stay in sync**: every change made in Lovable is committed straight to this repository.
- **Full ownership**: this code is yours. Push to `main` on GitHub and your changes sync back into Lovable, ready for your next prompt.

## Development

Prefer working locally? You need Node.js and npm — [install with nvm](https://github.com/nvm-sh/nvm#installing-and-updating).

```sh
git clone <this-repository-url>
cd <repository-name>
npm i
npm run dev
```
