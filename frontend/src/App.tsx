/* macOS 3-Pane Studio 壳层：左侧常驻侧边栏 + 主工作区（动态总览 / 重置日历 / 活跃热力图）与三向联动。 */

import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { AnimatePresence, MotionConfig, motion } from "motion/react";
import { useTranslation } from "react-i18next";
import { j } from "./api/client";
import type { EventFilter, Stats, Status, Tweet } from "./api/types";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { TimeProvider } from "./context/TimeContext";
import { ThemeProvider } from "./context/ThemeContext";
import { ToastProvider } from "./context/ToastContext";
import { LangModeProvider } from "./i18n/LangModeContext";
import { Footer } from "./components/Footer";
import { Nav, type StudioView } from "./components/Nav";
import { NAV_FILTER } from "./components/nav-icons";
import { CalendarView, MiniCalendar, StatusHero, useCalendarOverview } from "./features/calendar/Calendar";
import { Feed } from "./features/feed/Feed";
import { MiniRhythm, RhythmCard } from "./features/sidebar/Sidebar";
import { EventFilters } from "./features/events/EventFilters";

const PublicSubscriptionsPanel = lazy(() =>
  import("./features/subscriptions/PublicSubscriptions").then((module) => ({
    default: module.PublicSubscriptionsPanel,
  })),
);

// 邮件确认与退订链接使用独立入口，不占用主工作区导航状态。
const isSubscriptionEntry = () => /^#(?:email-confirm|subscription)=|^#visitor-subscriptions$/.test(location.hash);
const subscribeEntry = (listener: () => void) => {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
};

function scrollTopIfNeeded() {
  if (typeof window === "undefined" || window.scrollY <= 140) return;
  const reduced =
    typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  window.scrollTo({ top: 0, behavior: reduced ? "auto" : "smooth" });
}

