/* 左侧 macOS Studio 常驻导航栏 + 移动端顶栏/抽屉；检查、主题、语言与账户菜单全量复用既有链路。 */

import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { AnimatePresence, motion } from "motion/react";
import { useTranslation } from "react-i18next";
import { SVG_REFRESH } from "./icons";
import { ApiError, j } from "../api/client";
import type { Status } from "../api/types";
import { useAuth } from "../context/AuthContext";
import { useTheme, type ThemeMode } from "../context/ThemeContext";
import { TimePreference, useTime } from "../context/TimeContext";
import { useToast } from "../context/ToastContext";
import { useLang } from "../i18n/useLang";
import { useLangMode } from "../i18n/LangModeContext";
import { ago } from "../utils/format";
import {
  NAV_CALENDAR,
  NAV_CHECK,
  NAV_CLOSE,
  NAV_FLAME,
  NAV_GLOBE,
  NAV_HOME,
  NAV_LOADER_CIRCLE,
  NAV_LOG_IN,
  NAV_LOG_OUT,
  NAV_MENU,
  NAV_MONITOR,
  NAV_MOON,
  NAV_SUN,
  NAV_USER_ROUND,
} from "./nav-icons";

export type StudioView = "feed" | "calendar" | "rhythm";

const NAV_ITEMS: readonly { id: StudioView; labelKey: string; icon: string }[] = [
  { id: "feed", labelKey: "navOverview", icon: NAV_HOME },
  { id: "calendar", labelKey: "navCalendar", icon: NAV_CALENDAR },
  { id: "rhythm", labelKey: "navRhythm", icon: NAV_FLAME },
];

const THEMES: { mode: ThemeMode; label: string; icon: string }[] = [
  { mode: "light", label: "navLight", icon: NAV_SUN },
  { mode: "dark", label: "navDark", icon: NAV_MOON },
  { mode: "system", label: "systemMode", icon: NAV_MONITOR },
];

function StaticIcon({ svg }: { svg: string }) {
  return <span className="ui-icon" aria-hidden="true" dangerouslySetInnerHTML={{ __html: svg }} />;
}

