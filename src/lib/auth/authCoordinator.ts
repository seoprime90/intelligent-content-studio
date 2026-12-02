/**
 * Lightweight multi-tab authentication coordination using Web Locks and
 * metadata-only BroadcastChannel notifications.
 *
 * Never stores or broadcasts access tokens, refresh tokens, or CSRF tokens.
 */

export const AUTH_LOCK_NAME = "icpe-auth-refresh";
export const AUTH_BROADCAST_CHANNEL_NAME = "icpe-auth-sync";

export type AuthBroadcastEventType =
  "AUTH_LOGIN" | "AUTH_REFRESHED" | "AUTH_TENANT_SWITCHED" | "AUTH_LOGOUT";

export type AuthLogoutReason = "logout" | "logout_all" | "password_changed" | "session_expired";

export interface AuthBroadcastEvent {
  type: AuthBroadcastEventType;
  ts: number;
  tenantId?: string | undefined;
  reason?: AuthLogoutReason | undefined;
}

type AuthSyncListener = (event: AuthBroadcastEvent) => void;
type AuthStaleListener = (event: AuthBroadcastEvent) => void;

let inTabMutex: Promise<void> = Promise.resolve();
let channelInstance: BroadcastChannel | null = null;
const listeners = new Set<AuthSyncListener>();
const staleListeners = new Set<AuthStaleListener>();

export function hasWebLocksSupport(): boolean {
  return typeof navigator !== "undefined" && typeof navigator.locks?.request === "function";
}

/**
 * Serializes cookie-mutating auth operations across tabs via `navigator.locks`,
 * falling back to an in-tab promise mutex when Web Locks are unavailable.
 */
export async function withAuthLock<T>(fn: () => Promise<T>): Promise<T> {
  if (hasWebLocksSupport()) {
    return navigator.locks.request(AUTH_LOCK_NAME, () => fn());
  }

  let release!: () => void;
  const previous = inTabMutex;
  inTabMutex = new Promise<void>((resolve) => {
    release = resolve;
  });

  await previous;
  try {
    return await fn();
  } finally {
    release();
  }
}

function getBroadcastChannel(): BroadcastChannel | null {
  if (typeof BroadcastChannel === "undefined") {
    return null;
  }
  if (!channelInstance) {
    channelInstance = new BroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
    channelInstance.onmessage = (msg: MessageEvent<unknown>) => {
      const data = msg.data;
      if (!data || typeof data !== "object") {
        return;
      }
      const candidate = data as Partial<AuthBroadcastEvent>;
      if (typeof candidate.type !== "string" || typeof candidate.ts !== "number") {
        return;
      }
      const event: AuthBroadcastEvent = {
        type: candidate.type as AuthBroadcastEventType,
        ts: candidate.ts,
        ...(typeof candidate.tenantId === "string" ? { tenantId: candidate.tenantId } : {}),
        ...(typeof candidate.reason === "string"
          ? { reason: candidate.reason as AuthLogoutReason }
          : {}),
      };
      for (const listener of listeners) {
        listener(event);
      }
      if (
        event.type === "AUTH_LOGIN" ||
        event.type === "AUTH_REFRESHED" ||
        event.type === "AUTH_TENANT_SWITCHED"
      ) {
        for (const staleListener of staleListeners) {
          staleListener(event);
        }
      }
    };
  }
  return channelInstance;
}

/**
 * Broadcasts non-secret auth state metadata to other tabs.
 * Only `type`, `ts`, `tenantId`, and `reason` are ever transmitted.
 */
export function broadcastAuthEvent(event: Omit<AuthBroadcastEvent, "ts">): void {
  const channel = getBroadcastChannel();
  if (!channel) {
    return;
  }
  const payload: AuthBroadcastEvent = {
    type: event.type,
    ts: Date.now(),
    ...(event.tenantId !== undefined ? { tenantId: event.tenantId } : {}),
    ...(event.reason !== undefined ? { reason: event.reason } : {}),
  };
  channel.postMessage(payload);
}

export function subscribeAuthEvents(listener: AuthSyncListener): () => void {
  getBroadcastChannel();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Notifies the application when a peer tab mutates session state
 * (`AUTH_LOGIN`, `AUTH_REFRESHED`, or `AUTH_TENANT_SWITCHED`),
 * signaling that local auth state is stale and should be re-bootstrapped.
 */
export function subscribeAuthStateStale(listener: AuthStaleListener): () => void {
  getBroadcastChannel();
  staleListeners.add(listener);
  return () => {
    staleListeners.delete(listener);
  };
}

export function resetAuthBroadcastForTests(): void {
  if (channelInstance) {
    channelInstance.close();
    channelInstance = null;
  }
}

export interface ProactiveRefreshController {
  schedule: (expiresInSeconds: number) => void;
  stop: () => void;
}

/**
 * Schedules proactive token refresh before expiration and defers execution
 * while `document.visibilityState === "hidden"` until the tab becomes visible.
 */
export function createProactiveRefreshController(
  onRefresh: () => Promise<unknown>,
): ProactiveRefreshController {
  let timerId: ReturnType<typeof setTimeout> | null = null;
  let pendingWhileHidden = false;
  let stopped = false;

  const clearTimer = () => {
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
  };

  const triggerOrDefer = () => {
    if (stopped) {
      return;
    }
    if (typeof document !== "undefined" && document.visibilityState === "hidden") {
      pendingWhileHidden = true;
      return;
    }
    pendingWhileHidden = false;
    void onRefresh();
  };

  const handleVisibilityChange = () => {
    if (
      !stopped &&
      pendingWhileHidden &&
      typeof document !== "undefined" &&
      document.visibilityState === "visible"
    ) {
      pendingWhileHidden = false;
      void onRefresh();
    }
  };

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", handleVisibilityChange);
  }

  return {
    schedule(expiresInSeconds: number) {
      if (stopped) {
        return;
      }
      clearTimer();
      pendingWhileHidden = false;
      const leadSeconds = Math.max(5, Math.floor(expiresInSeconds * 0.8));
      timerId = setTimeout(triggerOrDefer, leadSeconds * 1000);
    },
    stop() {
      stopped = true;
      pendingWhileHidden = false;
      clearTimer();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVisibilityChange);
      }
    },
  };
}
