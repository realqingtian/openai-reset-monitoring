/* 首屏展示时间结论，详细依据按需展开；来源措辞不直接换算为浏览者的今天。 */
import { useEffect, useId, useState, type ReactNode } from "react";
import { AnimatePresence, motion } from "motion/react";
import { useTranslation } from "react-i18next";
import type { ResetForecast } from "../../api/types";
import { useLang } from "../../i18n/useLang";
import { useTime } from "../../context/TimeContext";
import { SVG_CHEV } from "../../components/icons";
import { safeUrl } from "../../utils/format";

export function ForecastSummary({
  forecast,
  compact = false,
  hideQuoteBody = false,
  lastReset,
}: {
  forecast?: ResetForecast | null;
  compact?: boolean;
  hideQuoteBody?: boolean;
  lastReset?: ReactNode;
}) {
  const { t } = useTranslation();
  const lang = useLang();
  const time = useTime();
  const [now, setNow] = useState(Date.now);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  // 保持外层面板在收起动画结束前可见，同时让 SSR 首屏继续输出 hidden=""。
  const [evidencePresent, setEvidencePresent] = useState(false);
  const evidenceId = useId();
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(id);
  }, []);
  const start = Date.parse(forecast?.window_start || "");
  const end = Date.parse(forecast?.window_end || "");
  const elapsed = Number.isFinite(end) && now > end;
  const active =
    !!forecast &&
    ["announced", "estimated"].includes(forecast.status) &&
    !elapsed &&
    Number.isFinite(start) &&
    Number.isFinite(end);
  const preview = forecast?.pending_preview;
  const pending = !!preview && !elapsed;
  const previewPublishedMs = preview ? Date.parse(preview.published_at) : Number.NaN;
  const oldPreview = !!preview && Number.isFinite(previewPublishedMs) && now - previewPublishedMs >= 24 * 60 * 60 * 1000;
  const reason = elapsed
    ? "elapsed"
    : forecast?.reason_code === "cadence" && forecast.method === "history"
      ? "cadence_history"
      : forecast?.reason_code || "insufficient";
  const locale = lang === "zh" ? "zh-CN" : "en-US";
  const fmt = (value: string) =>
    new Intl.DateTimeFormat(locale, {
      ...time.options,
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(new Date(value));
  const clock = (value: string) =>
    new Intl.DateTimeFormat(locale, {
      ...time.options,
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(new Date(value));
  const day = (value: string) =>
    new Intl.DateTimeFormat(locale, { ...time.options, month: "short", day: "numeric" }).format(new Date(value));
  const heading = elapsed ? "forecastAwaitUpdate" : "forecastTimeUnknown";
  const origin = active
    ? forecast.status === "announced"
      ? "forecastSourcePreview"
      : "forecastSourceEstimate"
    : pending
      ? "forecastSourcePreview"
      : "forecastSourceTracking";
  const originTone = active
    ? forecast.status === "announced"
      ? "announced"
      : "estimated"
    : pending
      ? "preview"
      : "tracking";
  const explanation =
    pending && !active
      ? oldPreview
        ? "forecastEarlierPreviewHint"
        : preview.timing === "same_day"
          ? "forecastSameDayHint"
          : "forecastUntimedHint"
      : `forecastReason_${reason}`;
  const followup = active
    ? t(now < start ? "forecastWindowNotStarted" : "forecastWindowTracking")
    : t(pending ? "forecastAutoFollowup" : "forecastWatchFollowup");
  const previewUrl = preview ? safeUrl(preview.url) : "#";
  const sample = forecast && (
    <p className="forecast-sample">
      {t("forecastSamples", { posts: forecast.sample_posts, events: forecast.sample_events })}
      {forecast.sample_since && forecast.sample_until && (
        <span>{t("forecastCoverage", { start: day(forecast.sample_since), end: day(forecast.sample_until) })}</span>
      )}
    </p>
  );

  return (
    <div
      className={
        "forecast-summary" +
        (compact ? " forecast-summary--compact" : "") +
        (hideQuoteBody ? " forecast-summary--hero" : "")
      }
      data-tone={originTone}
    >
      <div
        className={"forecast-summary-heading" + (compact && !active ? " forecast-summary-heading--secondary" : "")}
      >
        <span className={`forecast-origin is-${originTone}`}>
          <span className="status-dot" aria-hidden="true" />
          {t(origin)}
        </span>
        {active && (
          <span className="forecast-window-tag">
            {t(forecast.status === "announced" ? "forecastAnnouncedWindow" : "forecastEstimatedWindow")}
          </span>
        )}
      </div>
      {active ? (
        <strong
          className="forecast-outlook forecast-window"
          title={`UTC ${forecast.window_start} — ${forecast.window_end}`}
        >
          <span>{t("forecastExpectedReset")}</span>
          <time dateTime={forecast.window_start!}>{fmt(forecast.window_start!)}</time>
          <span aria-hidden="true">–</span>
          <time dateTime={forecast.window_end!}>
            {time.dayKey(new Date(start)) === time.dayKey(new Date(end))
              ? clock(forecast.window_end!)
              : fmt(forecast.window_end!)}
          </time>
        </strong>
      ) : (
        <strong className="forecast-outlook">
          {compact && heading === "forecastTimeUnknown" ? (
            <>
              <span className="forecast-outlook-full">{t(heading)}</span>
              <span className="forecast-outlook-short">{t("forecastTimeUnknownShort")}</span>
            </>
          ) : (
            t(heading)
          )}
        </strong>
      )}
      <p className="forecast-explanation">
        {compact && explanation === "forecastSameDayHint" ? (
          <>
            <span className="forecast-detail-full">{t(explanation, { account: preview?.account })}</span>
            <span className="forecast-detail-short">{t("forecastSameDayHintShort")}</span>
          </>
        ) : (
          t(explanation, { account: preview?.account })
        )}
      </p>
      {preview && !hideQuoteBody && (
        <div className="forecast-next-source">
          <p className="forecast-preview-text">{preview.text}</p>
          <div className="forecast-source-meta">
            <span>{t("forecastSourceAccount", { account: preview.account })}</span>
            <time dateTime={preview.published_at}>{fmt(preview.published_at)}</time>
            {previewUrl !== "#" && (
              <a className="forecast-source-link" href={previewUrl} target="_blank" rel="noopener noreferrer">
                {t("forecastViewPreview")}
              </a>
            )}
          </div>
        </div>
      )}
      {active && (
        <p className="forecast-confidence">
          {t(forecast.confidence === "medium" ? "forecastConfidenceMedium" : "forecastConfidenceLow")} · {time.label} ·{" "}
          {t("forecastNotPersonal")}
        </p>
      )}
      {lastReset}
      <div className={"forecast-summary-footer" + (hideQuoteBody ? " hero-chip-row" : "")}>
        {hideQuoteBody ? (
          preview &&
          (previewUrl !== "#" ? (
            <a
              className="hero-chip hero-source-chip"
              href={previewUrl}
              target="_blank"
              rel="noopener noreferrer"
              title={t("forecastViewPreview")}
            >
              <span className="hero-source-account">@{preview.account}</span>
              <span className="hero-chip-sep" aria-hidden="true">
                ·
              </span>
              <time dateTime={preview.published_at}>{fmt(preview.published_at)}</time>
              <span className="hero-chip-arrow" aria-hidden="true">
                ↗
              </span>
            </a>
          ) : (
            <span className="hero-chip hero-source-chip is-static">
              <span className="hero-source-account">@{preview.account}</span>
              <span className="hero-chip-sep" aria-hidden="true">
                ·
              </span>
              <time dateTime={preview.published_at}>{fmt(preview.published_at)}</time>
            </span>
          ))
        ) : (
          <p className={"forecast-followup" + (compact ? " forecast-followup--overview" : "")}>{followup}</p>
        )}
        {forecast && (!!forecast.evidence.length || compact) && (
          <button
            className={"forecast-evidence-toggle" + (hideQuoteBody ? " hero-chip" : "")}
            type="button"
            aria-expanded={evidenceOpen}
            aria-controls={evidenceId}
            onClick={() =>
              setEvidenceOpen((open) => {
                const next = !open;
                if (next) setEvidencePresent(true);
                return next;
              })
            }
          >
            <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CHEV }} />
            {t(evidenceOpen ? "forecastEvidenceHide" : "forecastEvidence")}
          </button>
        )}
      </div>
      {!compact && sample}
      {forecast && (
        <div
          className="forecast-evidence forecast-evidence-panel"
          id={evidenceId}
          hidden={!evidenceOpen && !evidencePresent}
          role="region"
          aria-label={t("forecastEvidence")}
        >
          <AnimatePresence initial={false} onExitComplete={() => setEvidencePresent(false)}>
            {evidenceOpen && (
              <motion.div
                key="evidence-inner"
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0 }}
                transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
                style={{ overflow: "hidden" }}
              >
                <div className="forecast-evidence-scroll">
                  {compact && (
                    <>
                      <p className="forecast-followup forecast-followup--details">{followup}</p>
                      {sample}
                    </>
                  )}
                  {forecast.evidence.map((entry) => {
                    const entryUrl = safeUrl(entry.url);
                    return (
                      <article className="forecast-evidence-item" key={entry.id}>
                        <time dateTime={entry.published_at}>{fmt(entry.published_at)}</time>
                        <p>{entry.text}</p>
                        {entry.analysis && (
                          <p className="forecast-analysis">
                            {t("forecastAnalysisLabel")}
                            {entry.analysis}
                          </p>
                        )}
                        {entryUrl !== "#" && (
                          <a href={entryUrl} target="_blank" rel="noopener noreferrer">
                            {t("viewOnX")}
                          </a>
                        )}
                      </article>
                    );
                  })}
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      )}
    </div>
  );
}
