export type GscJsonErrorCode =
  | "empty"
  | "invalid_json"
  | "truncated_json"
  | "invalid_structure"
  | "missing_client_email"
  | "missing_private_key"
  | "invalid_pem";

export class GscJsonError extends Error {
  readonly code: GscJsonErrorCode;
  readonly line: number | undefined;
  readonly column: number | undefined;

  constructor(code: GscJsonErrorCode, message: string, line?: number, column?: number) {
    super(message);
    this.name = "GscJsonError";
    this.code = code;
    this.line = line;
    this.column = column;
  }
}

export interface ParsedServiceAccountResult {
  data: Record<string, unknown>;
  /** True when raw LF/CRLF line breaks inside top-level `private_key` were safely escaped. */
  recoveredMultilinePem: boolean;
  /** True when input was a single-layer JSON-encoded string wrapping the object. */
  wasDoubleEncoded: boolean;
}

const PEM_PAIRS: ReadonlyArray<readonly [string, string]> = [
  ["-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"],
  ["-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----"],
];

const MIN_PEM_BODY_LENGTH = 64;
const BASE64_BODY_RE = /^[A-Za-z0-9+/=\s]+$/;

function lineColFromPosition(text: string, position: number): { line: number; column: number } {
  const clamped = Math.max(0, Math.min(position, text.length));
  let line = 1;
  let column = 1;
  for (let i = 0; i < clamped; i++) {
    if (text[i] === "\n") {
      line += 1;
      column = 1;
    } else if (text[i] === "\r") {
      if (text[i + 1] !== "\n") {
        line += 1;
        column = 1;
      }
    } else {
      column += 1;
    }
  }
  return { line, column };
}

function extractErrorLocation(
  error: unknown,
  source: string,
): { line?: number; column?: number; isTruncated: boolean; isControlChar: boolean } {
  const rawMessage = error instanceof Error ? error.message : String(error ?? "");
  const isTruncated = /unexpected end of json|end of json input|unterminated string/i.test(
    rawMessage,
  );
  const isControlChar = /control character/i.test(rawMessage);

  const lineColMatch = /line\s+(\d+)\s+column\s+(\d+)/i.exec(rawMessage);
  if (lineColMatch) {
    return {
      line: Number(lineColMatch[1]),
      column: Number(lineColMatch[2]),
      isTruncated,
      isControlChar,
    };
  }

  const posMatch = /position\s+(\d+)/i.exec(rawMessage);
  if (posMatch) {
    const pos = Number(posMatch[1]);
    const { line, column } = lineColFromPosition(source, pos);
    return { line, column, isTruncated, isControlChar };
  }

  return { isTruncated, isControlChar };
}

/**
 * Single-pass JSON string scanner that escapes raw CR/LF/CRLF characters
 * ONLY inside the string value of the top-level `"private_key"` property.
 * All other JSON strings, keys, values, and control characters are left untouched.
 */
