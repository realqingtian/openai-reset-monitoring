/* 登录弹窗：账密表单 / 已登录态管理（退出）两个视图。
   原生 <dialog> 承担顶层模态与 Escape 关闭，配合焦点回还与遮罩点按防误关。 */

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, getStoredUser, j, saveSession } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { SVG_CLOSE } from "./icons";

function isOutsideDialog(dialog: HTMLDialogElement, x: number, y: number): boolean {
  const rect = dialog.getBoundingClientRect();
  return x < rect.left || x > rect.right || y < rect.top || y > rect.bottom;
}

export function LoginDialog({ forceForm, onClose }: { forceForm: boolean; onClose: (result: boolean) => void }) {
  const { t } = useTranslation();
  const { logout } = useAuth();
  const [mode] = useState<"login" | "state">(
    !!getStoredUser() && !!localStorage.getItem("crm-jwt") && !forceForm ? "state" : "login",
  );
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const pressedBackdrop = useRef(false);

  // 原生模态层负责焦点圈定和背景不可操作，关闭后归还到触发按钮。
  useEffect(() => {
    const dialog = dialogRef.current;
    const previousFocus = document.activeElement as HTMLElement | null;
    if (dialog && !dialog.open) dialog.showModal();
    return () => {
      dialog?.close();
      // React 先移除 dialog 再执行 effect 清理，需显式把焦点还给触发按钮。
      if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    };
  }, []);

  async function submit() {
    if (busy) return;
    if (!username.trim() || !password) {
      setErr(t("loginErrEmpty"));
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const data = await j<{ access_token: string }>("/api/login", {
        method: "POST",
        body: JSON.stringify({ username: username.trim(), password }),
      });
      saveSession(data.access_token, username.trim());
      onClose(true);
    } catch (e) {
      setErr(e instanceof ApiError && e.auth ? t("loginErr") : t("loginErrNet", { e: (e as Error).message }));
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className="auth-dialog glass-dialog"
      aria-labelledby="authTitle"
      aria-describedby="authDescription"
      onCancel={(e) => {
        e.preventDefault();
        onClose(false);
      }}
      onKeyDown={(e) => {
        if (e.key !== "Tab") return;
        const items = Array.from(
          e.currentTarget.querySelectorAll<HTMLElement>("input:not(:disabled), button:not(:disabled)"),
        ).filter((item) => item.getClientRects().length > 0);
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        }
        if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }}
      onPointerDown={(e) => {
        pressedBackdrop.current = e.target === e.currentTarget && isOutsideDialog(e.currentTarget, e.clientX, e.clientY);
      }}
      onClick={(e) => {
        // 仅在遮罩上按下并在遮罩上释放时关闭，避免拖选输入框文本滑出边界误关弹窗。
        if (pressedBackdrop.current && e.target === e.currentTarget && isOutsideDialog(e.currentTarget, e.clientX, e.clientY)) {
          onClose(false);
        }
        pressedBackdrop.current = false;
      }}
    >
      <div className="auth-dialog-head">
        <h2 id="authTitle" className="section-heading">
          {t(mode === "login" ? "loginTitle" : "accountTitle")}
        </h2>
        <button
          className="auth-close"
          type="button"
          aria-label={t("loginClose")}
          title={t("loginClose")}
          onClick={() => onClose(false)}
        >
          <span className="ui-icon" aria-hidden="true" dangerouslySetInnerHTML={{ __html: SVG_CLOSE }} />
        </button>
      </div>
      <p id="authDescription" className={`auth-desc${mode === "state" ? " auth-desc--session" : ""}`}>
        {mode === "state" && <span className="auth-session-dot" aria-hidden="true" />}
        <span>{mode === "login" ? t("loginDesc") : t("loginWho", { user: getStoredUser() || "?" })}</span>
      </p>
      {mode === "login" ? (
        <form
          className="auth-form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <div className="auth-field">
            <label className="auth-label" htmlFor="loginUser">
              {t("loginUser")}
            </label>
            <input
              id="loginUser"
              className="auth-input"
              type="text"
              placeholder={t("loginUser")}
              value={username}
              autoComplete="username"
              autoFocus
              spellCheck={false}
              aria-invalid={!!err}
              aria-describedby={err ? "loginError" : undefined}
              onChange={(e) => {
                setUsername(e.target.value);
                if (err) setErr("");
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  document.getElementById("loginPass")?.focus();
                }
              }}
            />
          </div>
          <div className="auth-field">
            <label className="auth-label" htmlFor="loginPass">
              {t("loginPass")}
            </label>
            <input
              id="loginPass"
              className="auth-input"
              type="password"
              placeholder={t("loginPass")}
              value={password}
              autoComplete="current-password"
              aria-invalid={!!err}
              aria-describedby={err ? "loginError" : undefined}
              onChange={(e) => {
                setPassword(e.target.value);
                if (err) setErr("");
              }}
            />
          </div>
          {err && (
            <div id="loginError" className="auth-err" role="alert">
              {err}
            </div>
          )}
          <div className="auth-actions">
            <button className="btn btn-ghost" type="button" onClick={() => onClose(false)}>
              {t("loginCancel")}
            </button>
            <button className="btn btn-primary" type="submit" disabled={busy}>
              {t(busy ? "loginSigningIn" : "loginSubmit")}
            </button>
          </div>
        </form>
      ) : (
        <div className="auth-actions">
          <button
            className="btn btn-ghost"
            type="button"
            onClick={() => {
              logout();
              onClose(false);
            }}
          >
            {t("loginLogout")}
          </button>
          <button className="btn btn-primary" type="button" autoFocus onClick={() => onClose(false)}>
            {t("loginClose")}
          </button>
        </div>
      )}
    </dialog>
  );
}
