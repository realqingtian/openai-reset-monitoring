/* 帖子筛选共用同一组服务端参数，避免在已加载分页上做假筛选。 */

import { useId } from "react";
import { useTranslation } from "react-i18next";
import { NativeSelect } from "../../components/NativeSelect";
import type { EventFilter, EventKind, EventPhase } from "../../api/types";

const KIND_OPTIONS: readonly EventKind[] = ["quota", "card", "other"];
const PHASE_OPTIONS: readonly EventPhase[] = ["completed", "scheduled", "unknown"];

export function EventFilters({ value, onChange, accounts, label }: {
  value: EventFilter;
  onChange: (next: EventFilter) => void;
  accounts: string[];
  label: string;
}) {
  const { t } = useTranslation();
  const id = useId();
  const hasActiveFilter = Boolean(value.kind || value.phase || value.account);

  return (
    <fieldset className="event-filters glass-filter-bar" data-active={hasActiveFilter ? "true" : undefined}>
      <legend className="sr-only">{label}</legend>
      <div className="event-filters-fields">
        <div className="select-field">
          <label htmlFor={`${id}-kind`}>{t("eventFilterKind")}</label>
          <NativeSelect
            aria-label={t("eventFilterKind")}
            id={`${id}-kind`}
            value={value.kind}
            onChange={(e) => onChange({ ...value, kind: e.target.value as EventFilter["kind"] })}
          >
            <option value="">{t("eventAllKinds")}</option>
            {KIND_OPTIONS.map((kind) => (
              <option key={kind} value={kind}>{t(`eventKind_${kind}`)}</option>
            ))}
          </NativeSelect>
        </div>
        <div className="select-field">
          <label htmlFor={`${id}-phase`}>{t("eventFilterPhase")}</label>
          <NativeSelect
            aria-label={t("eventFilterPhase")}
            id={`${id}-phase`}
            value={value.phase}
            onChange={(e) => onChange({ ...value, phase: e.target.value as EventFilter["phase"] })}
          >
            <option value="">{t("eventAllPhases")}</option>
            {PHASE_OPTIONS.map((phase) => (
              <option key={phase} value={phase}>{t(`eventPhase_${phase}`)}</option>
            ))}
          </NativeSelect>
        </div>
        {accounts.length > 1 && (
          <div className="select-field">
            <label htmlFor={`${id}-account`}>{t("eventAccount")}</label>
            <NativeSelect
              aria-label={t("eventAccount")}
              id={`${id}-account`}
              value={value.account}
              onChange={(e) => onChange({ ...value, account: e.target.value })}
            >
              <option value="">{t("eventAllAccounts")}</option>
              {accounts.map((account) => (
                <option key={account} value={account}>@{account}</option>
              ))}
            </NativeSelect>
          </div>
        )}
      </div>
      {hasActiveFilter && (
        <button
          type="button"
          className="event-filters-clear"
          onClick={() => onChange({ kind: "", phase: "", account: "" })}
        >
          {t("filtersReset")}
        </button>
      )}
    </fieldset>
  );
}