export function escapeRawNewlinesInPrivateKey(input: string): {
  text: string;
  recovered: boolean;
} {
  let out = "";
  let recovered = false;

  let inString = false;
  let escaped = false;
  let currentStringStart = false;
  let currentStringBuffer = "";
  let inPrivateKeyValue = false;
  let nextStringIsPrivateKeyValue = false;
  let expectingKey = false;
  let lastTopLevelKey: string | null = null;
  let braceDepth = 0;
  let bracketDepth = 0;

  for (let i = 0; i < input.length; i++) {
    const ch = input[i];

    if (inString) {
      if (escaped) {
        out += ch;
        if (currentStringStart) currentStringBuffer += ch;
        escaped = false;
        continue;
      }

      if (ch === "\\") {
        out += ch;
        if (currentStringStart) currentStringBuffer += ch;
        escaped = true;
        continue;
      }

      if (ch === '"') {
        out += ch;
        inString = false;
        if (inPrivateKeyValue) {
          inPrivateKeyValue = false;
          lastTopLevelKey = null;
        } else if (currentStringStart) {
          lastTopLevelKey = currentStringBuffer;
          currentStringStart = false;
          currentStringBuffer = "";
        }
        continue;
      }

      if (inPrivateKeyValue && (ch === "\r" || ch === "\n")) {
        if (ch === "\r" && input[i + 1] === "\n") {
          i += 1;
        }
        out += "\\n";
        recovered = true;
        continue;
      }

      out += ch;
      if (currentStringStart) currentStringBuffer += ch;
      continue;
    }

    // Outside string
    if (ch === '"') {
      inString = true;
      out += ch;
      if (braceDepth === 1 && bracketDepth === 0) {
        if (nextStringIsPrivateKeyValue) {
          inPrivateKeyValue = true;
          nextStringIsPrivateKeyValue = false;
        } else if (expectingKey) {
          currentStringStart = true;
          currentStringBuffer = "";
          expectingKey = false;
        }
      }
      continue;
    }

    if (ch === "{") {
      braceDepth += 1;
      nextStringIsPrivateKeyValue = false;
      expectingKey = braceDepth === 1 && bracketDepth === 0;
      out += ch;
      continue;
    }

    if (ch === "}") {
      braceDepth = Math.max(0, braceDepth - 1);
      nextStringIsPrivateKeyValue = false;
      expectingKey = false;
      if (braceDepth < 1) {
        lastTopLevelKey = null;
      }
      out += ch;
      continue;
    }

    if (ch === "[") {
      bracketDepth += 1;
      nextStringIsPrivateKeyValue = false;
      expectingKey = false;
      out += ch;
      continue;
    }

    if (ch === "]") {
      bracketDepth = Math.max(0, bracketDepth - 1);
      expectingKey = false;
      out += ch;
      continue;
    }

    if (braceDepth === 1 && bracketDepth === 0) {
      if (ch === ":") {
        nextStringIsPrivateKeyValue = lastTopLevelKey === "private_key";
        expectingKey = false;
        out += ch;
        continue;
      }
      if (ch === ",") {
        lastTopLevelKey = null;
        nextStringIsPrivateKeyValue = false;
        expectingKey = true;
        out += ch;
        continue;
      }
    }

    out += ch;
  }

  return { text: out, recovered };
}

function formatLocationSuffix(line?: number, column?: number): string {
  if (line !== undefined && column !== undefined) {
    return ` (خط ${line}، ستون ${column})`;
  }
  return "";
}

function parseJsonWithScopedRecovery(raw: string): {
  value: unknown;
  recoveredMultilinePem: boolean;
} {
  try {
    return { value: JSON.parse(raw), recoveredMultilinePem: false };
  } catch (initialError) {
    const { text: repaired, recovered } = escapeRawNewlinesInPrivateKey(raw);
    if (recovered) {
      try {
        return { value: JSON.parse(repaired), recoveredMultilinePem: true };
      } catch (retryError) {
        const loc = extractErrorLocation(retryError, repaired);
        if (loc.isTruncated) {
          throw new GscJsonError(
            "truncated_json",
            `ساختار JSON ناقص یا بریده‌شده است${formatLocationSuffix(loc.line, loc.column)}. لطفاً کل محتوای فایل Service Account را جای‌گذاری کنید.`,
            loc.line,
            loc.column,
          );
        }
        throw new GscJsonError(
          "invalid_json",
          `ساختار JSON نامعتبر است${formatLocationSuffix(loc.line, loc.column)}. لطفاً نحو JSON فایل Service Account را بررسی کنید.`,
          loc.line,
          loc.column,
        );
      }
    }

    const loc = extractErrorLocation(initialError, raw);
    if (loc.isTruncated) {
      throw new GscJsonError(
        "truncated_json",
        `ساختار JSON ناقص یا بریده‌شده است${formatLocationSuffix(loc.line, loc.column)}. لطفاً کل محتوای فایل Service Account را جای‌گذاری کنید.`,
        loc.line,
        loc.column,
      );
    }
    if (loc.isControlChar) {
      throw new GscJsonError(
        "invalid_json",
        `کاراکتر کنترلی غیرمجاز در رشته JSON یافت شد${formatLocationSuffix(loc.line, loc.column)}. فقط شکستگی خط خام داخل فیلد private_key به‌صورت خودکار نرمال‌سازی می‌شود.`,
        loc.line,
        loc.column,
      );
    }
    throw new GscJsonError(
      "invalid_json",
      `ساختار JSON نامعتبر است${formatLocationSuffix(loc.line, loc.column)}. لطفاً نحو JSON فایل Service Account را بررسی کنید.`,
      loc.line,
      loc.column,
    );
  }
}

