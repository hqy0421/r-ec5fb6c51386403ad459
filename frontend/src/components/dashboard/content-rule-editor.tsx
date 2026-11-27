"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import type { ContentCondition, Monitor } from "@/lib/types";
import { Button, ErrorNote, Field, Input, Select } from "@/components/ui";

/**
 * Edit (or remove) the monitor's content expectation.
 *
 * The rule is optional by design: "No content rule" restores the historical
 * status-only behavior, which is also what every pre-existing monitor has.
 */
export function ContentRuleEditor({
  monitor,
  onSaved,
}: {
  monitor: Monitor;
  onSaved: () => void;
}) {
  const existing = monitor.content_condition;
  const [enabled, setEnabled] = useState(existing !== null);
  const [match, setMatch] = useState<ContentCondition["match"]>(existing?.match ?? "contains");
  const [text, setText] = useState(existing?.text ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const dirty =
    enabled !== (existing !== null) ||
    (enabled && (match !== (existing?.match ?? "contains") || text.trim() !== (existing?.text ?? "")));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.updateMonitor(monitor.id, {
        content_condition: enabled && text.trim() ? { match, text: text.trim() } : null,
      });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-3 border-t border-[var(--color-border)] pt-3">
      <div className="flex items-center justify-between gap-4">
        <div>
          <p className="text-[11px] uppercase tracking-wide text-[var(--color-ink-subtle)]">
            Content expectation
          </p>
          <p className="mt-1 text-[11px] text-[var(--color-ink-muted)]">
            When enabled, both the status and the body must match.
          </p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          aria-label="Enable content expectation"
          onClick={() => setEnabled((value) => !value)}
          className={
            "relative h-5 w-9 shrink-0 rounded-full transition-colors " +
            (enabled ? "bg-[var(--color-accent)]" : "bg-[var(--color-border-strong)]")
          }
        >
          <span
            className={
              "absolute top-0.5 left-0.5 h-4 w-4 rounded-full bg-white transition-transform " +
              (enabled ? "translate-x-4" : "translate-x-0")
            }
          />
        </button>
      </div>

      {enabled ? (
        <div className="grid gap-2 sm:grid-cols-3">
          <Field label="Match" htmlFor="rule-match">
            <Select
              id="rule-match"
              value={match}
              onChange={(event) => setMatch(event.target.value as ContentCondition["match"])}
            >
              <option value="contains">Body contains</option>
              <option value="absent">Body does not contain</option>
            </Select>
          </Field>
          <div className="sm:col-span-2">
            <Field label="Text" htmlFor="rule-text">
              <Input
                id="rule-text"
                value={text}
                maxLength={2048}
                placeholder="Substring matched within the first 64 KiB of the body"
                onChange={(event) => setText(event.target.value)}
              />
            </Field>
          </div>
        </div>
      ) : (
        <p className="text-[11px] text-[var(--color-ink-subtle)]">
          No content rule — checks pass on the expected HTTP status alone.
        </p>
      )}

      {error ? <ErrorNote message={error} /> : null}
      {dirty ? (
        <div className="flex justify-end">
          <Button size="sm" variant="primary" loading={saving} onClick={save} disabled={enabled && !text.trim()}>
            Save content rule
          </Button>
        </div>
      ) : null}
    </div>
  );
}
