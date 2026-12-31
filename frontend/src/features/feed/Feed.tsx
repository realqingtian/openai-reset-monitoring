/* 公告与帖子共用安全渲染和翻译操作，避免主公告与列表出现行为差异。 */

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties } from "react";
import { AnimatePresence, motion } from "motion/react";
import { useTranslation } from "react-i18next";
import { ApiError, j } from "../../api/client";
import type { EventFilter, EventPhase, Tweet } from "../../api/types";
import { useTime } from "../../context/TimeContext";
import { useAuth } from "../../context/AuthContext";
import { useToast } from "../../context/ToastContext";
import { AccountAvatar } from "../../components/AccountAvatar";
import { SVG_LANG, SVG_LINK } from "../../components/icons";
import { TipBubble } from "../../components/TipBubble";
import { useTipPos } from "../../hooks/useTipPos";
import { useLang } from "../../i18n/useLang";
import { fmtLocal, fmtUTC, ago as agoText, hl, localOffsetLabel, safeUrl } from "../../utils/format";

/* 译文缓存（模块级）：60s 整表重绘不丢已取译文 */
interface Trans {
  loading: boolean;
  text?: string;
  provider?: string;
  ai?: boolean;
  same?: boolean;
  error?: boolean;
}
const transCache = new Map<string, Trans>();
const transListeners = new Set<() => void>();
function subscribeTranslation(listener: () => void) {
  transListeners.add(listener);
  return () => { transListeners.delete(listener); };
}
function setTranslation(key: string, value: Trans) {
  transCache.set(key, value);
  // 主公告与列表可能展示同一帖子，所有副本共享请求结果，但各自保留展开状态。
  transListeners.forEach((listener) => listener());
}

/* 目标语言判断：zh 目标时文本已含中文视为同语；en 目标时纯 Latin-1（含标点/换行）视为同语 */
function looksLike(text: string, lang: "zh" | "en"): boolean {
  if (lang === "zh") return /[\u4e00-\u9fff]/.test(text);
  return !text.split("").some((c) => c.charCodeAt(0) > 0xff);
}