function normalizeAndValidatePem(rawPrivateKey: string): string {
  // Normalize escaped or CRLF/CR line endings strictly on private_key
  const normalized = rawPrivateKey
    .replaceAll("\\r\\n", "\n")
    .replaceAll("\\n", "\n")
    .replaceAll("\r\n", "\n")
    .replaceAll("\r", "\n")
    .trim();

  const matchedPair = PEM_PAIRS.find(([header, footer]) => {
    const startIdx = normalized.indexOf(header);
    const endIdx = normalized.indexOf(footer);
    return startIdx !== -1 && endIdx !== -1 && endIdx > startIdx;
  });

  if (!matchedPair) {
    throw new GscJsonError(
      "invalid_pem",
      "فرمت PEM فیلد private_key نامعتبر است. کلید خصوصی باید شامل تگ‌های BEGIN/END PRIVATE KEY باشد.",
    );
  }

  const [header, footer] = matchedPair;
  const startIdx = normalized.indexOf(header) + header.length;
  const endIdx = normalized.indexOf(footer);
  const body = normalized.slice(startIdx, endIdx).trim();
  const compactBody = body.replaceAll(/\s+/g, "");

  if (compactBody.length < MIN_PEM_BODY_LENGTH || !BASE64_BODY_RE.test(body)) {
    throw new GscJsonError(
      "invalid_pem",
      "محتوای PEM فیلد private_key ناقص یا نامعتبر است. لطفاً کلید خصوصی کامل فایل Google Service Account را جای‌گذاری کنید.",
    );
  }

  return `${normalized}\n`;
}

/**
 * Parse and validate a Google Service Account JSON payload safely on the client.
 * Never logs or echoes credential values in error messages.
 */
export function parseAndValidateServiceAccountJson(raw: string): ParsedServiceAccountResult {
  const cleaned = raw.replace(/^\uFEFF/, "").trim();
  if (!cleaned) {
    throw new GscJsonError("empty", "محتوای Service Account JSON خالی است.");
  }

  let { value, recoveredMultilinePem } = parseJsonWithScopedRecovery(cleaned);
  let wasDoubleEncoded = false;

  // Support at most one layer of JSON-string-encoded object for exported env/secret compatibility
  if (typeof value === "string") {
    wasDoubleEncoded = true;
    const inner = value.trim();
    if (!inner) {
      throw new GscJsonError(
        "invalid_structure",
        "محتوای Service Account باید یک آبجکت معتبر JSON باشد.",
      );
    }
    const innerParsed = parseJsonWithScopedRecovery(inner);
    value = innerParsed.value;
    recoveredMultilinePem = recoveredMultilinePem || innerParsed.recoveredMultilinePem;
  }

  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new GscJsonError(
      "invalid_structure",
      "محتوای Service Account باید یک آبجکت معتبر JSON باشد (نه آرایه یا رشته).",
    );
  }

  const record = value as Record<string, unknown>;

  if (record["type"] !== "service_account") {
    throw new GscJsonError(
      "invalid_structure",
      'ساختار Service Account نامعتبر است: فیلد type باید برابر "service_account" باشد.',
    );
  }

  const rawClientEmail = record["client_email"];
  const clientEmail = typeof rawClientEmail === "string" ? rawClientEmail.trim() : "";
  if (!clientEmail || !clientEmail.includes("@")) {
    throw new GscJsonError(
      "missing_client_email",
      "فیلد client_email در Service Account JSON وجود ندارد یا نامعتبر است.",
    );
  }

  const rawPrivateKey = record["private_key"];
  if (typeof rawPrivateKey !== "string" || !rawPrivateKey.trim()) {
    throw new GscJsonError(
      "missing_private_key",
      "فیلد private_key در Service Account JSON وجود ندارد یا خالی است.",
    );
  }

  const normalizedPrivateKey = normalizeAndValidatePem(rawPrivateKey);

  // Preserve all unrelated fields without mutation
  const data: Record<string, unknown> = {
    ...record,
    client_email: clientEmail,
    private_key: normalizedPrivateKey,
  };

  return {
    data,
    recoveredMultilinePem,
    wasDoubleEncoded,
  };
}

