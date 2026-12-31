/* 公告完成状态来自语义分析，预测按窗口展示，不从发帖时间推断生效。 */
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { AnimatePresence, motion } from "motion/react";
import { j } from "../../api/client";
import type { CalendarData, CalendarEvent, ResetForecast, Stats, Status } from "../../api/types";
import { useLang } from "../../i18n/useLang";
import { SVG_CHEV_LEFT, SVG_CHEV_RIGHT, SVG_CLOSE } from "../../components/icons";
import { useTime } from "../../context/TimeContext";
import { ForecastSummary } from "../forecast/ForecastSummary";
import { PostContent } from "../feed/Feed";

type EventVisualState = "done" | "pending" | "unknown";

interface YearMonth {
  y: number;
  m: number;
}

function eventState(ev: CalendarEvent): EventVisualState {
  return ev.phase === "completed" ? "done" : ev.phase === "scheduled" ? "pending" : "unknown";
}

function parseIsoDay(value: string | null | undefined): YearMonth | null {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const [y, m, d] = value.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() + 1 !== m || dt.getUTCDate() !== d) return null;
  return { y, m };
}

function compareYm(from: YearMonth, to: YearMonth): -1 | 0 | 1 {
  if (to.y > from.y || (to.y === from.y && to.m > from.m)) return 1;
  if (to.y < from.y || (to.y === from.y && to.m < from.m)) return -1;
  return 0;
}

const calDaysVariants = {
  enter: (dir: number) => ({ opacity: 0, x: dir * 18 }),
  center: { opacity: 1, x: 0 },
  exit: (dir: number) => ({ opacity: 0, x: dir * -14 }),
};

const calHeadingVariants = {
  enter: (dir: number) => ({ opacity: 0, y: dir * 6 }),
  center: { opacity: 1, y: 0 },
  exit: (dir: number) => ({ opacity: 0, y: dir * -5 }),
};

function renderShortcutHint(text: string): ReactNode {
  return text
    .split(/(\[|\]|\bT\b)/g)
    .map((part) => part.trim())
    .filter((part) => part.length > 0)
    .map((part, idx) =>
      part === "[" || part === "]" || part === "T" ? (
        <kbd key={`${part}-${idx}`}>{part}</kbd>
      ) : (
        <span key={`${part}-${idx}`}>{part}</span>
      ),
    );
}

export interface CalendarOverview {
  data: CalendarData | null;
  forecast: ResetForecast | null;
  latestCompletion: string | null;
  monthEvents: Map<string, CalendarEvent[]>;
  loading: boolean;
  error: boolean;
  activeYm: YearMonth;
  loadMonth: (y: number, m: number, force?: boolean) => void;
}

/* 共享日历与预测快照：跨视图切换复用已加载月份缓存，避免重复请求同一月份。 */
// oxlint-disable-next-line react/only-export-components -- 统一共享日历快照 Hook 与视图组件。
export function useCalendarOverview(tick: number): CalendarOverview {
  const time = useTime();
  const initial = parseIsoDay(time.dayKey(new Date())) ?? {
    y: new Date().getUTCFullYear(),
    m: new Date().getUTCMonth() + 1,
  };
  const [activeYm, setActiveYm] = useState<YearMonth>(() => initial);
  const [data, setData] = useState<CalendarData | null>(null);
  // 预测是全局快照，月记录单独缓存；翻月不清空预测，也不把旧月记录当成新月的空结果。
  const [monthEvents, setMonthEvents] = useState<Map<string, CalendarEvent[]>>(() => new Map());
  const monthTicksRef = useRef<Map<string, number>>(new Map());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [requestSeq, setRequestSeq] = useState(0);
  const forceRef = useRef(false);

  const loadMonth = useCallback((y: number, m: number, force = false) => {
    setActiveYm((prev) => (prev.y === y && prev.m === m ? prev : { y, m }));
    if (force) {
      forceRef.current = true;
      setRequestSeq((n) => n + 1);
    }
  }, []);

  useEffect(() => {
    const monthKey = `${activeYm.y}-${activeYm.m}`;
    const force = forceRef.current;
    forceRef.current = false;
    if (!force && monthTicksRef.current.get(monthKey) === tick) {
      setLoading(false);
      setError(false);
      return;
    }
    const controller = new AbortController();
    queueMicrotask(() => {
      if (controller.signal.aborted) return;
      setLoading(true);
      setError(false);
      void j<CalendarData>(`/api/calendar?year=${activeYm.y}&month=${activeYm.m}`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]),
      })
        .then((d) => {
          if (controller.signal.aborted) return;
          setData(d);
          setError(false);
          monthTicksRef.current.set(monthKey, tick);
          setMonthEvents((old) => {
            const next = new Map(old);
            next.delete(monthKey);
            next.set(monthKey, d.events);
            if (next.size > 12) {
              const evicted = next.keys().next().value;
              if (evicted) {
                next.delete(evicted);
                monthTicksRef.current.delete(evicted);
              }
            }
            return next;
          });
        })
        .catch(() => {
          if (!controller.signal.aborted) setError(true);
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
    });
    return () => controller.abort();
  }, [activeYm.y, activeYm.m, tick, requestSeq]);

  const forecast = data?.forecast ?? null;
  const latestCompletion = forecast?.last_reset_at ?? null;

  return useMemo(
    () => ({
      data,
      forecast,
      latestCompletion,
      monthEvents,
      loading,
      error,
      activeYm,
      loadMonth,
    }),
    [data, forecast, latestCompletion, monthEvents, loading, error, activeYm, loadMonth],
  );
}

