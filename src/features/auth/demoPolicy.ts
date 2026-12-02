/**
 * Environment policy governing whether Demo fallback is permitted.
 * Production builds (`import.meta.env.PROD` / `MODE === "production"`) must NEVER
 * fall back to Demo authentication or Demo data.
 */

export interface DemoEnvLike {
  PROD?: boolean | undefined;
  MODE?: string | undefined;
  VITE_ENABLE_DEMO_PREVIEW?: string | undefined;
}

function readImportMetaEnv(): DemoEnvLike {
  if (typeof import.meta === "undefined") {
    return {};
  }
  return (import.meta as unknown as { env?: DemoEnvLike }).env ?? {};
}

export function isDemoModeAllowed(envOverride?: DemoEnvLike): boolean {
  const env = envOverride ?? readImportMetaEnv();
  if (env.PROD === true || env.MODE === "production") {
    return false;
  }
  return (
    env.MODE === "development" || env.MODE === "test" || env.VITE_ENABLE_DEMO_PREVIEW === "true"
  );
}