/**
 * Convenience wrapper returning only the validated Service Account object.
 */
export function parseServiceAccountJson(raw: string): Record<string, unknown> {
  const cleaned = raw.replace(/^\\uFEFF/, "").trim();
  if (!cleaned) {
    throw new GscJsonError("empty", "محتوای Service Account JSON خالی است.");
  }

  let { value } = parseJsonWithScopedRecovery(cleaned);
  if (typeof value === "string") {
    value = parseJsonWithScopedRecovery(value.trim()).value;
  }

  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new GscJsonError(
      "invalid_structure",
      "محتوای Service Account باید یک آبجکت معتبر JSON باشد (نه آرایه یا رشته).",
    );
  }

  const record = value as Record<string, unknown>;
  const privateKey = record["private_key"];
  // Preserve the historical parse-only contract for legacy callers while
  // normalizing a supplied PEM. The GSC submission path uses the stricter
  // parseAndValidateServiceAccountJson function above.
  if (typeof privateKey === "string" && privateKey.trim()) {
    return { ...record, private_key: normalizeAndValidatePem(privateKey) };
  }
  return record;
}

/**
 * Maps backend GSC integration errors to clear Persian RTL messages
 * without exposing raw secrets or internal stack details.
 */
export function formatGscBackendError(rawMessage?: string | null): string {
  const text = (rawMessage ?? "").trim();
  const lowered = text.toLowerCase();

  if (
    lowered.includes("permission denied") ||
    lowered.includes("http 403") ||
    lowered.includes("forbidden")
  ) {
    return "خطای دسترسی Google Search Console (403): لطفاً ایمیل Service Account را در تنظیمات Property سرچ کنسول به‌عنوان کاربر مجاز اضافه کنید.";
  }

  if (
    lowered.includes("oauth") ||
    lowered.includes("invalid_grant") ||
    lowered.includes("access token")
  ) {
    return "خطای احراز هویت Google OAuth: صدور توکن با کلید ارائه‌شده ناموفق بود. صحت کلید خصوصی و تاریخ/فعال‌بودن Service Account را بررسی کنید.";
  }

  if (lowered.includes("not found") || lowered.includes("http 404")) {
    return "Property مورد نظر در Google Search Console یافت نشد (404). لطفاً فرمت Property URI را بررسی کنید (مثلاً sc-domain:example.com یا https://example.com/).";
  }

  if (lowered.includes("pem") || lowered.includes("private_key")) {
    return "فرمت PEM کلید خصوصی (private_key) توسط سرور رد شد. لطفاً کلید خصوصی کامل فایل Service Account را بررسی کنید.";
  }

  if (lowered.includes("credential format") || lowered.includes("service account")) {
    return "ساختار اعتبارنامه Service Account توسط سرور پذیرفته نشد. لطفاً فیلدهای الزامی JSON را بررسی کنید.";
  }

  return "اتصال به Google Search Console برقرار نشد. لطفاً تنظیمات و دسترسی Property را بررسی کنید.";
}