export interface StatusHeroProps {
  forecast?: ResetForecast | null;
  latestCompletion?: string | null;
  loading?: boolean;
  error?: boolean;
  onRetry?: () => void;
}

export function StatusHero({ forecast, latestCompletion, loading = false, error = false, onRetry }: StatusHeroProps) {
  const { t } = useTranslation();
  const time = useTime();
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(id);
  }, []);

  const lastReset = latestCompletion !== undefined ? latestCompletion : (forecast?.last_reset_at ?? null);
  const hasLastReset = !!lastReset && Number.isFinite(Date.parse(lastReset)) && Date.parse(lastReset) <= now;
  const showLoading = loading && forecast == null;
  const showError = !showLoading && error && forecast == null;

  return (
    <section className="status-hero hero-mesh" aria-label={t("forecastPanelTitle")}>
      <div className="status-hero-main" aria-busy={showLoading}>
        {showLoading ? (
          <div className="hero-skeleton" role="status" aria-label={t("monitorLoading")}>
            <span className="sr-only">{t("monitorLoading")}</span>
            <div className="hero-skeleton-heading" aria-hidden="true">
              <span className="skeleton sk-hero-eyebrow" />
            </div>
            <span className="skeleton sk-hero-title" aria-hidden="true" />
            <span className="skeleton sk-hero-desc" aria-hidden="true" />
            <div className="hero-skeleton-chips" aria-hidden="true">
              <span className="skeleton sk-hero-chip" />
              <span className="skeleton sk-hero-chip is-short" />
            </div>
          </div>
        ) : showError ? (
          <div className="forecast-loading forecast-error content-fade-in" role="alert">
            <span>{t("calLoadFail")}</span>
            {onRetry && (
              <button type="button" className="btn btn-ghost" onClick={onRetry}>
                {t("postsRetry")}
              </button>
            )}
          </div>
        ) : (
          <div className="content-fade-in">
            <ForecastSummary forecast={forecast} compact hideQuoteBody />
          </div>
        )}
      </div>

      <aside
        className="hero-confirmed-card"
        aria-label={t("lastConfirmedShort")}
        title={t("forecastLastCompletedHint")}
      >
        <div className="hero-confirmed-head">
          <span className="hero-confirmed-label">{t("lastConfirmedShort")}</span>
          <span className={"hero-confirmed-dot" + (hasLastReset ? " is-live" : " is-empty")} aria-hidden="true" />
        </div>
        {hasLastReset ? (
          <time className="hero-confirmed-time content-fade-in" dateTime={lastReset}>
            {time.stamp(lastReset).slice(0, 16)}
          </time>
        ) : showLoading ? (
          <div className="hero-confirmed-skeleton" role="status" aria-label={t("monitorLoading")}>
            <span className="sr-only">{t("monitorLoading")}</span>
            <span className="skeleton sk-hero-confirmed" aria-hidden="true" />
          </div>
        ) : (
          <span className="hero-confirmed-empty content-fade-in">
            {t(showError ? "calLoadFail" : "noCompletedAnnouncement")}
          </span>
        )}
      </aside>
    </section>
  );
}

export interface MiniCalendarProps {
  overview: CalendarOverview;
  selectedDate?: string | null;
  onSelectDate: (date: string) => void;
  onOpenFullCalendar?: () => void;
}

export function MiniCalendar(props: MiniCalendarProps) {
  const time = useTime();
  return <MiniCalendarBody key={time.mode} {...props} />;
}