function Panel() {
  const { t } = useTranslation();
  const auth = useAuth();
  const subscriptionEntry = useSyncExternalStore(subscribeEntry, isSubscriptionEntry);
  const [activeView, setActiveView] = useState<StudioView>("feed");
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  // 首屏默认展示重置相关公告与译文，避免 24h 空窗期出现大片空白。
  const [history, setHistory] = useState(true);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filterPanelId = useId();
  const viewTabPrefix = useId();
  const [feedFilter, setFeedFilter] = useState<EventFilter>({ kind: "", phase: "", account: "" });
  const [status, setStatus] = useState<Status | null>(null);
  const [tweets, setTweets] = useState<Tweet[]>([]);
  const [hits, setHits] = useState<Tweet[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [calTick, setCalTick] = useState(0);
  const [calendarLoading, setCalendarLoading] = useState(false);

  const [ready, setReady] = useState({ tweets: false, hits: false, stats: false });
  const [errors, setErrors] = useState<string[]>([]);
  const [refreshing, setRefreshing] = useState(true);
  const requestRef = useRef<AbortController | null>(null);
  const { syncRequired } = auth;

  // 日历与预测缓存提升到壳层，切换视图或复用右栏小日历时不重复拉取同月接口。
  const calendarOverview = useCalendarOverview(calTick);

  const refresh = useCallback(
    async (refreshCalendar = true) => {
      // 后发请求取代旧请求，避免慢响应覆盖刚完成的手动检查。
      requestRef.current?.abort();
      const controller = new AbortController();
      requestRef.current = controller;
      setRefreshing(true);
      if (refreshCalendar) setCalTick((n) => n + 1);
      async function load<T>(url: string, apply: (data: T) => void, key: string) {
        try {
          const data = await j<T>(url, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]) });
          if (!controller.signal.aborted) {
            apply(data);
            setErrors((old) => old.filter((item) => item !== key));
          }
        } catch {
          if (!controller.signal.aborted) setErrors((old) => (old.includes(key) ? old : [...old, key]));
        } finally {
          if (!controller.signal.aborted && key !== "status") {
            setReady((old) => ({ ...old, [key]: true }));
          }
        }
      }
      // 各区收到数据即展示；一个接口失败不会丢弃其余成功结果。
      const query = new URLSearchParams({ limit: "10" });
      if (feedFilter.kind) query.set("kind", feedFilter.kind);
      if (feedFilter.phase) query.set("phase", feedFilter.phase);
      if (feedFilter.account) query.set("account", feedFilter.account);
      await Promise.all([
        load<Status>(
          "/api/status",
          (st) => {
            setStatus(st);
            syncRequired(st.access_protected);
          },
          "status",
        ),
        load<Tweet[]>(`/api/tweets?${query}`, setTweets, "tweets"),
        load<Tweet[]>(`/api/hits?${query}`, setHits, "hits"),
        load<Stats>("/api/stats", setStats, "stats"),
      ]);
      if (!controller.signal.aborted) {
        setRefreshing(false);
        requestRef.current = null;
      }
    },
    [syncRequired, feedFilter],
  );

  useEffect(() => {
    // 日历概览挂载时已自行请求，首轮不再递增 calTick 触发第二次拉取。
    let alive = true;
    // StrictMode 预挂载结束后再发请求，避免同一首屏产生两套网络请求。
    queueMicrotask(() => {
      if (alive) void refresh(false);
    });
    const id = setInterval(() => {
      if (!document.hidden && !requestRef.current) void refresh();
    }, 60000);
    return () => {
      alive = false;
      clearInterval(id);
      requestRef.current?.abort();
    };
  }, [refresh]);

  // 站点名称：页面标题与导航栏名称可经 MONITOR_SITE_NAME 配置
  useEffect(() => {
    if (status?.site_name) document.title = status.site_name;
  }, [status?.site_name]);

  const handleChangeView = useCallback((view: StudioView) => {
    if (isSubscriptionEntry()) location.hash = "";
    setActiveView(view);
    scrollTopIfNeeded();
  }, []);

  const handleRailDateSelect = useCallback((dateKey: string | null) => {
    setSelectedDate((prev) => (dateKey == null || prev === dateKey ? null : dateKey));
  }, []);

  const openDateInFeed = useCallback((dateKey: string) => {
    setSelectedDate(dateKey);
    setHistory(true);
    setActiveView("feed");
    scrollTopIfNeeded();
  }, []);

  const openDateInCalendar = useCallback((dateKey: string) => {
    setSelectedDate(dateKey);
    setActiveView("calendar");
    scrollTopIfNeeded();
  }, []);

  const clearSelectedDate = useCallback(() => {
    setSelectedDate(null);
  }, []);

  const hasFilter = !!(feedFilter.kind || feedFilter.phase || feedFilter.account);
  const currentList = history ? hits : tweets;
  const activeReady = ready[history ? "hits" : "tweets"];
  const countBadge = selectedDate
    ? null
    : hasFilter
      ? activeReady
        ? `${currentList.length}${currentList.length >= 10 ? "+" : ""}`
        : null
      : history
        ? stats
          ? String(stats.total_hits)
          : activeReady
            ? String(hits.length)
            : null
        : status
          ? String(status.tweets_24h)
          : activeReady
            ? String(tweets.length)
            : null;

  const heroForecast = calendarOverview.forecast ?? stats?.forecast ?? null;
  const heroLatest = calendarOverview.latestCompletion ?? heroForecast?.last_reset_at ?? null;
  const heroLoading = !heroForecast && (calendarOverview.loading || !ready.stats);
  const heroError = !heroForecast && calendarOverview.error && errors.includes("stats");
  const navRefreshing =
    refreshing || (!subscriptionEntry && (calendarOverview.loading || (activeView === "calendar" && calendarLoading)));

  return (
    <>
      <button
        className="skip-link"
        type="button"
        onClick={() => document.getElementById("panel-content")?.focus()}
      >
        {t("skipToContent")}
      </button>

      <div className="app-shell" data-refreshing={navRefreshing ? "true" : "false"}>
        <Nav
          activeView={activeView}
          onChangeView={handleChangeView}
          status={status}
          latestCompletion={heroLatest}
          refreshing={navRefreshing}
          onCheckDone={() => refresh()}
          tabIdPrefix={viewTabPrefix}
          hideNavTabs={subscriptionEntry}
        />

        <div className="studio-content">
          <main id="panel-content" className="studio-main" tabIndex={-1}>
            <h1 className="sr-only">{status?.site_name || t("panelOverview")}</h1>

            {errors.length > 0 && (
              <div className="panel-load-error" role="alert">
                <span>{t("panelPartialFail")}</span>
                <button type="button" disabled={refreshing} onClick={() => void refresh()}>
                  {t("postsRetry")}
                </button>
              </div>
            )}

            {subscriptionEntry ? (
              <div className="studio-subscription-stage">
                <button
                  className="btn btn-ghost"
                  type="button"
                  onClick={() => {
                    location.hash = "";
                  }}
                >
                  {t("backToCalendar")}
                </button>
                <Suspense fallback={<p role="status">{t("monitorLoading")}</p>}>
                  <PublicSubscriptionsPanel />
                </Suspense>
              </div>
            ) : (
              <AnimatePresence mode="wait" initial={false}>
                <motion.div
                  key={activeView}
                  role="tabpanel"
                  id={`${viewTabPrefix}-panel-${activeView}`}
                  aria-labelledby={`${viewTabPrefix}-tab-${activeView}`}
                  className="studio-stage"
                  data-refreshing={navRefreshing ? "true" : "false"}
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0 }}
                  transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                >
                  {activeView === "feed" && (
                    <div className="feed-stack studio-stack">
                      <StatusHero
                        forecast={heroForecast}
                        latestCompletion={heroLatest}
                        loading={heroLoading}
                        error={heroError}
                        onRetry={() => void refresh()}
                      />

                      <div className="studio-overview-grid">
                        <section className="timeline-section" aria-label={t("feedView")}>
                          <div className="posts-heading">
                            <div className="posts-heading-left">
                              <h2>{t("panelPostsTitle")}</h2>
                              {countBadge !== null && <span className="posts-count-pill">{countBadge}</span>}
                            </div>

                            <div className="posts-heading-controls">
                              <div
                                className="feed-tabs"
                                role="group"
                                aria-label={t("feedView")}
                                data-active={history ? "0" : "1"}
                              >
                                <span className="feed-tab-indicator" aria-hidden="true" />
                                <button type="button" aria-pressed={history} onClick={() => setHistory(true)}>
                                  {t("panelResetPosts")}
                                </button>
                                <button type="button" aria-pressed={!history} onClick={() => setHistory(false)}>
                                  {t("panelAllPosts")}
                                </button>
                              </div>

                              <button
                                type="button"
                                className={
                                  "post-filter-icon-btn" +
                                  (filtersOpen ? " is-open" : "") +
                                  (hasFilter ? " has-active" : "")
                                }
                                aria-expanded={filtersOpen}
                                aria-controls={filterPanelId}
                                aria-label={t("postFilters")}
                                title={
                                  hasFilter ? `${t("postFilters")} · ${t("filtersApplied")}` : t("postFilters")
                                }
                                onClick={() => setFiltersOpen((open) => !open)}
                              >
                                <span
                                  className="ui-icon"
                                  aria-hidden="true"
                                  dangerouslySetInnerHTML={{ __html: NAV_FILTER }}
                                />
                                {hasFilter && <span className="post-filter-dot" aria-hidden="true" />}
                              </button>
                            </div>
                          </div>

                          <AnimatePresence initial={false}>
                            {filtersOpen && (
                              <motion.div
                                id={filterPanelId}
                                key="post-filters"
                                className="post-filter-drawer"
                                initial={{ height: 0, opacity: 0 }}
                                animate={{ height: "auto", opacity: 1 }}
                                exit={{ height: 0, opacity: 0 }}
                                transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                                style={{ overflow: "hidden" }}
                              >
                                <EventFilters
                                  value={feedFilter}
                                  accounts={status?.accounts || []}
                                  label={t("postFilters")}
                                  onChange={(next) => {
                                    setReady((old) => ({ ...old, tweets: false, hits: false }));
                                    setTweets([]);
                                    setHits([]);
                                    setFeedFilter(next);
                                  }}
                                />
                              </motion.div>
                            )}
                          </AnimatePresence>

                          <Feed
                            key={(history ? "history" : "recent") + JSON.stringify(feedFilter)}
                            filter={feedFilter}
                            tweets={history ? hits : tweets}
                            mirror={status?.avatar_mirror}
                            history={history}
                            initialLoading={!ready[history ? "hits" : "tweets"]}
                            initialFailed={errors.includes(history ? "hits" : "tweets")}
                            onRetry={() => void refresh()}
                            windowHours={
                              auth.loggedIn
                                ? status?.lookback_hours ?? 24
                                : Math.min(status?.lookback_hours ?? 24, 24)
                            }
                            selectedDate={selectedDate}
                            onClearDate={clearSelectedDate}
                            onJumpToDate={openDateInCalendar}
                          />
                        </section>

                        <aside className="studio-right-rail" aria-label={t("telemetryTitle")}>
                          <MiniCalendar
                            overview={calendarOverview}
                            selectedDate={selectedDate}
                            onSelectDate={handleRailDateSelect}
                            onOpenFullCalendar={() => handleChangeView("calendar")}
                          />
                          <MiniRhythm
                            stats={stats}
                            loading={!ready.stats}
                            selectedDate={selectedDate}
                            onSelectDate={handleRailDateSelect}
                            onOpenFullRhythm={() => handleChangeView("rhythm")}
                          />
                        </aside>
                      </div>
                    </div>
                  )}

                  {activeView === "calendar" && (
                    <CalendarView
                      tick={calTick}
                      overview={calendarOverview}
                      onLoadingChange={setCalendarLoading}
                      selectedDate={selectedDate}
                      onSelectDate={setSelectedDate}
                      onOpenInFeed={openDateInFeed}
                    />
                  )}

                  {activeView === "rhythm" && (
                    <section
                      className="rhythm-view glass-surface"
                      aria-label={t("heatTitle")}
                      aria-busy={!ready.stats}
                    >
                      <AnimatePresence mode="wait" initial={false}>
                        {!ready.stats ? (
                          <motion.div
                            key="rhythm-skeleton"
                            className="rhythm-skeleton"
                            role="status"
                            aria-label={t("monitorLoading")}
                            initial={{ opacity: 0 }}
                            animate={{ opacity: 1 }}
                            exit={{ opacity: 0 }}
                            transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                          >
                            <div className="rhythm-skeleton-head" aria-hidden="true">
                              <div className="rhythm-skeleton-title-group">
                                <span className="skeleton sk-title" />
                                <span className="skeleton sk-mini-pill" />
                              </div>
                              <div className="rhythm-skeleton-meta-group">
                                <span className="skeleton sk-subline" />
                                <span className="skeleton sk-pill-btn" />
                              </div>
                            </div>
                            <span className="skeleton sk-heat" aria-hidden="true" />
                            <div className="rhythm-skeleton-caption" aria-hidden="true">
                              <span className="skeleton sk-subline" />
                              <span className="skeleton sk-mini-pill" />
                            </div>
                            <div className="day-detail dd-skeleton" aria-hidden="true">
                              <span className="skeleton sk-byline" />
                              <span className="skeleton sk-line" />
                              <span className="skeleton sk-line short" />
                            </div>
                          </motion.div>
                        ) : stats ? (
                          <motion.div
                            key="rhythm-content"
                            className="rhythm-content-fade content-fade-in"
                            initial={{ opacity: 0 }}
                            animate={{ opacity: 1 }}
                            exit={{ opacity: 0 }}
                            transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
                          >
                            <RhythmCard
                              stats={stats}
                              selectedDate={selectedDate}
                              onSelectDate={setSelectedDate}
                              onOpenInCalendar={openDateInCalendar}
                              onOpenInFeed={openDateInFeed}
                            />
                          </motion.div>
                        ) : (
                          <motion.p
                            key="rhythm-error"
                            className="section-load-error"
                            initial={{ opacity: 0 }}
                            animate={{ opacity: 1 }}
                            exit={{ opacity: 0 }}
                            transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                          >
                            {t("rhythmLoadFail")}
                          </motion.p>
                        )}
                      </AnimatePresence>
                    </section>
                  )}
                </motion.div>
              </AnimatePresence>
            )}
          </main>

          <Footer status={status} />
        </div>
      </div>
    </>
  );
}

export default function App() {
  return (
    <MotionConfig reducedMotion="user">
      <ThemeProvider>
        <ToastProvider>
          <LangModeProvider>
            <TimeProvider>
              <AuthProvider>
                <Panel />
              </AuthProvider>
            </TimeProvider>
          </LangModeProvider>
        </ToastProvider>
      </ThemeProvider>
    </MotionConfig>
  );
}