/* 正文与翻译操作共用：日历详情和帖子列表读取同一译文缓存与登录保护。 */
export function PostContent({ tw }: { tw: Pick<Tweet, "id" | "text" | "url" | "matched_terms"> }) {
  const { t } = useTranslation();
  const lang = useLang();
  const auth = useAuth();
  const { toast } = useToast();
  const [errHint, setErrHint] = useState("");
  const [openLang, setOpenLang] = useState<string | null>(null);
  const open = openLang === lang;
  // 缓存区分目标语言：切换界面语言后不能沿用另一种语言的译文。
  const cacheKey = `${lang}:${tw.id}`;
  const tr = useSyncExternalStore(subscribeTranslation, () => transCache.get(cacheKey));
  const canTrans = !looksLike(tw.text, lang);

  async function toggleTranslate() {
    if (open) {
      setOpenLang(null);
      return;
    }
    setOpenLang(lang);
    const cur = transCache.get(cacheKey);
    if (cur?.text || cur?.same || cur?.loading) return;
    setTranslation(cacheKey, { loading: true });
    const to = lang === "zh" ? "zh" : "en";
    try {
      // 与立即检查一致：401 时 guard 引导登录，登录成功自动重试。
      const data = await auth.guard(() =>
        j<{ text?: string; provider?: string; ai?: boolean; same?: boolean }>(
          `/api/translate?id=${encodeURIComponent(tw.id)}&to=${to}`,
        ),
      );
      setTranslation(cacheKey, { loading: false, text: data.text, provider: data.provider, ai: data.ai, same: data.same });
    } catch (e) {
      const authFail = e instanceof ApiError && e.auth;
      if (authFail) {
        setTranslation(cacheKey, { loading: false });
        setOpenLang(null);
        toast(t("toastNeedLogin"), false);
      } else {
        setTranslation(cacheKey, { loading: false, error: true });
        setErrHint(t("trFail"));
      }
    }
  }

  return (
    <div className="post-content">
      <p className="entry-text" dangerouslySetInnerHTML={{ __html: hl(tw.text, tw.matched_terms) }} />
      <AnimatePresence initial={false}>
        {open && tr && (
          <motion.div
            key="tr"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
            style={{ overflow: "hidden" }}
          >
            <div className="entry-tr">
              {tr.loading && <span className="tr-meta">{t("translating")}</span>}
              {!tr.loading && tr.same && <span className="tr-meta">{t("trSame")}</span>}
              {!tr.loading && tr.error && <span className="tr-meta">{errHint || t("trFail")}</span>}
              {!tr.loading && tr.text && (
                <>
                  <div className="tr-heading">
                    <span>{t("translatedText")}</span>
                    <span className="tr-meta">{tr.ai ? t("trTagAi", { p: tr.provider ?? "" }) : t("trTag", { p: tr.provider ?? "" })}</span>
                  </div>
                  <p className="tr-text">{tr.text}</p>
                </>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      <div className="entry-footer">
        <div className="entry-links">
          <a className="entry-link" href={safeUrl(tw.url)} target="_blank" rel="noopener">
            {t("viewOnX")} <span dangerouslySetInnerHTML={{ __html: SVG_LINK }} />
          </a>
          {canTrans && (
            <button
              className="entry-act"
              type="button"
              aria-expanded={open}
              disabled={open && tr?.loading}
              onClick={() => void toggleTranslate()}
            >
              <span dangerouslySetInnerHTML={{ __html: SVG_LANG }} />
              <span className="act-label">{open && tr?.loading ? t("translating") : open ? t("hideTrans") : t("translate")}</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function phaseBadgeClass(phase: EventPhase): string {
  if (phase === "completed") return "badge-done";
  if (phase === "scheduled") return "badge-pending";
  return "badge-unknown";
}

export function TweetCard({ tw, mirror, onJumpToDate, staggerIndex }: {
  tw: Tweet;
  isNew?: boolean;
  freshIdx?: number;
  mirror?: string | null;
  featured?: boolean;
  onJumpToDate?: (dateKey: string) => void;
  staggerIndex?: number;
}) {
  const { t } = useTranslation();
  const lang = useLang();
  const time = useTime();
  const timeTip = useTipPos();
  const hasBadges = Boolean(
    (tw.matched && (tw.phase || tw.kind)) || tw.ai_verdict === "miss" || tw.is_reply || tw.notified,
  );
  const parsedDate = new Date(tw.created_at);
  const dateKey = Number.isFinite(parsedDate.getTime()) ? time.dayKey(parsedDate) : "";
  const stampText = time.stamp(tw.created_at).slice(0, 16);
  const timeOnly = stampText.length >= 16 ? stampText.slice(11, 16) : stampText;
  const staggerStyle =
    staggerIndex != null ? ({ "--stagger": Math.min(staggerIndex, 4) } as CSSProperties) : undefined;

  return (
    <article
      className={
        "post-card tentry" +
        (tw.matched ? " hit" : "") +
        (staggerIndex != null ? " is-stagger-enter" : " no-enter")
      }
      style={staggerStyle}
    >
      <div className="post-card-head">
        <div className="post-author">
          <AccountAvatar handle={tw.account} name={tw.author_name} avatar={tw.author_avatar} mirror={mirror} size={38} />
          <div className="post-author-meta">
            <span className="tname">{tw.author_name || "@" + tw.account}</span>
            <div className="post-author-sub">
              {tw.author_name && (
                <>
                  <span className="thandle">@{tw.account}</span>
                  <span className="post-meta-sep" aria-hidden="true">·</span>
                </>
              )}
              {onJumpToDate && dateKey ? (
                <button
                  type="button"
                  className="post-date post-date-btn"
                  title={t("jumpDateHint")}
                  aria-label={`${stampText} · ${t("jumpDateHint")}`}
                  {...timeTip.bind}
                  onClick={() => onJumpToDate(dateKey)}
                >
                  <time dateTime={tw.created_at}>{timeOnly}</time>
                </button>
              ) : (
                <time className="post-date" dateTime={tw.created_at} {...timeTip.bind}>{timeOnly}</time>
              )}
            </div>
          </div>
        </div>
        {hasBadges && (
          <div className="post-badges">
            {tw.matched && tw.phase && (
              <span className={`post-badge ${phaseBadgeClass(tw.phase)}`} title={t("eventPhaseHint_" + tw.phase)}>
                {t("eventPhase_" + tw.phase)}
              </span>
            )}
            {tw.matched && tw.kind && (
              <span className="post-badge badge-kind">{t("eventKind_" + tw.kind)}</span>
            )}
            {tw.ai_verdict === "miss" && (
              <span className="post-badge badge-ai-miss" title={t("aiMissTip", { reason: tw.ai_reason || "" })}>
                {t("aiMissPill")}
              </span>
            )}
            {tw.is_reply && <span className="post-badge badge-reply">{t("replyPill")}</span>}
            {tw.notified && <span className="post-badge badge-pushed">{t("pushed")}</span>}
          </div>
        )}
      </div>
      <TipBubble pos={timeTip.pos}>
        <div>{agoText(tw.created_at, lang)}</div>
        <div>UTC+0 {fmtUTC(tw.created_at)}</div>
        <div>{localOffsetLabel(tw.created_at)} {fmtLocal(tw.created_at)}</div>
      </TipBubble>
      <PostContent tw={tw} />
    </article>
  );
}

const PAGE_SIZE = 10;
const DATE_PAGE_SIZE = 100;
const MAX_DATE_PAGES = 25;
const DATE_KEY_RE = /^\d{4}-\d{2}-\d{2}$/;

/* 按所选时区归日后的日期分组标题：当年省略年份，当天附「今天 · 」前缀。 */
function formatTimelineDayLabel(dayKey: string, todayKey: string, locale: string, todayLabel: string): string {
  if (!DATE_KEY_RE.test(dayKey)) return "";
  const [yearRaw, monthRaw, dayRaw] = dayKey.split("-");
  const year = Number(yearRaw);
  const month = Number(monthRaw);
  const day = Number(dayRaw);
  if (!Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(day)) return dayKey;
  const utcDate = new Date(Date.UTC(year, month - 1, day, 12));
  const sameYear = dayKey.slice(0, 4) === todayKey.slice(0, 4);
  const monthStyle = locale.startsWith("zh") ? "long" : "short";
  const formatted = new Intl.DateTimeFormat(locale, {
    timeZone: "UTC",
    ...(sameYear ? {} : { year: "numeric" }),
    month: monthStyle,
    day: "numeric",
  }).format(utcDate);
  return dayKey === todayKey ? `${todayLabel} · ${formatted}` : formatted;
}

function mergeTweets(...pages: Tweet[][]): Tweet[] {
  const unique = new Map<string, Tweet>();
  // 新页优先，避免旧缓存覆盖刷新后的命中与推送状态。
  pages.forEach((page) => page.forEach((tweet) => { if (!unique.has(tweet.id)) unique.set(tweet.id, tweet); }));
  return [...unique.values()].sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
}

async function paginateEndpointForDate(
  endpoint: "hits" | "tweets",
  targetDate: string,
  stopBeforeMs: number,
  dayKeyFn: (date: Date) => string,
  signal: AbortSignal,
  options: { windowHours?: number; filter?: EventFilter },
): Promise<Tweet[]> {
  const matched: Tweet[] = [];
  let before: string | undefined;
  for (let pageIdx = 0; pageIdx < MAX_DATE_PAGES; pageIdx += 1) {
    const query = new URLSearchParams({ limit: String(DATE_PAGE_SIZE) });
    if (before) query.set("before", before);
    if (endpoint === "tweets" && options.windowHours != null) {
      query.set("hours", String(options.windowHours));
    }
    if (options.filter?.kind) query.set("kind", options.filter.kind);
    if (options.filter?.phase) query.set("phase", options.filter.phase);
    if (options.filter?.account) query.set("account", options.filter.account);

    const page = await j<Tweet[]>(`/api/${endpoint}?${query}`, { signal });
    for (const tw of page) {
      const parsed = new Date(tw.created_at);
      if (Number.isFinite(parsed.getTime()) && dayKeyFn(parsed) === targetDate) {
        matched.push(tw);
      }
    }
    const last = page.at(-1);
    if (!last || page.length < DATE_PAGE_SIZE || last.id === before) break;
    const lastMs = Date.parse(last.created_at);
    // 保留 24h UTC 缓冲以覆盖任意本地时区偏移，越过边界即停止翻页。
    if (Number.isFinite(lastMs) && lastMs < stopBeforeMs) break;
    before = last.id;
  }
  return matched;
}

export interface FeedProps {
  initialLoading?: boolean;
  initialFailed?: boolean;
  onRetry?: () => void;
  tweets: Tweet[];
  mirror?: string | null;
  history?: boolean;
  windowHours?: number;
  featuredId?: string;
  filter?: EventFilter;
  selectedDate?: string | null;
  onClearDate?: () => void;
  onJumpToDate?: (dateKey: string) => void;
}

export function Feed({
  tweets,
  mirror,
  history = false,
  windowHours = 24,
  initialLoading = false,
  initialFailed = false,
  onRetry,
  filter,
  selectedDate = null,
  onClearDate,
  onJumpToDate,
}: FeedProps) {
  const { t } = useTranslation();
  const time = useTime();
  const validDate = selectedDate && DATE_KEY_RE.test(selectedDate) ? selectedDate : null;

  const [items, setItems] = useState(() => tweets.slice(0, PAGE_SIZE));
  const [hasMore, setHasMore] = useState(tweets.length >= PAGE_SIZE);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(Date.now);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const loadedOlder = useRef(false);
  const requestRef = useRef<AbortController | null>(null);
  const previousWindow = useRef(windowHours);

  const [dateRetry, setDateRetry] = useState(0);
  const filterKind = filter?.kind || "";
  const filterPhase = filter?.phase || "";
  const filterAccount = filter?.account || "";
  const dateRequestKey = validDate
    ? `${validDate}|${history ? "hits" : "all"}|${windowHours}|${time.mode}|${filterKind}|${filterPhase}|${filterAccount}|${dateRetry}`
    : "";
  const [dateState, setDateState] = useState<{ key: string; items: Tweet[] | null; failed: boolean }>({
    key: "",
    items: null,
    failed: false,
  });

  useEffect(() => {
    const changedWindow = previousWindow.current !== windowHours;
    previousWindow.current = windowHours;
    if (changedWindow) {
      requestRef.current?.abort();
      requestRef.current = null;
      loadedOlder.current = false;
      setLoading(false);
      setFailed(false);
    }
    const head = tweets.slice(0, PAGE_SIZE);
    setItems((old) => loadedOlder.current ? mergeTweets(head, old) : head);
    if (!loadedOlder.current) setHasMore(head.length === PAGE_SIZE);
  }, [tweets, windowHours]);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60000);
    return () => { clearInterval(timer); requestRef.current?.abort(); };
  }, []);

  // 按日定位：翻页拉取目标日期的全部匹配帖子，避免历史日期（如数月前）被首页分页或 24h 窗口截断。
  useEffect(() => {
    if (!validDate || !dateRequestKey) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
    const dayUtcMs = Date.parse(`${validDate}T00:00:00Z`);
    const stopBeforeMs = dayUtcMs - 86_400_000;
    const activeFilter: EventFilter = {
      kind: filterKind as EventFilter["kind"],
      phase: filterPhase as EventFilter["phase"],
      account: filterAccount,
    };

    void (async () => {
      try {
        let rows: Tweet[];
        if (history) {
          rows = await paginateEndpointForDate("hits", validDate, stopBeforeMs, time.dayKey, signal, {
            filter: activeFilter,
          });
        } else {
          const windowStartMs = Date.now() - windowHours * 3600e3;
          const dayMaxEndMs = dayUtcMs + 2 * 86_400_000;
          const tasks: Promise<Tweet[]>[] = [];
          if (dayMaxEndMs >= windowStartMs) {
            tasks.push(
              paginateEndpointForDate("tweets", validDate, stopBeforeMs, time.dayKey, signal, {
                windowHours,
                filter: activeFilter,
              }),
            );
          }
          if (stopBeforeMs < windowStartMs) {
            // 超出滚动窗口的历史日期直接补查 /api/hits，确保从日历或热力图跳转任何历史日都能看到完整记录。
            tasks.push(
              paginateEndpointForDate("hits", validDate, stopBeforeMs, time.dayKey, signal, {
                filter: activeFilter,
              }),
            );
          }
          const batches = await Promise.all(tasks);
          rows = mergeTweets(...batches);
        }
        if (!controller.signal.aborted) {
          setDateState({ key: dateRequestKey, items: rows, failed: false });
        }
      } catch {
        if (!controller.signal.aborted) {
          setDateState({ key: dateRequestKey, items: null, failed: true });
        }
      }
    })();

    return () => controller.abort();
  }, [validDate, dateRequestKey, history, windowHours, time.dayKey, filterKind, filterPhase, filterAccount]);

  // 时间窗口缩小（例如退出登录）时立即隐藏窗口外缓存，避免旧页继续展示。
  const cutoff = now - windowHours * 3600e3;
  const visibleTweets = useMemo(
    () => (history ? items : items.filter((tweet) => Date.parse(tweet.created_at) >= cutoff)),
    [history, items, cutoff],
  );

  const dateReady = Boolean(validDate) && dateState.key === dateRequestKey;
  const isDateLoading = Boolean(validDate) && !dateReady;
  const isDateFailed = Boolean(validDate) && dateReady && dateState.failed;
  const activeTweets = useMemo(
    () => (validDate ? (dateReady && dateState.items ? dateState.items : []) : visibleTweets),
    [validDate, dateReady, dateState.items, visibleTweets],
  );
  const showSkeleton = validDate ? isDateLoading : initialLoading;
  const showError = validDate ? isDateFailed : initialFailed;

  // 仅在首次呈现或筛选/日期切换后为首批前 5 条卡片应用轻柔错峰入场，静默 60s 刷新不重复触发动画。
  const currentBatchKey = validDate ?? "default";
  const [staggerBatch, setStaggerBatch] = useState<{
    batchKey: string;
    ranks: ReadonlyMap<string, number> | null;
  }>({ batchKey: "", ranks: null });
  let activeStaggerRanks = staggerBatch.batchKey === currentBatchKey ? staggerBatch.ranks : null;
  if (!showSkeleton && activeTweets.length > 0 && staggerBatch.batchKey !== currentBatchKey) {
    const nextRanks = new Map<string, number>();
    activeTweets.slice(0, 5).forEach((tw, idx) => nextRanks.set(tw.id, idx));
    activeStaggerRanks = nextRanks;
    setStaggerBatch({ batchKey: currentBatchKey, ranks: nextRanks });
  } else if (showSkeleton && staggerBatch.batchKey === currentBatchKey && staggerBatch.ranks !== null) {
    activeStaggerRanks = null;
    setStaggerBatch({ batchKey: "", ranks: null });
  }

  const { dayKey: toDayKey, locale } = time;
  const todayKey = toDayKey(new Date(now));
  const todayLabel = t("timelineToday");
  const timelineGroups = useMemo(() => {
    const groups: { dayKey: string; label: string; tweets: Tweet[] }[] = [];
    const byDay = new Map<string, { dayKey: string; label: string; tweets: Tweet[] }>();
    for (const tw of activeTweets) {
      const parsed = new Date(tw.created_at);
      const dayKey = Number.isFinite(parsed.getTime()) ? toDayKey(parsed) : "";
      let group = byDay.get(dayKey);
      if (!group) {
        group = {
          dayKey,
          label: dayKey ? formatTimelineDayLabel(dayKey, todayKey, locale, todayLabel) : "",
          tweets: [],
        };
        byDay.set(dayKey, group);
        groups.push(group);
      }
      group.tweets.push(tw);
    }
    return groups;
  }, [activeTweets, todayKey, toDayKey, locale, todayLabel]);

  const loadMore = useCallback(async () => {
    if (validDate) return;
    const last = items[items.length - 1];
    if (!hasMore || !last || requestRef.current) return;
    const controller = new AbortController();
    requestRef.current = controller;
    setLoading(true);
    setFailed(false);
    const query = new URLSearchParams({ limit: String(PAGE_SIZE), before: last.id });
    if (!history) query.set("hours", String(windowHours));
    if (filter?.kind) query.set("kind", filter.kind);
    if (filter?.phase) query.set("phase", filter.phase);
    if (filter?.account) query.set("account", filter.account);
    try {
      const rows = await j<Tweet[]>(`/api/${history ? "hits" : "tweets"}?${query}`, { signal: controller.signal });
      if (controller.signal.aborted) return;
      loadedOlder.current = true;
      setItems((old) => mergeTweets(old, rows));
      setHasMore(rows.length === PAGE_SIZE);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (requestRef.current === controller) {
        requestRef.current = null;
        setLoading(false);
      }
    }
  }, [validDate, hasMore, history, items, windowHours, filter]);

  useEffect(() => {
    if (validDate || !hasMore || loading || failed || !sentinelRef.current) return;
    // 单主轴流随页面滚动，接近列表底部时自动续载更早帖子。
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) void loadMore();
    }, { root: null, rootMargin: "0px 0px 80px 0px" });
    observer.observe(sentinelRef.current);
    return () => observer.disconnect();
  }, [validDate, failed, hasMore, loading, loadMore]);

  const handleRetry = () => {
    if (validDate) setDateRetry((n) => n + 1);
    else onRetry?.();
  };

  return (
    <div
      className="time-wrap feed-scroll"
      role="region"
      aria-label={t(history ? "hitHistory" : "recentPosts")}
      aria-busy={showSkeleton || loading}
    >
      <AnimatePresence initial={false}>
        {validDate && (
          <motion.div
            key="date-filter-bar"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
            style={{ overflow: "hidden" }}
          >
            <div className="date-filter-bar" role="status" aria-live="polite">
              <div className="date-filter-info">
                <span className="date-filter-dot" aria-hidden="true" />
                <span className="date-filter-label">{t("dateFilterActive", { date: validDate })}</span>
              </div>
              <div className="date-filter-actions">
                {onJumpToDate && (
                  <button
                    type="button"
                    className="date-filter-btn date-filter-jump"
                    onClick={() => onJumpToDate(validDate)}
                  >
                    {t("jumpToCalendar")}
                  </button>
                )}
                {onClearDate && (
                  <button
                    type="button"
                    className="date-filter-clear"
                    onClick={onClearDate}
                  >
                    {t("dateFilterClear")}
                  </button>
                )}
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <AnimatePresence mode="wait" initial={false}>
        {showSkeleton ? (
          <motion.div
            key="feed-skeleton"
            className="timeline-list tlist"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="feed-skeleton" role="status" aria-label={t("postsLoading")}>
              <div className="timeline-group timeline-skeleton-group" aria-hidden="true">
                <div className="timeline-date-row timeline-skeleton-date">
                  <span className="timeline-node" />
                  <span className="skeleton sk-date" />
                </div>
                <div className="timeline-rail timeline-cards">
                  {[0, 1, 2].map((n) => (
                    <div className="post-card post-skeleton" key={n}>
                      <div className="post-skeleton-head">
                        <span className="skeleton sk-avatar" />
                        <div className="post-skeleton-meta">
                          <span className="skeleton sk-byline" />
                          <span className="skeleton sk-subline" />
                        </div>
                        <span className="skeleton sk-badge" />
                      </div>
                      <div className="post-skeleton-body">
                        <span className="skeleton sk-line" />
                        <span className="skeleton sk-line" />
                        <span className="skeleton sk-line short" />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </motion.div>
        ) : timelineGroups.length ? (
          <motion.div
            key={`feed-content-${currentBatchKey}`}
            className="timeline-list tlist"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
          >
            {timelineGroups.map((group) => (
              <section
                className="timeline-group"
                key={group.dayKey || "unknown"}
                aria-label={group.label || undefined}
              >
                {group.label && (
                  <div className="timeline-date-row">
                    <span className="timeline-node" aria-hidden="true" />
                    <time className="timeline-date-label" dateTime={group.dayKey}>
                      {group.label}
                    </time>
                  </div>
                )}
                <div className="timeline-rail timeline-cards">
                  {group.tweets.map((tw) => (
                    <TweetCard
                      key={tw.id}
                      tw={tw}
                      mirror={mirror}
                      onJumpToDate={onJumpToDate}
                      staggerIndex={activeStaggerRanks?.get(tw.id)}
                    />
                  ))}
                </div>
              </section>
            ))}
          </motion.div>
        ) : showError ? (
          <motion.div
            key="feed-error"
            className="timeline-list tlist"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="empty section-load-error">
              <span>{t("postsLoadFail")}</span>
              <button className="feed-more" type="button" onClick={handleRetry}>{t("postsRetry")}</button>
            </div>
          </motion.div>
        ) : validDate ? (
          <motion.div
            key={`feed-empty-date-${validDate}`}
            className="timeline-list tlist"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="empty date-filter-empty">
              <span>{t("dateFilterEmpty", { date: validDate })}</span>
              {onClearDate && (
                <div className="empty-actions">
                  <button className="feed-more" type="button" onClick={onClearDate}>
                    {t("dateFilterClear")}
                  </button>
                </div>
              )}
            </div>
          </motion.div>
        ) : (
          <motion.div
            key="feed-empty"
            className="timeline-list tlist"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="empty">{t(history ? "hitEmpty" : "feedEmpty")}</div>
          </motion.div>
        )}
      </AnimatePresence>

      {activeTweets.length > 0 && (
        <div className="feed-pagination">
          <span className="feed-page-status" role="status">{t("postsLoaded", { n: activeTweets.length })}</span>
          {!validDate && failed && <span className="feed-page-error" role="alert">{t("postsLoadFail")}</span>}
          {!validDate && hasMore ? (
            <button className="feed-more" type="button" disabled={loading} onClick={() => void loadMore()}>
              {t(loading ? "postsLoading" : failed ? "postsRetry" : "postsLoadMore")}
            </button>
          ) : (
            <span className="feed-page-end">{t("postsEnd")}</span>
          )}
          {!validDate && <div className="feed-sentinel" ref={sentinelRef} aria-hidden />}
        </div>
      )}
    </div>
  );
}
