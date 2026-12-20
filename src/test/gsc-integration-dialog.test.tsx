import { generateKeyPairSync } from "node:crypto";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { IntegrationDialog } from "@/features/keywords/SitesPage";
import { icpeClient } from "@/lib/api/icpeClient";
import type { Site } from "@/types/domain";

function makeSyntheticPem(): string {
  const { privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  return privateKey.export({ type: "pkcs8", format: "pem" }).toString();
}

const SYNTHETIC_PEM = makeSyntheticPem();

function makeRawMultilineServiceAccount(): string {
  const sa = {
    type: "service_account",
    project_id: "icpe-synthetic-project",
    private_key_id: "synthetic-key-id-0001",
    private_key: SYNTHETIC_PEM,
    client_email: "icpe-test@icpe-synthetic-project.iam.gserviceaccount.com",
    client_id: "123456789012345678901",
    token_uri: "https://oauth2.googleapis.com/token",
  };
  const standard = JSON.stringify(sa, null, 2);
  const pkEscaped = JSON.stringify(sa.private_key);
  const pkRaw = pkEscaped.replaceAll("\\n", "\n");
  return standard.replace(pkEscaped, pkRaw);
}

const TEST_SITE: Site = {
  siteId: "site-gsc-test-01",
  tenantId: "tenant-test-01",
  name: "Test Shop",
  domain: "shop.example",
  status: "active",
  connections: {
    wordpress: "not_connected",
    rankmath: "not_connected",
    gsc: "not_connected",
  },
  lastSyncAt: null,
};

describe("IntegrationDialog GSC validation flow", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("blocks API submission on invalid JSON and supports local validation button", async () => {
    const configureGscSpy = vi.spyOn(icpeClient, "configureGsc");
    const onClose = vi.fn();
    const onSaved = vi.fn(async () => {});

    render(<IntegrationDialog site={TEST_SITE} onClose={onClose} onSaved={onSaved} />);

    const gscTab = screen.getByRole("tab", { name: "Google Search Console" });
    fireEvent.mouseDown(gscTab);
    fireEvent.click(gscTab);

    const textarea = await screen.findByLabelText(/Service Account JSON/i);
    fireEvent.change(textarea, { target: { value: '{"type":"service_account", bad}' } });

    fireEvent.click(screen.getByRole("button", { name: "اعتبارسنجی JSON" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/ساختار JSON نامعتبر است/);
    expect(configureGscSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "تست و ذخیره اتصال GSC" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/ساختار JSON نامعتبر است/);
    expect(configureGscSpy).not.toHaveBeenCalled();
  });

  it("recovers multiline PEM and submits normalized JSON to backend", async () => {
    const configureGscSpy = vi.spyOn(icpeClient, "configureGsc").mockResolvedValue({
      id: "int-1",
      site_id: TEST_SITE.siteId,
      tenant_id: TEST_SITE.tenantId,
      provider: "gsc",
      status: "connected",
      config_summary: { property_uri: "https://shop.example/" },
      has_credentials: true,
      last_checked_at: null,
      last_error: null,
    });
    const onSaved = vi.fn(async () => {});

    render(<IntegrationDialog site={TEST_SITE} onClose={vi.fn()} onSaved={onSaved} />);

    const gscTab = screen.getByRole("tab", { name: "Google Search Console" });
    fireEvent.mouseDown(gscTab);
    fireEvent.click(gscTab);

    const rawMultiline = makeRawMultilineServiceAccount();
    const textarea = await screen.findByLabelText(/Service Account JSON/i);
    fireEvent.change(textarea, { target: { value: rawMultiline } });

    fireEvent.click(screen.getByRole("button", { name: "اعتبارسنجی JSON" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/نرمال‌سازی شد/);
    expect(configureGscSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "تست و ذخیره اتصال GSC" }));
    await waitFor(() => expect(configureGscSpy).toHaveBeenCalledTimes(1));
    expect(configureGscSpy).toHaveBeenCalledWith(
      TEST_SITE.siteId,
      expect.objectContaining({
        property_uri: "https://shop.example/",
        service_account_json: expect.objectContaining({
          type: "service_account",
          private_key: SYNTHETIC_PEM,
        }),
      }),
    );
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  });
});