function MiniCalendarBody({ overview, selectedDate = null, onSelectDate, onOpenFullCalendar }: MiniCalendarProps) {
  const { t } = useTranslation();
  const time = useTime();
  const dayKey = time.dayKey;
  const lang = useLang();
  const locale = lang === "zh" ? "zh-CN" : "en-US";
  const gridId = useId();

  const [ym, setYm] = useState<YearMonth>(() => {
    return parseIsoDay(selectedDate) ?? parseIsoDay(dayKey(new Date())) ?? overview.activeYm;
  });
  const [now, setNow] = useState(Date.now);

  // 外部选中日期（帖子流或右侧活跃热力图）变化时同步右侧迷你日历月份。
  const [prevSelectedDate, setPrevSelectedDate] = useState(selectedDate);
  if (selectedDate !== prevSelectedDate) {
    setPrevSelectedDate(selectedDate);
    const target = parseIsoDay(selectedDate);
    if (target && (target.y !== ym.y || target.m !== ym.m)) {
      setYm(target);
    }
  }

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(id);
  }, []);

  const { loadMonth } = overview;
  useEffect(() => {
    loadMonth(ym.y, ym.m);
  }, [ym.y, ym.m, loadMonth]);

  const monthKey = `${ym.y}-${ym.m}`;
  const currentEvents = overview.monthEvents.get(monthKey);
  const isActiveMonth = overview.activeYm.y === ym.y && overview.activeYm.m === ym.m;
  const loading = overview.loading || (!currentEvents && (!isActiveMonth || !overview.error));
  const err = isActiveMonth && overview.error;

  const byDay = useMemo(() => {
    const map = new Map<string, CalendarEvent[]>();
    currentEvents?.forEach((ev) => {
      const key = dayKey(new Date(ev.created_at));
      map.set(key, [...(map.get(key) || []), ev]);
    });
    return map;
  }, [currentEvents, dayKey]);

  const weekdays = useMemo(() => {
    if (lang === "zh") {
      const fmt = new Intl.DateTimeFormat("zh-CN", { weekday: "narrow", timeZone: "UTC" });
      // 2024-01-01 为周一，顺次取周一至周日单字表头，贴合右侧窄栏排版。
      return Array.from({ length: 7 }, (_, i) => fmt.format(new Date(Date.UTC(2024, 0, 1 + i))));
    }
    return [1, 2, 3, 4, 5, 6, 7].map((i) => t(`calWd${i}`));
  }, [lang, t]);

  const cells = useMemo(() => {
    const offset = (new Date(Date.UTC(ym.y, ym.m - 1, 1)).getUTCDay() + 6) % 7;
    const daysInMonth = new Date(Date.UTC(ym.y, ym.m, 0)).getUTCDate();
    const total = Math.ceil((offset + daysInMonth) / 7) * 7;
    return Array.from({ length: total }, (_, i) => {
      const date = new Date(Date.UTC(ym.y, ym.m - 1, i + 1 - offset));
      return { key: date.toISOString().slice(0, 10), num: date.getUTCDate(), off: date.getUTCMonth() + 1 !== ym.m };
    });
  }, [ym]);

  const forecast = overview.forecast;
  const activeWindow =
    !!forecast &&
    ["announced", "estimated"].includes(forecast.status) &&
    !!forecast.window_start &&
    !!forecast.window_end &&
    Date.parse(forecast.window_end) >= now;
  const predStartDay = activeWindow ? dayKey(new Date(forecast.window_start!)) : null;
  const predEndDay = activeWindow ? dayKey(new Date(forecast.window_end!)) : null;
  const inWindow = (day: string) => !!predStartDay && !!predEndDay && day >= predStartDay && day <= predEndDay;
  const today = dayKey(new Date(now));

  const month = new Intl.DateTimeFormat(locale, { month: "long", year: "numeric", timeZone: "UTC" }).format(
    new Date(Date.UTC(ym.y, ym.m - 1, 1)),
  );

  const goMonth = useCallback(
    (delta: number) => {
      const next = new Date(Date.UTC(ym.y, ym.m - 1 + delta, 1));
      setYm({ y: next.getUTCFullYear(), m: next.getUTCMonth() + 1 });
    },
    [ym.y, ym.m],
  );

  const goToday = useCallback(() => {
    const target = parseIsoDay(dayKey(new Date()));
    if (target && (ym.y !== target.y || ym.m !== target.m)) {
      setYm(target);
    }
  }, [dayKey, ym]);

  return (
    <section className="mini-calendar-card glass-surface" aria-label={t("calTitle")} aria-busy={loading}>
      <span className="cal-load-indicator" aria-hidden="true" />
      <div className="mini-cal-head">
        <h3 className="mini-cal-title">{month}</h3>
        <div className="mini-cal-nav" role="group" aria-label={t("calNavigation")}>
          <button
            className="mini-cal-btn"
            type="button"
            aria-label={t("calPrev")}
            title={t("calPrev")}
            aria-controls={gridId}
            onClick={() => goMonth(-1)}
          >
            <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CHEV_LEFT }} />
          </button>
          <button
            className="mini-cal-today-btn"
            type="button"
            title={t("heatBackToToday")}
            aria-controls={gridId}
            onClick={goToday}
          >
            {t("calToday")}
          </button>
          <button
            className="mini-cal-btn"
            type="button"
            aria-label={t("calNext")}
            title={t("calNext")}
            aria-controls={gridId}
            onClick={() => goMonth(1)}
          >
            <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CHEV_RIGHT }} />
          </button>
        </div>
      </div>

      {err && (
        <div className="mini-cal-error" role="alert">
          <button type="button" disabled={loading} onClick={() => loadMonth(ym.y, ym.m, true)}>
            {t("calMonthRetry")}
          </button>
        </div>
      )}

      <div
        className={"mini-cal-grid" + (loading && !currentEvents ? " is-loading" : " is-loaded")}
        id={gridId}
        role="group"
        aria-label={month}
      >
        <div className="mini-cal-weekdays">
          {weekdays.map((wd, idx) => (
            <span key={idx} className="mini-cal-wd">
              {wd}
            </span>
          ))}
        </div>
        <div className="mini-cal-days">
          {cells.map((cell) => {
            if (cell.off) {
              return <span key={cell.key} className="mini-cal-cell off mini-cal-empty" aria-hidden="true" />;
            }
            const list = byDay.get(cell.key) || [];
            const hasEvents = list.length > 0;
            const cellInWindow = inWindow(cell.key);
            const isToday = cell.key === today;
            const isSelected = cell.key === selectedDate;
            const states: EventVisualState[] = [];
            if (list.some((ev) => eventState(ev) === "done")) states.push("done");
            if (list.some((ev) => eventState(ev) === "pending")) states.push("pending");
            if (list.some((ev) => eventState(ev) === "unknown")) states.push("unknown");
            return (
              <button
                key={cell.key}
                type="button"
                className={`mini-cal-cell${isToday ? " today" : ""}${isSelected ? " sel" : ""}${hasEvents ? " has-events" : ""}${cellInWindow ? " in-window" : ""}`}
                aria-label={`${t("calSelectDay", { day: cell.key })} · ${currentEvents ? t("calEventCount", { n: list.length }) : t(err ? "calLoadFail" : "monitorLoading")}${cellInWindow ? ` · ${t("forecastWindowShort")}` : ""}`}
                aria-pressed={isSelected}
                onClick={() => onSelectDate(cell.key)}
              >
                <span className="mini-cal-num">{cell.num}</span>
                {(hasEvents || cellInWindow) && (
                  <span className="mini-cal-dots" aria-hidden="true">
                    {states.map((st) => (
                      <span key={st} className={`cal-dot ${st}`} />
                    ))}
                    {cellInWindow && <span className="cal-dot-window" />}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      <div className="mini-cal-legend">
        <span className="mini-cal-legend-item">
          <span className="cal-dot done" aria-hidden="true" />
          {t("calLegendDone")}
        </span>
        <span className="mini-cal-legend-item">
          <span className="cal-dot pending" aria-hidden="true" />
          {t("calLegendPending")}
        </span>
        <span className="mini-cal-legend-item">
          <span className="cal-dot today" aria-hidden="true" />
          {t("calToday")}
        </span>
        <span className="mini-cal-legend-item">
          <span className="cal-dot unknown" aria-hidden="true" />
          {t("stUnknown")}
        </span>
      </div>

      {onOpenFullCalendar && (
        <div className="mini-cal-foot">
          <button type="button" className="mini-cal-open-btn" onClick={onOpenFullCalendar}>
            <span>{t("openFullCalendar")}</span>
            <span aria-hidden="true">→</span>
          </button>
        </div>
      )}
    </section>
  );
}

export interface CalendarViewProps {
  tick?: number;
  selectedDate?: string | null;
  onSelectDate?: (date: string | null) => void;
  onOpenInFeed?: (date: string) => void;
  overview?: CalendarOverview;
  forecast?: ResetForecast | null;
  onLoadingChange?: (loading: boolean) => void;
}

export function CalendarView(props: CalendarViewProps) {
  const time = useTime();
  if (props.overview) {
    return <CalendarViewBody key={time.mode} {...props} overview={props.overview} />;
  }
  return <StandaloneCalendarView key={time.mode} {...props} />;
}

function StandaloneCalendarView(props: CalendarViewProps) {
  const overview = useCalendarOverview(props.tick ?? 0);
  return <CalendarViewBody {...props} overview={overview} />;
}

interface CalendarViewBodyProps extends CalendarViewProps {
  overview: CalendarOverview;
}

function CalendarViewBody({
  selectedDate = null,
  onSelectDate,
  onOpenInFeed,
  overview,
  forecast: forecastProp,
  onLoadingChange,
}: CalendarViewBodyProps) {
  const { t } = useTranslation();
  const time = useTime();
  const dayKey = time.dayKey;
  const lang = useLang();
  const locale = lang === "zh" ? "zh-CN" : "en-US";
  const gridId = useId();
  const inspectorId = useId();
  const inspectorTitleId = `${inspectorId}-title`;
  const calendarRef = useRef<HTMLElement>(null);

  const [ym, setYm] = useState<YearMonth>(() => {
    return parseIsoDay(selectedDate) ?? parseIsoDay(dayKey(new Date())) ?? overview.activeYm;
  });
  const [navDir, setNavDir] = useState<-1 | 0 | 1>(0);
  const [hoverTip, setHoverTip] = useState<{ x: number; top: number; bottom: number; text: string } | null>(null);
  const [now, setNow] = useState(Date.now);

  // 外部视图（帖子流或热力图）变更 selectedDate 时同步切月并定位该日，避免渲染闪动。
  const [prevSelectedDate, setPrevSelectedDate] = useState(selectedDate);
  if (selectedDate !== prevSelectedDate) {
    setPrevSelectedDate(selectedDate);
    const target = parseIsoDay(selectedDate);
    if (target && (target.y !== ym.y || target.m !== ym.m)) {
      setNavDir(compareYm(ym, target));
      setYm(target);
    }
  }

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(id);
  }, []);

  const { loadMonth } = overview;
  useEffect(() => {
    loadMonth(ym.y, ym.m);
  }, [ym.y, ym.m, loadMonth]);

  useEffect(() => {
    onLoadingChange?.(overview.loading);
  }, [overview.loading, onLoadingChange]);

  useEffect(() => {
    return () => onLoadingChange?.(false);
  }, [onLoadingChange]);

  const monthKey = `${ym.y}-${ym.m}`;
  const currentEvents = overview.monthEvents.get(monthKey);
  const isActiveMonth = overview.activeYm.y === ym.y && overview.activeYm.m === ym.m;
  const loading = overview.loading || (!currentEvents && (!isActiveMonth || !overview.error));
  const err = isActiveMonth && overview.error;

  const byDay = useMemo(() => {
    const map = new Map<string, CalendarEvent[]>();
    currentEvents?.forEach((ev) => {
      const key = dayKey(new Date(ev.created_at));
      map.set(key, [...(map.get(key) || []), ev]);
    });
    map.forEach((events) =>
      events.sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id)),
    );
    return map;
  }, [currentEvents, dayKey]);

  const monthEventDays = useMemo(() => {
    const prefix = `${ym.y}-${String(ym.m).padStart(2, "0")}-`;
    return Array.from(byDay.entries())
      .filter(([day]) => day.startsWith(prefix))
      .sort(([a], [b]) => b.localeCompare(a))
      .slice(0, 6);
  }, [byDay, ym.y, ym.m]);

  const cells = useMemo(() => {
    const offset = (new Date(Date.UTC(ym.y, ym.m - 1, 1)).getUTCDay() + 6) % 7;
    // 固定六周，四/五/六行月份之间切换时，双栏高度稳定不跳动。
    return Array.from({ length: 42 }, (_, i) => {
      const date = new Date(Date.UTC(ym.y, ym.m - 1, i + 1 - offset));
      return { key: date.toISOString().slice(0, 10), num: date.getUTCDate(), off: date.getUTCMonth() + 1 !== ym.m };
    });
  }, [ym]);

  const forecast = overview.forecast ?? forecastProp ?? null;
  const activeWindow =
    !!forecast &&
    ["announced", "estimated"].includes(forecast.status) &&
    !!forecast.window_start &&
    !!forecast.window_end &&
    Date.parse(forecast.window_end) >= now;
  const predStartDay = activeWindow ? dayKey(new Date(forecast.window_start!)) : null;
  const predEndDay = activeWindow ? dayKey(new Date(forecast.window_end!)) : null;
  const inWindow = (day: string) => !!predStartDay && !!predEndDay && day >= predStartDay && day <= predEndDay;
  const today = dayKey(new Date(now));

  const selectedYm = parseIsoDay(selectedDate);
  // 仅当选中日期位于当前展示月内时展示该日详情，翻月浏览时切回空态以免错配。
  const inspectorDay = selectedDate && selectedYm && selectedYm.y === ym.y && selectedYm.m === ym.m ? selectedDate : null;
  const selectedEvents = inspectorDay ? byDay.get(inspectorDay) || [] : [];

  const month = new Intl.DateTimeFormat(locale, { month: "long", year: "numeric", timeZone: "UTC" }).format(
    new Date(Date.UTC(ym.y, ym.m - 1, 1)),
  );

  const closeInspector = useCallback(() => {
    onSelectDate?.(null);
  }, [onSelectDate]);

  // 桌面双栏下在长详情中滚动后切换日期，平滑回到日历顶端以直接看到新日期标题。
  const scrollCalendarTopIfNeeded = useCallback(() => {
    if (typeof window === "undefined" || window.innerWidth <= 1160) return;
    const rect = calendarRef.current?.getBoundingClientRect();
    if (!rect || rect.top >= 0) return;
    const reduced =
      typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const targetTop = Math.max(0, window.scrollY + rect.top - 24);
    window.scrollTo({ top: targetTop, behavior: reduced ? "auto" : "smooth" });
  }, []);

  const goMonth = useCallback(
    (delta: number) => {
      const next = new Date(Date.UTC(ym.y, ym.m - 1 + delta, 1));
      setNavDir(delta < 0 ? -1 : 1);
      setHoverTip(null);
      setYm({ y: next.getUTCFullYear(), m: next.getUTCMonth() + 1 });
    },
    [ym.y, ym.m],
  );

  const goToday = useCallback(() => {
    const currentDay = dayKey(new Date());
    const target = parseIsoDay(currentDay);
    setHoverTip(null);
    if (target && (ym.y !== target.y || ym.m !== target.m)) {
      setNavDir(compareYm(ym, target));
      setYm(target);
    }
    if (selectedDate) {
      onSelectDate?.(currentDay);
    }
  }, [dayKey, ym, selectedDate, onSelectDate]);

  // 键盘切月、回到今天与关闭内联详情：焦点在表单/菜单/弹窗内时让出快捷键。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
      if (document.querySelector("dialog[open]")) return;
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        (target.isContentEditable ||
          target.closest(
            'input, textarea, select, [contenteditable=""], [contenteditable="true"], dialog, [role="menu"], [role="listbox"]',
          ))
      ) {
        return;
      }
      if (event.key === "[") {
        event.preventDefault();
        goMonth(-1);
      } else if (event.key === "]") {
        event.preventDefault();
        goMonth(1);
      } else if ((event.key === "t" || event.key === "T") && !event.repeat) {
        event.preventDefault();
        goToday();
      } else if (event.key === "Escape" && inspectorDay) {
        event.preventDefault();
        closeInspector();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [goMonth, goToday, inspectorDay, closeInspector]);

  // 滚动时立即收起桌面悬停预览，防止浮层脱离原日期格。
  useEffect(() => {
    if (!hoverTip) return;
    const clear = () => setHoverTip(null);
    window.addEventListener("scroll", clear, { passive: true, capture: true });
    return () => window.removeEventListener("scroll", clear, { capture: true });
  }, [hoverTip]);

  const fmtTime = (value: string) =>
    new Intl.DateTimeFormat(locale, { ...time.options, hour: "2-digit", minute: "2-digit", hour12: false }).format(
      new Date(value),
    );

  const fmtQuickDay = (day: string) =>
    new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", timeZone: "UTC" }).format(
      new Date(`${day}T00:00:00Z`),
    );

  const inspectorDate = inspectorDay ? new Date(`${inspectorDay}T00:00:00Z`) : null;

  return (
    <section
      ref={calendarRef}
      className="calendar-view calendar-month calendar-master-detail"
      aria-label={t("calTitle")}
      aria-busy={loading}
    >
      <div className="calendar-month-pane glass-surface">
        <span className="cal-load-indicator" aria-hidden="true" />
        <div className="cal-nav">
          <div className="cal-heading">
            <h2>{t("calTitle")}</h2>
            <h3 aria-live="polite" aria-atomic="true">
              <AnimatePresence mode="wait" initial={false} custom={navDir}>
                <motion.span
                  key={monthKey}
                  custom={navDir}
                  variants={calHeadingVariants}
                  initial="enter"
                  animate="center"
                  exit="exit"
                  transition={{ duration: 0.15, ease: [0.22, 1, 0.36, 1] }}
                  style={{ display: "inline-block" }}
                >
                  {month}
                </motion.span>
              </AnimatePresence>
            </h3>
          </div>
          <div className="cal-month-actions" role="group" aria-label={t("calNavigation")}>
            <button
              className="cal-nav-btn"
              type="button"
              aria-label={t("calPrev")}
              title={t("calPrev")}
              aria-controls={gridId}
              onClick={() => goMonth(-1)}
            >
              <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CHEV_LEFT }} />
            </button>
            <button
              className="cal-nav-btn cal-today-btn"
              type="button"
              title={t("heatBackToToday")}
              aria-controls={gridId}
              onClick={goToday}
            >
              {t("calToday")}
            </button>
            <button
              className="cal-nav-btn"
              type="button"
              aria-label={t("calNext")}
              title={t("calNext")}
              aria-controls={gridId}
              onClick={() => goMonth(1)}
            >
              <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CHEV_RIGHT }} />
            </button>
          </div>
        </div>

        <div className="cal-status-slot">
          {err && (
            <div role="alert">
              <button
                type="button"
                title={t("calLoadFail")}
                disabled={loading}
                onClick={() => loadMonth(ym.y, ym.m, true)}
              >
                {t("calMonthRetry")}
              </button>
            </div>
          )}
        </div>

        {loading && (
          <span className="sr-only" role="status">
            {t("monitorLoading")}
          </span>
        )}

        <div className="cal-grid cal-grid-wrap" id={gridId} role="group" aria-label={month}>
          <div className="cal-weekdays">
            {[1, 2, 3, 4, 5, 6, 7].map((i) => (
              <span key={i} className="cal-wd">
                {t(`calWd${i}`)}
              </span>
            ))}
          </div>
          <AnimatePresence mode="wait" initial={false} custom={navDir}>
            <motion.div
              key={monthKey}
              className="cal-days"
              custom={navDir}
              variants={calDaysVariants}
              initial="enter"
              animate="center"
              exit="exit"
              transition={{ duration: 0.17, ease: [0.22, 1, 0.36, 1] }}
              onMouseLeave={() => setHoverTip(null)}
            >
              {cells.map((cell, index) => {
                const list = byDay.get(cell.key) || [];
                const hasEvents = list.length > 0;
                const cellInWindow = inWindow(cell.key);
                const isSelected = cell.key === inspectorDay;
                // 按语义去重展示状态点，多条事件通过角标补充数量，避免单元格拥挤。
                const states: EventVisualState[] = [];
                if (list.some((ev) => eventState(ev) === "done")) states.push("done");
                if (list.some((ev) => eventState(ev) === "pending")) states.push("pending");
                if (list.some((ev) => eventState(ev) === "unknown")) states.push("unknown");
                return (
                  <button
                    key={cell.key}
                    type="button"
                    className={`cal-cell${cell.off ? " off" : ""}${cell.key === today ? " today" : ""}${isSelected ? " sel" : ""}${hasEvents ? " has-events" : ""}${cellInWindow ? " in-window" : ""}`}
                    aria-label={`${t("calSelectDay", { day: cell.key })} · ${currentEvents ? t("calEventCount", { n: list.length }) : t(err ? "calLoadFail" : "monitorLoading")}${cellInWindow ? ` · ${t("forecastWindowShort")}` : ""}`}
                    aria-pressed={isSelected}
                    aria-expanded={isSelected}
                    aria-controls={isSelected ? inspectorId : undefined}
                    onMouseEnter={(event) => {
                      if (!hasEvents && !cellInWindow) return;
                      if (
                        typeof window !== "undefined" &&
                        typeof window.matchMedia === "function" &&
                        !window.matchMedia("(hover: hover) and (pointer: fine)").matches
                      ) {
                        return;
                      }
                      const rect = event.currentTarget.getBoundingClientRect();
                      let text: string;
                      if (hasEvents) {
                        const first = list[0];
                        const kindLabel = t(
                          first.kind === "card" ? "evCard" : first.kind === "other" ? "evOther" : "evQuota",
                        );
                        const firstState = eventState(first);
                        const stateLabel = t(
                          firstState === "done" ? "stDone" : firstState === "pending" ? "stPending" : "stUnknown",
                        );
                        text = `${cell.key} · ${kindLabel} (${stateLabel})${list.length > 1 ? ` · +${list.length - 1}` : ""}`;
                      } else {
                        text = `${cell.key} · ${t("forecastWindowShort")}`;
                      }
                      setHoverTip({ x: rect.left + rect.width / 2, top: rect.top, bottom: rect.bottom, text });
                    }}
                    onMouseLeave={() => setHoverTip(null)}
                    onClick={() => {
                      setHoverTip(null);
                      if (cell.off) {
                        const target = parseIsoDay(cell.key);
                        if (target) {
                          setNavDir(compareYm(ym, target));
                          setYm(target);
                        }
                      }
                      onSelectDate?.(cell.key);
                      scrollCalendarTopIfNeeded();
                    }}
                    onKeyDown={(event) => {
                      const shift =
                        event.key === "ArrowRight"
                          ? 1
                          : event.key === "ArrowLeft"
                            ? -1
                            : event.key === "ArrowDown"
                              ? 7
                              : event.key === "ArrowUp"
                                ? -7
                                : null;
                      if (shift != null) {
                        const next = event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>(".cal-cell")[
                          index + shift
                        ];
                        if (next) {
                          event.preventDefault();
                          next.focus();
                        }
                      }
                    }}
                  >
                    <span className="cal-num">{cell.num}</span>
                    {(hasEvents || cellInWindow) && (
                      <span className="cal-indicators" aria-hidden="true">
                        {states.map((st) => (
                          <span key={st} className={`cal-dot ${st}`} />
                        ))}
                        {cellInWindow && <span className="cal-dot-window" />}
                      </span>
                    )}
                    {list.length > 1 && (
                      <span className="cal-count-badge" aria-hidden="true">
                        ×{list.length}
                      </span>
                    )}
                  </button>
                );
              })}
            </motion.div>
          </AnimatePresence>
        </div>

        <div className="cal-legend">
          <span className="cal-legend-item">
            <span className="cal-dot done" aria-hidden="true" />
            {t("calLegendDone")}
          </span>
          <span className="cal-legend-item">
            <span className="cal-dot pending" aria-hidden="true" />
            {t("calLegendPending")}
          </span>
          <span className="cal-legend-item">
            <span className="cal-dot unknown" aria-hidden="true" />
            {t("stUnknown")}
          </span>
          <span className="cal-legend-item">
            <span className="cal-dot-window" aria-hidden="true" />
            {t("calLegendWindow")}
          </span>
          <span className="cal-kbd-hint" aria-hidden="true">
            {renderShortcutHint(t("calShortcutHint"))}
          </span>
        </div>
      </div>

      <aside
        id={inspectorId}
        className={"calendar-detail-pane glass-surface" + (inspectorDay ? " is-active" : " is-idle")}
        aria-labelledby={inspectorDay ? inspectorTitleId : undefined}
        aria-label={inspectorDay ? undefined : t("calDateDetails")}
      >
        <AnimatePresence mode="wait" initial={false}>
          {inspectorDay && inspectorDate ? (
            <motion.div
              key={inspectorDay}
              className="calendar-day-inspector"
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
              transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
            >
              <header className="calendar-day-inspector-head">
                <div>
                  <span className="calendar-day-eyebrow">{t("calDateDetails")}</span>
                  <h3 id={inspectorTitleId}>
                    {new Intl.DateTimeFormat(locale, {
                      year: "numeric",
                      month: "long",
                      day: "numeric",
                      timeZone: "UTC",
                    }).format(inspectorDate)}
                  </h3>
                  <p>
                    {new Intl.DateTimeFormat(locale, { weekday: "long", timeZone: "UTC" }).format(inspectorDate)}
                    {inspectorDay === today ? ` · ${t("calToday")}` : ""}
                    {currentEvents ? ` · ${t("calEventCount", { n: selectedEvents.length })}` : ""}
                  </p>
                  <span className="calendar-day-zone">{time.label}</span>
                </div>
                <div className="calendar-day-actions">
                  {onOpenInFeed && (
                    <button
                      type="button"
                      className="cal-jump-btn is-primary"
                      onClick={() => onOpenInFeed(inspectorDay)}
                    >
                      <span>{t("jumpToFeed")}</span>
                      <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CHEV_RIGHT }} />
                    </button>
                  )}
                  <button
                    className="calendar-day-close"
                    type="button"
                    aria-label={t("calCloseDetails")}
                    onClick={closeInspector}
                  >
                    <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CLOSE }} />
                  </button>
                </div>
              </header>

              <div className="calendar-day-inspector-body" aria-busy={loading}>
                {err && (
                  <div className="section-load-error calendar-day-error" role="alert">
                    <span>{t("calLoadFail")}</span>
                    <button
                      className="btn btn-ghost"
                      type="button"
                      disabled={loading}
                      onClick={() => loadMonth(ym.y, ym.m, true)}
                    >
                      {t("postsRetry")}
                    </button>
                  </div>
                )}
                {!currentEvents && loading && (
                  <div className="calendar-day-loading calendar-day-skeleton" role="status" aria-label={t("monitorLoading")}>
                    <span className="sr-only">{t("monitorLoading")}</span>
                    <span className="skeleton sk-byline" aria-hidden="true" />
                    <span className="skeleton sk-line" aria-hidden="true" />
                    <span className="skeleton sk-line short" aria-hidden="true" />
                  </div>
                )}
                {currentEvents && !selectedEvents.length && (
                  <div className="calendar-day-empty">
                    <p>{t(inWindow(inspectorDay) ? "calPredOnly" : "calNoAnnouncements")}</p>
                    <span>{t("calNoAnnouncementsHint")}</span>
                  </div>
                )}
                {selectedEvents.map((ev) => {
                  const state = eventState(ev);
                  return (
                    <article className={`calendar-day-event is-${state}`} key={ev.event_id || ev.id}>
                      <div className="ce-head">
                        <time dateTime={ev.created_at}>{fmtTime(ev.created_at)}</time>
                        <strong>
                          {t(ev.kind === "card" ? "evCard" : ev.kind === "other" ? "evOther" : "evQuota")}
                        </strong>
                        <span
                          className={`ce-state ${state}`}
                          title={t(
                            "eventPhaseHint_" +
                              (state === "done" ? "completed" : state === "pending" ? "scheduled" : "unknown"),
                          )}
                        >
                          {t(state === "done" ? "stDone" : state === "pending" ? "stPending" : "stUnknown")}
                        </span>
                      </div>
                      <PostContent tw={{ ...ev, matched_terms: [] }} />
                      {(ev.evidence?.length || 0) > 1 && (
                        <details className="event-evidence">
                          <summary>{t("eventEvidenceCount", { n: ev.evidence!.length })}</summary>
                          {ev.evidence!.map((source) => (
                            <div className="event-source" key={source.id}>
                              <time dateTime={source.created_at}>{fmtTime(source.created_at)}</time>
                              <PostContent tw={source} />
                            </div>
                          ))}
                        </details>
                      )}
                    </article>
                  );
                })}
              </div>
            </motion.div>
          ) : (
            <motion.div
              key={`idle-${monthKey}`}
              className="calendar-day-inspector is-idle"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.14 }}
            >
              <div className="calendar-detail-empty">
                <span className="calendar-day-eyebrow">{t("calDateDetails")}</span>
                <h3>{month}</h3>
                <p>{t("calNoAnnouncementsHint")}</p>
                {monthEventDays.length > 0 && (
                  <div className="calendar-quick-dates" role="group" aria-label={t("calDateDetails")}>
                    {monthEventDays.map(([day, list]) => {
                      const primaryState = list.some((ev) => eventState(ev) === "done")
                        ? "done"
                        : list.some((ev) => eventState(ev) === "pending")
                          ? "pending"
                          : "unknown";
                      return (
                        <button
                          key={day}
                          type="button"
                          className="calendar-quick-date-btn"
                          onClick={() => onSelectDate?.(day)}
                        >
                          <span className={`cal-dot ${primaryState}`} aria-hidden="true" />
                          <span>{fmtQuickDay(day)}</span>
                          <span className="calendar-quick-date-count">{list.length}</span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </aside>

      {hoverTip != null &&
        createPortal(
          <div
            className="cal-hover-tip"
            aria-hidden="true"
            style={{
              left: Math.max(8, Math.min(hoverTip.x - 140, window.innerWidth - 288)),
              top: hoverTip.top < 108 ? hoverTip.bottom + 8 : hoverTip.top - 40,
              maxWidth: "min(280px, calc(100vw - 16px))",
            }}
          >
            {hoverTip.text}
          </div>,
          document.body,
        )}
    </section>
  );
}

export interface CalendarProps {
  tick: number;
  onLoadingChange: (loading: boolean) => void;
  posts: ReactNode;
  heatmap: ReactNode;
  status?: Status | null;
  stats?: Stats | null;
}

/* 保留兼容导出，单主轴布局直接组合 StatusHero 与 CalendarView。 */
export function CalendarSection({ tick, onLoadingChange, posts, heatmap, stats }: CalendarProps) {
  const overview = useCalendarOverview(tick);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  return (
    <div className="reset-workspace">
      <StatusHero
        forecast={overview.forecast ?? stats?.forecast ?? null}
        latestCompletion={overview.latestCompletion ?? stats?.forecast?.last_reset_at ?? null}
        loading={overview.loading}
        error={overview.error}
        onRetry={() => overview.loadMonth(overview.activeYm.y, overview.activeYm.m, true)}
      />
      <CalendarView
        tick={tick}
        overview={overview}
        selectedDate={selectedDate}
        onSelectDate={setSelectedDate}
        onOpenInFeed={setSelectedDate}
        onLoadingChange={onLoadingChange}
      />
      {heatmap}
      {posts}
    </div>
  );
}