function formatSidebarResetTime(
  raw: string,
  locale: string,
  options: Intl.DateTimeFormatOptions,
  nowMs: number,
): string {
  const date = new Date(raw);
  if (!Number.isFinite(date.getTime())) return "—";
  const nowYear = new Intl.DateTimeFormat("en-US", { ...options, year: "numeric" }).format(new Date(nowMs));
  const dateYear = new Intl.DateTimeFormat("en-US", { ...options, year: "numeric" }).format(date);
  const sameYear = nowYear === dateYear;
  const parts = new Intl.DateTimeFormat("en-US", {
    ...options,
    numberingSystem: "latn",
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const part = (type: string) => parts.find((item) => item.type === type)?.value || "";
  if (locale.startsWith("zh")) {
    const prefix = sameYear ? "" : `${part("year")}年`;
    return `${prefix}${part("month")}月${part("day")}日 ${part("hour")}:${part("minute")}`;
  }
  const monthDay = new Intl.DateTimeFormat("en-US", {
    ...options,
    month: "short",
    day: "numeric",
    ...(sameYear ? {} : { year: "numeric" }),
  }).format(date);
  return `${monthDay}, ${part("hour")}:${part("minute")}`;
}

export interface NavProps {
  activeView: StudioView;
  onChangeView: (view: StudioView) => void;
  status: Status | null;
  latestCompletion: string | null;
  refreshing: boolean;
  onCheckDone: () => Promise<void>;
  tabIdPrefix?: string;
  hideNavTabs?: boolean;
}

export function Nav({
  activeView,
  onChangeView,
  status,
  latestCompletion,
  refreshing,
  onCheckDone,
  tabIdPrefix = "studio-view",
  hideNavTabs = false,
}: NavProps) {
  const { t } = useTranslation();
  const lang = useLang();
  const time = useTime();
  const { langMode, setLangMode } = useLangMode();
  const { mode: themeMode, resolved: resolvedTheme, setMode: setThemeMode } = useTheme();
  const { toast } = useToast();
  const auth = useAuth();
  const [checking, setChecking] = useState(false);
  const [updated, setUpdated] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [now, setNow] = useState(Date.now);

  // 只有键盘导航依赖焦点管理；触屏焦点可能落到 body，不能据此提前卸载待点击的选项。
  const lastPointerType = useRef("");
  const accountBox = useRef<HTMLDivElement>(null);
  const checkTrigger = useRef<HTMLButtonElement>(null);
  const restoreCheckFocus = useRef(false);
  const accountTrigger = useRef<HTMLButtonElement>(null);
  const menuTrigger = useRef<HTMLButtonElement>(null);
  const updatedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (updatedTimer.current) clearTimeout(updatedTimer.current);
  }, []);

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const record = (event: Event) => {
      const pointerType = (event as PointerEvent).pointerType;
      lastPointerType.current =
        event.type === "keydown" ? "keyboard" : pointerType || (event.type === "touchstart" ? "touch" : "");
    };
    document.addEventListener("pointerdown", record, { passive: true });
    document.addEventListener("touchstart", record, { passive: true });
    document.addEventListener("keydown", record, { passive: true });
    return () => {
      document.removeEventListener("pointerdown", record);
      document.removeEventListener("touchstart", record);
      document.removeEventListener("keydown", record);
    };
  }, []);

  useEffect(() => {
    if (!checking && restoreCheckFocus.current) {
      restoreCheckFocus.current = false;
      // 登录弹窗关闭时检查按钮仍禁用，等 React 恢复按钮后再归还焦点；触屏归还焦点会引发滚动跳位。
      if (lastPointerType.current !== "touch" && document.activeElement === document.body) {
        checkTrigger.current?.focus();
      }
    }
  }, [checking]);

  useEffect(() => {
    if (!menuOpen) return;
    if (lastPointerType.current === "keyboard") {
      accountBox.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus({ preventScroll: true });
    }
    // pointerdown 与 touchstart 双监听：不支持 PointerEvent 的老 WebView 也能点外部收口。
    const onOutside = (event: Event) => {
      // 使用事件路径，避免选项切换时 DOM 卸载被误判为点击外部。
      if (!event.composedPath().includes(accountBox.current as EventTarget)) {
        setMenuOpen(false);
      }
    };
    document.addEventListener("pointerdown", onOutside);
    document.addEventListener("touchstart", onOutside);
    return () => {
      document.removeEventListener("pointerdown", onOutside);
      document.removeEventListener("touchstart", onOutside);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (!drawerOpen) return;
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape" && !menuOpen) {
        setDrawerOpen(false);
        menuTrigger.current?.focus({ preventScroll: true });
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen, menuOpen]);

  function closeMenu(restoreFocus = true) {
    setMenuOpen(false);
    if (restoreFocus && lastPointerType.current === "keyboard") {
      accountTrigger.current?.focus({ preventScroll: true });
    }
  }

  function navigateMenu(event: KeyboardEvent<HTMLDivElement>) {
    lastPointerType.current = "keyboard";
    if (event.key === "Tab" && menuOpen) {
      closeMenu();
      return;
    }
    if (!menuOpen && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      setMenuOpen(true);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeMenu();
      return;
    }
    const target = event.target as HTMLElement;
    const menu = target.closest('[role="menu"]');
    if (!menu) return;
    const items = Array.from(menu.querySelectorAll<HTMLButtonElement>("button")).filter(
      (item) => item.closest('[role="menu"]') === menu,
    );
    const current = items.indexOf(target as HTMLButtonElement);
    const next =
      event.key === "ArrowDown"
        ? (current + 1) % items.length
        : event.key === "ArrowUp"
          ? (current - 1 + items.length) % items.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? items.length - 1
              : null;
    if (next != null) {
      event.preventDefault();
      items[next]?.focus();
    }
  }

  function handleNavKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (hideNavTabs) return;
    const idx = NAV_ITEMS.findIndex((item) => item.id === activeView);
    if (idx < 0) return;
    let nextIdx: number | null = null;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") nextIdx = (idx + 1) % NAV_ITEMS.length;
    else if (event.key === "ArrowUp" || event.key === "ArrowLeft")
      nextIdx = (idx - 1 + NAV_ITEMS.length) % NAV_ITEMS.length;
    else if (event.key === "Home") nextIdx = 0;
    else if (event.key === "End") nextIdx = NAV_ITEMS.length - 1;
    if (nextIdx == null) return;
    event.preventDefault();
    const nextView = NAV_ITEMS[nextIdx];
    onChangeView(nextView.id);
    document.getElementById(`${tabIdPrefix}-tab-${nextView.id}`)?.focus();
  }

  async function checkNow() {
    restoreCheckFocus.current = true;
    if (updatedTimer.current) clearTimeout(updatedTimer.current);
    setUpdated(false);
    setChecking(true);
    closeMenu(false);
    try {
      await auth.guard(() => j("/api/poll-now", { method: "POST" }));
      await onCheckDone();
      setUpdated(true);
      updatedTimer.current = setTimeout(() => setUpdated(false), 2000);
      toast(t("toastDone"));
    } catch (e) {
      const authFail = e instanceof ApiError && e.auth;
      toast(authFail ? t("toastNeedLogin") : t("toastCheckFail", { e: (e as Error).message }), false);
    } finally {
      setChecking(false);
    }
  }

  function selectView(view: StudioView) {
    onChangeView(view);
    setDrawerOpen(false);
  }

  const siteName = status?.site_name || "Codex Reset Monitor";
  const signedIn = auth.required && auth.loggedIn;
  const identity = signedIn ? auth.user : t(auth.required ? "navGuest" : "navPreferencesTitle");
  const checkLabel = t(checking ? "checking" : updated ? "navUpdated" : "check");
  const checkShortLabel = t(checking ? "navCheckingShort" : updated ? "navUpdated" : "navCheckShort");
  const avatar = signedIn ? (auth.user || "A").slice(0, 1).toUpperCase() : null;
  const enabledSources = status?.sources.filter((s) => s.enabled && s.configured) ?? [];
  const degraded = !!status && !status.demo && enabledSources.some((s) => s.known && !s.healthy);

  const hasLastReset =
    !!latestCompletion && Number.isFinite(Date.parse(latestCompletion)) && Date.parse(latestCompletion) <= now;
  const formattedLastReset = hasLastReset
    ? formatSidebarResetTime(latestCompletion, time.locale, time.options, now)
    : "";

  const themeOptions = THEMES.map(({ mode, label, icon }) => (
    <button
      className="nav-preference-choice"
      key={mode}
      type="button"
      role="menuitemradio"
      aria-label={t(label)}
      aria-checked={themeMode === mode}
      onClick={() => {
        setThemeMode(mode);
        closeMenu();
      }}
    >
      <span className="nav-choice-mark">{themeMode === mode && <StaticIcon svg={NAV_CHECK} />}</span>
      <span className="nav-choice-label">{t(label)}</span>
      <StaticIcon svg={icon} />
    </button>
  ));

  const languageOptions = (["zh", "en", "auto"] as const).map((mode) => (
    <button
      className="nav-preference-choice"
      key={mode}
      type="button"
      role="menuitemradio"
      aria-checked={langMode === mode}
      onClick={() => {
        setLangMode(mode);
        closeMenu();
      }}
    >
      <span className="nav-choice-mark">{langMode === mode && <StaticIcon svg={NAV_CHECK} />}</span>
      <span className="nav-choice-label">
        {t(mode === "zh" ? "langZh" : mode === "en" ? "langEn" : "langAutoMenu")}
      </span>
    </button>
  ));

  return (
    <>
      <div className={"panel-progress" + (refreshing ? " is-active" : "")} aria-hidden="true">
        <span />
      </div>

      {/* 窄屏顶部条：小视口下唤出侧边栏抽屉，同时保留快捷检查操作。 */}
      <header className="mobile-topbar">
        <button
          ref={menuTrigger}
          type="button"
          className="mobile-menu-btn"
          aria-label={t("menuToggle")}
          aria-expanded={drawerOpen}
          aria-controls="studio-sidebar"
          onClick={() => setDrawerOpen((open) => !open)}
        >
          <StaticIcon svg={drawerOpen ? NAV_CLOSE : NAV_MENU} />
        </button>

        <div className="mobile-brand">
          <span className="brand-logo" aria-hidden="true">
            <img className="brand-blossom--light" src="/assets/openai-blossom-black.svg" width={24} height={24} alt="" />
            <img className="brand-blossom--dark" src="/assets/openai-blossom-white.svg" width={24} height={24} alt="" />
          </span>
          <span className="brand-name" title={siteName}>
            {siteName}
          </span>
          {status && (
            <span
              className={"nav-status-dot" + (degraded ? " is-degraded" : " is-live")}
              title={t(degraded ? "navStatusDegraded" : "navStatusLive")}
              aria-hidden="true"
            />
          )}
        </div>

        <button
          type="button"
          className={"btn btn-primary mobile-check-btn" + (checking ? " loading" : "") + (updated ? " updated" : "")}
          aria-label={checkLabel}
          title={checkLabel}
          aria-busy={checking}
          disabled={checking}
          onClick={() => void checkNow()}
        >
          <StaticIcon svg={checking ? NAV_LOADER_CIRCLE : updated ? NAV_CHECK : SVG_REFRESH} />
          <span aria-hidden="true">{checkShortLabel}</span>
        </button>
      </header>

      <div
        className={"sidebar-backdrop" + (drawerOpen ? " is-open" : "")}
        aria-hidden="true"
        onClick={() => setDrawerOpen(false)}
      />

      <aside
        id="studio-sidebar"
        className={"studio-sidebar" + (drawerOpen ? " is-open" : "")}
        aria-label={t("panelNavigation")}
      >
        <div className="sidebar-brand">
          <span className="brand-logo" aria-hidden="true">
            <img className="brand-blossom--light" src="/assets/openai-blossom-black.svg" width={30} height={30} alt="" />
            <img className="brand-blossom--dark" src="/assets/openai-blossom-white.svg" width={30} height={30} alt="" />
          </span>
          <div className="brand-copy">
            <span className="brand-name" title={siteName}>
              {siteName}
            </span>
            <div className="sidebar-brand-meta">
              {status && (
                <span className={"nav-status-pill" + (degraded ? " is-degraded" : " is-live")} role="status">
                  <span className="nav-status-dot" aria-hidden="true" />
                  <span>{t(degraded ? "navStatusDegraded" : "navStatusLive")}</span>
                </span>
              )}
              {status?.demo && <span className="badge-demo">{t("demoLabel")}</span>}
            </div>
          </div>
          <button
            type="button"
            className="sidebar-close-btn"
            aria-label={t("loginClose")}
            onClick={() => setDrawerOpen(false)}
          >
            <StaticIcon svg={NAV_CLOSE} />
          </button>
        </div>

        <nav className="sidebar-nav-wrap" aria-label={t("viewSwitchLabel")}>
          <div
            className="sidebar-nav"
            role={hideNavTabs ? undefined : "tablist"}
            aria-orientation={hideNavTabs ? undefined : "vertical"}
            aria-label={hideNavTabs ? undefined : t("viewSwitchLabel")}
            onKeyDown={handleNavKeyDown}
          >
            {NAV_ITEMS.map((item) => {
              const active = !hideNavTabs && activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role={hideNavTabs ? undefined : "tab"}
                  id={`${tabIdPrefix}-tab-${item.id}`}
                  aria-selected={hideNavTabs ? undefined : active}
                  aria-controls={hideNavTabs ? undefined : `${tabIdPrefix}-panel-${item.id}`}
                  aria-current={active ? "page" : undefined}
                  tabIndex={hideNavTabs || active ? 0 : -1}
                  className={"sidebar-nav-item" + (active ? " is-active" : "")}
                  onClick={() => selectView(item.id)}
                >
                  <StaticIcon svg={item.icon} />
                  <span className="sidebar-nav-label">{t(item.labelKey)}</span>
                </button>
              );
            })}
          </div>
        </nav>

        <section className="sidebar-status-card" aria-label={t("monitorLastCompletion")}>
          <div className="sidebar-status-head">
            <span className="sidebar-status-label">{t("monitorLastCompletion")}</span>
          </div>
          <div className="sidebar-status-row">
            {hasLastReset && latestCompletion ? (
              <>
                <time className="sidebar-status-time" dateTime={latestCompletion}>
                  {formattedLastReset}
                </time>
                <span className="sidebar-age-pill">{ago(latestCompletion, lang)}</span>
              </>
            ) : (
              <span className="sidebar-status-empty">{t("noCompletedAnnouncement")}</span>
            )}
          </div>
          <TimePreference compact />
        </section>

        <div className="sidebar-footer">
          <button
            ref={checkTrigger}
            className={"btn btn-primary sidebar-check-btn" + (checking ? " loading" : "") + (updated ? " updated" : "")}
            type="button"
            aria-label={checkLabel}
            title={checkLabel}
            aria-busy={checking}
            disabled={checking}
            onClick={() => void checkNow()}
          >
            <StaticIcon svg={checking ? NAV_LOADER_CIRCLE : updated ? NAV_CHECK : SVG_REFRESH} />
            <span>{checkLabel}</span>
          </button>
          <span className="sr-only" role="status">
            {checking || updated ? checkLabel : ""}
          </span>

          <div className="sidebar-util-row">
            <button
              className="sidebar-util-btn"
              type="button"
              aria-label={t(resolvedTheme === "dark" ? "navLight" : "navDark")}
              title={t(resolvedTheme === "dark" ? "navLight" : "navDark")}
              onClick={() => {
                setThemeMode(resolvedTheme === "dark" ? "light" : "dark");
                closeMenu(false);
              }}
            >
              <StaticIcon svg={resolvedTheme === "dark" ? NAV_SUN : NAV_MOON} />
            </button>

            <button
              className="sidebar-util-btn sidebar-lang-btn"
              type="button"
              aria-label={t("langSwitch")}
              title={t("langSwitch")}
              onClick={() => {
                setLangMode(lang === "zh" ? "en" : "zh");
                closeMenu(false);
              }}
            >
              <StaticIcon svg={NAV_GLOBE} />
              <span>{t("langShort")}</span>
            </button>

            <div
              className="nav-account-box"
              ref={accountBox}
              onKeyDown={navigateMenu}
              onBlur={(event) => {
                // 指针交互只由外部点按收起；blur 只处理键盘 Tab 离开菜单。
                if (lastPointerType.current !== "keyboard") return;
                const next = event.relatedTarget as Node | null;
                if (next && !event.currentTarget.contains(next)) closeMenu(false);
              }}
            >
              <button
                ref={accountTrigger}
                className="sidebar-util-btn nav-avatar-trigger"
                type="button"
                aria-label={t("navAccountMenu")}
                title={t("navAccountMenu")}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-controls="nav-account-menu"
                onClick={() => setMenuOpen((open) => !open)}
              >
                <span className="nav-avatar" aria-hidden="true">
                  {avatar || <StaticIcon svg={NAV_USER_ROUND} />}
                </span>
              </button>

              <AnimatePresence>
                {menuOpen && (
                  <motion.div
                    key="nav-account-menu"
                    id="nav-account-menu"
                    className="nav-account-menu is-upward"
                    role="menu"
                    aria-label={t("navAccountMenu")}
                    initial={{ opacity: 0, scale: 0.96, y: 6 }}
                    animate={{ opacity: 1, scale: 1, y: 0 }}
                    exit={{ opacity: 0, scale: 0.96, y: 4 }}
                    transition={{ duration: 0.15, ease: [0.22, 1, 0.36, 1] }}
                    style={{ transformOrigin: "bottom right" }}
                  >
                    <div className="nav-menu-identity" role="presentation">
                      <span className="nav-avatar" aria-hidden="true">
                        {avatar || <StaticIcon svg={auth.required ? NAV_USER_ROUND : NAV_MONITOR} />}
                      </span>
                      <div>
                        <strong>{identity}</strong>
                        <span>{t(signedIn ? "navAdmin" : auth.required ? "navLoginHint" : "navDisplayPreferences")}</span>
                      </div>
                    </div>
                    <div className="nav-menu-section nav-preference-section" role="group" aria-label={t("navAppearance")}>
                      <div className="nav-preference-heading" aria-hidden="true">
                        <span>{t("navAppearance")}</span>
                      </div>
                      <div className="nav-preference-list">{themeOptions}</div>
                    </div>
                    <div className="nav-menu-section nav-preference-section" role="group" aria-label={t("navLanguage")}>
                      <div className="nav-preference-heading" aria-hidden="true">
                        <span>{t("navLanguage")}</span>
                      </div>
                      <div className="nav-preference-list">{languageOptions}</div>
                    </div>
                    {auth.required && (
                      <div className="nav-menu-section" role="presentation">
                        <button
                          className="nav-menu-row"
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            closeMenu();
                            if (signedIn) auth.logout();
                            else void auth.openLogin({ form: true });
                          }}
                        >
                          <StaticIcon svg={signedIn ? NAV_LOG_OUT : NAV_LOG_IN} />
                          <span className="nav-menu-label">{t(signedIn ? "loginLogout" : "loginBtnTip")}</span>
                        </button>
                      </div>
                    )}
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>
        </div>
      </aside>
    </>
  );
}
