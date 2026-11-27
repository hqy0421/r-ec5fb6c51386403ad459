"use client";

import { useState } from "react";
import { api, API_BASE } from "@/lib/api";
import type { ContentCondition } from "@/lib/types";
import { Button, CardBody, ErrorNote, Field, Input, Select } from "@/components/ui";

const PRESETS = [
  { label: "Demo · healthy", path: "/demo/healthy" },
  { label: "Demo · slow", path: "/demo/slow?seconds=1.8" },
  { label: "Demo · failing", path: "/demo/error" },
  { label: "Demo · flaky", path: "/demo/flaky" },
  { label: "Demo · 200 fallback page", path: "/demo/degraded-page" },
];

/** Creating a monitor is four fields; the rest have sensible defaults. */
export function MonitorForm({ onCreated, onCancel }: { onCreated: () => void; onCancel: () => void }) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [method, setMethod] = useState("GET");
  const [interval, setInterval] = useState(60);
  const [expected, setExpected] = useState(200);
  const [timeout, setTimeoutSeconds] = useState(10);
  // Content expectations are opt-in: a new monitor behaves status-only until
  // the rule is switched on.
  const [contentEnabled, setContentEnabled] = useState(false);
  const [contentMatch, setContentMatch] = useState<ContentCondition["match"]>("contains");
  const [contentText, setContentText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await api.createMonitor({
        name,
        url,
        method,
        interval_seconds: interval,
        expected_status: expected,
        timeout_seconds: timeout,
        content_condition:
          contentEnabled && contentText.trim()
            ? { match: contentMatch, text: contentText.trim() }
            : null,
      });
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setSaving(false);
    }
  };

  return (
    <CardBody>
      <form onSubmit={submit} className="space-y-4">
        {error ? <ErrorNote message={error} /> : null}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name" htmlFor="monitor-name">
            <Input
              id="monitor-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Production API"
              maxLength={80}
              required
            />
          </Field>
          <Field label="URL" htmlFor="monitor-url" hint="Public hosts only — private addresses are refused.">
            <Input
              id="monitor-url"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder="https://api.example.com/health"
              required
            />
          </Field>
        </div>

        <div className="grid gap-4 sm:grid-cols-4">
          <Field label="Method" htmlFor="monitor-method">
            <Select id="monitor-method" value={method} onChange={(event) => setMethod(event.target.value)}>
              {["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"].map((item) => (
                <option key={item}>{item}</option>
              ))}
            </Select>
          </Field>
          <Field label="Interval (s)" htmlFor="monitor-interval">
            <Input
              id="monitor-interval"
              type="number"
              min={10}
              max={86400}
              value={interval}
              onChange={(event) => setInterval(Number(event.target.value))}
            />
          </Field>
          <Field label="Expected status" htmlFor="monitor-expected">
            <Input
              id="monitor-expected"
              type="number"
              min={100}
              max={599}
              value={expected}
              onChange={(event) => setExpected(Number(event.target.value))}
            />
          </Field>
          <Field label="Timeout (s)" htmlFor="monitor-timeout">
            <Input
              id="monitor-timeout"
              type="number"
              min={1}
              max={60}
              value={timeout}
              onChange={(event) => setTimeoutSeconds(Number(event.target.value))}
            />
          </Field>
        </div>

        <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-canvas)]/40 p-4">
          <div className="flex items-start justify-between gap-4">
            <div>
              <p className="text-xs font-medium text-[var(--color-ink)]">Content expectation</p>
              <p className="mt-0.5 text-[11px] text-[var(--color-ink-subtle)]">
                Off by default. When on, a check passes only if both the HTTP status and the
                response body match. The body is read up to 64 KiB; larger responses that
                cannot be verified are reported as “content unverified”.
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={contentEnabled}
              aria-label="Enable content expectation"
              onClick={() => setContentEnabled((value) => !value)}
              className={
                "relative h-5 w-9 shrink-0 rounded-full transition-colors " +
                (contentEnabled
                  ? "bg-[var(--color-accent)]"
                  : "bg-[var(--color-border-strong)]")
              }
            >
              <span
                className={
                  "absolute top-0.5 left-0.5 h-4 w-4 rounded-full bg-white transition-transform " +
                  (contentEnabled ? "translate-x-4" : "translate-x-0")
                }
              />
            </button>
          </div>

          {contentEnabled ? (
            <div className="mt-3 grid gap-3 sm:grid-cols-3">
              <Field label="Match" htmlFor="monitor-content-match">
                <Select
                  id="monitor-content-match"
                  value={contentMatch}
                  onChange={(event) =>
                    setContentMatch(event.target.value as ContentCondition["match"])
                  }
                >
                  <option value="contains">Body contains</option>
                  <option value="absent">Body does not contain</option>
                </Select>
              </Field>
              <div className="sm:col-span-2">
                <Field
                  label="Text"
                  htmlFor="monitor-content-text"
                  hint="Plain substring, matched case-sensitively against the first 64 KiB of the body."
                >
                  <Input
                    id="monitor-content-text"
                    value={contentText}
                    onChange={(event) => setContentText(event.target.value)}
                    placeholder={
                      contentMatch === "contains"
                        ? "e.g. Service is healthy"
                        : "e.g. maintenance"
                    }
                    maxLength={2048}
                    required
                  />
                </Field>
              </div>
            </div>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2 border-t border-[var(--color-border)] pt-4">
          <span className="text-[11px] text-[var(--color-ink-subtle)]">Try a bundled target:</span>
          {PRESETS.map((preset) => (
            <button
              key={preset.path}
              type="button"
              onClick={() => {
                setUrl(`${API_BASE}${preset.path}`);
                if (!name) setName(preset.label.replace("Demo · ", "Demo "));
              }}
              className="rounded-md border border-[var(--color-border)] px-2 py-1 text-[11px] text-[var(--color-ink-muted)] transition-colors hover:border-[var(--color-border-strong)] hover:text-[var(--color-ink)]"
            >
              {preset.label}
            </button>
          ))}
        </div>

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" loading={saving} disabled={!name || !url}>
            Create monitor
          </Button>
        </div>
      </form>
    </CardBody>
  );
}
