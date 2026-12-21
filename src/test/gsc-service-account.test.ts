import { generateKeyPairSync } from "node:crypto";
import { describe, expect, it } from "vitest";
import {
  GscJsonError,
  escapeRawNewlinesInPrivateKey,
  formatGscBackendError,
  parseAndValidateServiceAccountJson,
  parseServiceAccountJson,
} from "@/features/keywords/gscServiceAccount";

function makeSyntheticPem(): string {
  const { privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  return privateKey.export({ type: "pkcs8", format: "pem" }).toString();
}

const SYNTHETIC_PEM = makeSyntheticPem();

function makeSyntheticServiceAccount(overrides?: Record<string, unknown>): Record<string, unknown> {
  return {
    type: "service_account",
    project_id: "icpe-synthetic-project",
    private_key_id: "synthetic-key-id-0001",
    private_key: SYNTHETIC_PEM,
    client_email: "icpe-test@icpe-synthetic-project.iam.gserviceaccount.com",
    client_id: "123456789012345678901",
    auth_uri: "https://accounts.google.com/o/oauth2/auth",
    token_uri: "https://oauth2.googleapis.com/token",
    custom_field: "keep-me-verbatim",
    ...overrides,
  };
}

function makeRawJsonWithLiteralNewlines(
  sa: Record<string, unknown>,
  lineBreak: "\n" | "\r\n",
): string {
  const standard = JSON.stringify(sa, null, 2);
  const pkEscaped = JSON.stringify(sa["private_key"]);
  const pkRaw = pkEscaped.replaceAll("\\n", lineBreak);
  return standard.replace(pkEscaped, pkRaw);
}

describe("gscServiceAccount parser", () => {
  it("parses valid standard Google Service Account JSON", () => {
    const raw = JSON.stringify(makeSyntheticServiceAccount(), null, 2);
    const result = parseAndValidateServiceAccountJson(raw);

    expect(result.recoveredMultilinePem).toBe(false);
    expect(result.wasDoubleEncoded).toBe(false);
    expect(result.data["type"]).toBe("service_account");
    expect(result.data["client_email"]).toBe(
      "icpe-test@icpe-synthetic-project.iam.gserviceaccount.com",
    );
    expect(String(result.data["private_key"]).startsWith("-----BEGIN PRIVATE KEY-----\n")).toBe(
      true,
    );
    expect(String(result.data["private_key"]).endsWith("\n")).toBe(true);
  });

  it("normalizes escaped and double-escaped PEM newlines", () => {
    const doubleEscaped = makeSyntheticServiceAccount({
      private_key: SYNTHETIC_PEM.replaceAll("\n", "\\n"),
    });
    const parsed = parseServiceAccountJson(JSON.stringify(doubleEscaped));
    expect(String(parsed["private_key"])).not.toContain("\\n");
    expect(String(parsed["private_key"]).startsWith("-----BEGIN PRIVATE KEY-----\n")).toBe(true);
  });

  it("recovers literal LF multiline PEM inside private_key (reported line 5 error scenario)", () => {
    const raw = makeRawJsonWithLiteralNewlines(makeSyntheticServiceAccount(), "\n");
    expect(() => JSON.parse(raw)).toThrow(/control character/i);

    const result = parseAndValidateServiceAccountJson(raw);
    expect(result.recoveredMultilinePem).toBe(true);
    expect(String(result.data["private_key"])).toBe(SYNTHETIC_PEM);
    expect(result.data["project_id"]).toBe("icpe-synthetic-project");
  });

  it("recovers literal CRLF multiline PEM inside private_key", () => {
    const raw = makeRawJsonWithLiteralNewlines(makeSyntheticServiceAccount(), "\r\n");
    expect(() => JSON.parse(raw)).toThrow(/control character/i);

    const result = parseAndValidateServiceAccountJson(raw);
    expect(result.recoveredMultilinePem).toBe(true);
    expect(String(result.data["private_key"])).toBe(SYNTHETIC_PEM);
  });

  it("rejects raw control characters in unrelated fields without mutating them", () => {
    const raw = [
      "{",
      '  "type": "service_account",',
      '  "project_id": "bad',
      'line",',
      `  "private_key": ${JSON.stringify(SYNTHETIC_PEM)},`,
      '  "client_email": "icpe-test@icpe-synthetic-project.iam.gserviceaccount.com"',
      "}",
    ].join("\n");

    const scan = escapeRawNewlinesInPrivateKey(raw);
    expect(scan.recovered).toBe(false);
    expect(scan.text).toBe(raw);

    expect(() => parseAndValidateServiceAccountJson(raw)).toThrow(GscJsonError);
    try {
      parseAndValidateServiceAccountJson(raw);
    } catch (err) {
      expect(err).toBeInstanceOf(GscJsonError);
      const gscErr = err as GscJsonError;
      expect(gscErr.code).toBe("invalid_json");
      expect(gscErr.line).toBe(3);
      expect(gscErr.message).toContain("خط 3");
      expect(gscErr.message).not.toContain("bad");
    }
  });

  it("does not mistake a value equal to 'private_key' for the private_key property", () => {
    const raw = [
      "{",
      '  "type": "service_account",',
      '  "note": "private_key",',
      '  "project_id": "raw',
      'break",',
      `  "private_key": ${JSON.stringify(SYNTHETIC_PEM)},`,
      '  "client_email": "icpe-test@icpe-synthetic-project.iam.gserviceaccount.com"',
      "}",
    ].join("\n");

    const scan = escapeRawNewlinesInPrivateKey(raw);
    expect(scan.recovered).toBe(false);
  });

  it("rejects invalid JSON syntax with line and column info and without leaking secrets", () => {
    const raw =
      '{\n  "type": "service_account",\n  "client_email": "secret@example.com",\n  invalid\n}';
    try {
      parseAndValidateServiceAccountJson(raw);
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect(err).toBeInstanceOf(GscJsonError);
      const gscErr = err as GscJsonError;
      expect(gscErr.code).toBe("invalid_json");
      expect(gscErr.line).toBeDefined();
      expect(gscErr.column).toBeDefined();
      expect(gscErr.message).not.toContain("secret@example.com");
    }
  });

  it("rejects missing private_key", () => {
    const sa = makeSyntheticServiceAccount();
    delete sa["private_key"];
    try {
      parseAndValidateServiceAccountJson(JSON.stringify(sa));
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect((err as GscJsonError).code).toBe("missing_private_key");
    }
  });

  it("rejects missing or invalid client_email", () => {
    const saMissing = makeSyntheticServiceAccount();
    delete saMissing["client_email"];
    try {
      parseAndValidateServiceAccountJson(JSON.stringify(saMissing));
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect((err as GscJsonError).code).toBe("missing_client_email");
    }

    const saInvalid = makeSyntheticServiceAccount({ client_email: "not-an-email" });
    try {
      parseAndValidateServiceAccountJson(JSON.stringify(saInvalid));
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect((err as GscJsonError).code).toBe("missing_client_email");
    }
  });

  it("rejects invalid and truncated PEM content", () => {
    const noHeaders = makeSyntheticServiceAccount({ private_key: "not-a-pem-key" });
    try {
      parseAndValidateServiceAccountJson(JSON.stringify(noHeaders));
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect((err as GscJsonError).code).toBe("invalid_pem");
    }

    const truncatedPem = makeSyntheticServiceAccount({
      private_key: "-----BEGIN PRIVATE KEY-----\nMIIBVQ\n-----END PRIVATE KEY-----\n",
    });
    try {
      parseAndValidateServiceAccountJson(JSON.stringify(truncatedPem));
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect((err as GscJsonError).code).toBe("invalid_pem");
    }
  });

  it("rejects truncated JSON", () => {
    const raw = '{"type": "service_account", "private_key": "-----BEGIN PRIVATE KEY-----';
    try {
      parseAndValidateServiceAccountJson(raw);
      expect.fail("Expected GscJsonError");
    } catch (err) {
      expect((err as GscJsonError).code).toBe("truncated_json");
    }
  });

  it("rejects non-object JSON inputs and supports single double-encoded object", () => {
    for (const input of ["[]", "null", "123", '"just-a-string"', '{"type":"authorized_user"}']) {
      expect(() => parseAndValidateServiceAccountJson(input)).toThrow(GscJsonError);
    }

    const doubleEncoded = JSON.stringify(JSON.stringify(makeSyntheticServiceAccount()));
    const result = parseAndValidateServiceAccountJson(doubleEncoded);
    expect(result.wasDoubleEncoded).toBe(true);
    expect(result.data["type"]).toBe("service_account");
  });

  it("preserves all unrelated JSON fields untouched", () => {
    const sa = makeSyntheticServiceAccount({
      nested: { keep: "exact-value", list: [1, "two", true] },
    });
    const parsed = parseServiceAccountJson(JSON.stringify(sa));
    expect(parsed["project_id"]).toBe("icpe-synthetic-project");
    expect(parsed["private_key_id"]).toBe("synthetic-key-id-0001");
    expect(parsed["client_id"]).toBe("123456789012345678901");
    expect(parsed["custom_field"]).toBe("keep-me-verbatim");
    expect(parsed["nested"]).toEqual({ keep: "exact-value", list: [1, "two", true] });
  });

  it("maps backend GSC errors to localized Persian messages", () => {
    expect(formatGscBackendError("GSC permission denied (HTTP 403)")).toContain("403");
    expect(formatGscBackendError("Failed to exchange Google OAuth token: RuntimeError")).toContain(
      "OAuth",
    );
    expect(formatGscBackendError("GSC property not found (HTTP 404)")).toContain("404");
    expect(formatGscBackendError("Invalid Service Account PEM private_key")).toContain("PEM");
    expect(formatGscBackendError("internal raw secret xyz")).not.toContain("secret xyz");
  });
});
