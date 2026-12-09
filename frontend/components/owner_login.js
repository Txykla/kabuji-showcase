(function () {
    'use strict';

    const t = (source, ...values) => window.KabujiUI?.t(source, ...values) ?? (values.length
        ? source.replace(/\{(\d+)\}/g, (match, index) => index < values.length ? String(values[index]) : match)
        : source);

    const SAFE_DASHBOARD_PATH_RE = /^\/dashboard(?:\/[a-zA-Z0-9._-]*)*\/?$/;
    const SAFE_QUERY_RE = /^[a-zA-Z0-9_=&%.-]{0,200}$/;
    const DEFAULT_NEXT = '/dashboard/';

    const STATUS_MESSAGES = {
        not_authorized: {
            tone: 'is-danger',
            title: "บัญชี Google นี้ไม่ได้รับอนุญาต",
            body: "เฉพาะบัญชีเจ้าของระบบที่ตั้งค่าไว้ในฝั่งเซิร์ฟเวอร์เท่านั้นที่สามารถเข้าถึงพอร์ตนี้ได้ คุณสามารถเปลี่ยนไปใช้บัญชี Google อื่น หรือล้างสถานะการเข้าสู่ระบบได้",
            allowAccountSwitch: true,
        },
        unavailable: {
            tone: 'is-warn',
            title: "บริการ Google Login ยังไม่พร้อมใช้งาน",
            body: "การตั้งค่า OIDC ของระบบไม่สมบูรณ์หรือบริการยืนยันตัวตนชั่วคราวขัดข้อง ระบบปฏิเสธการเข้าถึงแบบอัตโนมัติ (ไม่มีช่องทางเข้าดูโดยไม่ยืนยันตัวตน)",
            allowAccountSwitch: false,
        },
        invalid_state: {
            tone: 'is-warn',
            title: "เซสชันการเข้าสู่ระบบหมดอายุหรือไม่ถูกต้อง",
            body: "รหัสตรวจสอบความปลอดภัย (OIDC state) หมดอายุ ถูกใช้ซ้ำ หรือไม่ตรงกับเบราว์เซอร์นี้ กรุณากดเริ่มเข้าสู่ระบบใหม่อีกครั้ง",
            allowAccountSwitch: false,
        },
        rate_limited: {
            tone: 'is-warn',
            title: "พยายามเข้าสู่ระบบบ่อยเกินไป",
            body: "กรุณารอสักครู่ก่อนลองเข้าสู่ระบบด้วย Google ใหม่อีกครั้ง",
            allowAccountSwitch: false,
        },
        auth_failed: {
            tone: 'is-danger',
            title: "การยืนยันตัวตนกับ Google ไม่สำเร็จ",
            body: "คำขอยืนยันตัวตนถูกยกเลิกหรือตรวจสอบโทเคนไม่ผ่าน กรุณาลองใหม่อีกครั้ง",
            allowAccountSwitch: true,
        },
        expired: {
            tone: 'is-warn',
            title: "เซสชันหมดอายุแล้ว",
            body: "เซสชันการอ่านข้อมูลพอร์ตสิ้นสุดอายุหรือถูกเพิกถอนแล้ว กรุณาเข้าสู่ระบบด้วย Google ใหม่อีกครั้ง",
            allowAccountSwitch: false,
        },
        logged_out: {
            tone: 'is-ok',
            title: "ออกจากระบบเรียบร้อยแล้ว",
            body: "เซสชันการอ่านข้อมูลและสิทธิ์ทำรายการทั้งหมดถูกเพิกถอนฝั่งเซิร์ฟเวอร์แล้ว",
            allowAccountSwitch: false,
        },
    };

    function sanitizeReturnTo(rawNext) {
        if (!rawNext || typeof rawNext !== 'string') {
            return DEFAULT_NEXT;
        }
        const trimmed = rawNext.trim();
        const lowered = trimmed.toLowerCase();
        if (
            !trimmed ||
            trimmed.length > 255 ||
            /[\x00-\x1f\x7f\s\\@#<>'"`]/.test(trimmed) ||
            lowered.includes('%2f') ||
            lowered.includes('%5c') ||
            lowered.includes('%00') ||
            lowered.includes('%3c') ||
            lowered.includes('%3e') ||
            lowered.includes('%22') ||
            lowered.includes('%27') ||
            trimmed.startsWith('//')
        ) {
            return DEFAULT_NEXT;
        }

        let parsed;
        try {
            parsed = new URL(trimmed, 'http://localhost.invalid');
        } catch (_) {
            return DEFAULT_NEXT;
        }
        if (parsed.origin !== 'http://localhost.invalid' || parsed.hash) {
            return DEFAULT_NEXT;
        }

        let path = parsed.pathname || '';
        if (path.includes('..')) {
            return DEFAULT_NEXT;
        }
        if (!SAFE_DASHBOARD_PATH_RE.test(path)) {
            return DEFAULT_NEXT;
        }
        if (path === '/dashboard') {
            path = '/dashboard/';
        }
        const rawQuery = parsed.search ? parsed.search.slice(1) : '';
        if (rawQuery && !SAFE_QUERY_RE.test(rawQuery)) {
            return DEFAULT_NEXT;
        }
        return rawQuery ? `${path}?${rawQuery}` : path;
    }

    function applyTheme(theme) {
        const safe = theme === 'light' ? 'light' : 'dark';
        if (typeof document !== 'undefined' && document.documentElement) {
            document.documentElement.dataset.theme = safe;
        }
        const btn = typeof document !== 'undefined' ? document.querySelector('[data-testid="login-theme-switch"]') : null;
        if (btn) {
            btn.setAttribute('aria-checked', safe === 'light' ? 'true' : 'false');
        }
        return safe;
    }

    function initThemeToggle() {
        applyTheme(window.KabujiPreferences.getDisplay('theme'));

        const btn = document.querySelector('[data-testid="login-theme-switch"]');
        if (btn) {
            btn.addEventListener('click', function () {
                const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
                applyTheme(next);
                window.KabujiPreferences.setDisplay('theme', next);
            });
        }
    }

    function buildStartHref(safeNext, selectAccount) {
        const q = new URLSearchParams();
        q.set('next', safeNext);
        if (selectAccount) {
            q.set('prompt', 'select_account');
        }
        return '/auth/google/start?' + q.toString();
    }

    function renderStatusBanner(errorCode, loggedOutFlag) {
        const banner = document.getElementById('login-status-banner');
        const titleEl = document.getElementById('login-status-title');
        const bodyEl = document.getElementById('login-status-body');
        const switchBtn = document.getElementById('google-switch-btn');
        const clearBtn = document.getElementById('clear-auth-btn');
        if (!banner || !titleEl || !bodyEl) {
            return;
        }

        const key = errorCode && STATUS_MESSAGES[errorCode]
            ? errorCode
            : (loggedOutFlag === '1' ? 'logged_out' : '');

        if (!key) {
            banner.classList.add('hidden');
            return;
        }

        const spec = STATUS_MESSAGES[key];
        banner.className = `owner-status-banner ${spec.tone}`;
        titleEl.textContent = t(spec.title);
        bodyEl.textContent = t(spec.body);

        if (switchBtn) {
            switchBtn.classList.toggle('hidden', !spec.allowAccountSwitch);
        }
        if (clearBtn) {
            clearBtn.classList.toggle('hidden', key !== 'not_authorized' && key !== 'expired');
        }
    }

    async function loadCurrentOwnerSession(safeNext) {
        const activePanel = document.getElementById('active-session-panel');
        const activeLabel = document.getElementById('active-owner-label');
        const activeMeta = document.getElementById('active-owner-meta');
        const continueBtn = document.getElementById('continue-dashboard-btn');
        const signOutBtn = document.getElementById('owner-signout-btn');
        const loginActions = document.getElementById('login-actions-stack');

        let activeCsrf = '';

        try {
            const res = await fetch('/auth/me', {
                method: 'GET',
                credentials: 'same-origin',
                cache: 'no-store',
            });
            if (!res.ok) {
                return;
            }
            const data = await res.json();
            if (!data || !data.authenticated || !data.owner) {
                return;
            }

            activeCsrf = data.csrf_token || '';
            if (activePanel && activeLabel && activeMeta && continueBtn) {
                const name = data.owner.display_name || data.owner.email_masked || 'Owner';
                function renderActiveSession() {
                    activeLabel.textContent = t("เข้าสู่ระบบแล้วในชื่อ {0} ({1})", name, data.owner.email_masked || 'owner');
                    activeMeta.textContent = t("โหมดดูข้อมูลพอร์ตส่วนตัว · ยืนยัน Master Key ใน Dashboard ก่อนทำรายการ");
                }
                renderActiveSession();
                document.addEventListener('kabuji-language-change', renderActiveSession);
                continueBtn.setAttribute('href', safeNext);
                activePanel.classList.remove('hidden');
                if (loginActions) {
                    loginActions.classList.add('hidden');
                }
            }

            if (signOutBtn) {
                signOutBtn.addEventListener('click', async function () {
                    signOutBtn.disabled = true;
                    try {
                        await fetch('/auth/logout', {
                            method: 'POST',
                            credentials: 'same-origin',
                            headers: activeCsrf ? { 'X-CSRF-Token': activeCsrf } : {},
                        });
                    } catch (_) {}
                    window.location.assign('/login?logged_out=1');
                });
            }
        } catch (_) {
            // Keep login controls visible on network errors.
        }
    }

    function clearBrowserStorageKeys() {
        try {
            for (const key of [
                'webull_auth_token',
                'webull_auth_remember',
                'webull_last_activity',
            ]) {
                localStorage.removeItem(key);
            }
        } catch (_) {}
        try {
            for (const key of [
                'webull_auth_session',
                'webull_action_token',
                'webull_action_expires',
                'webull_last_activity',
            ]) {
                sessionStorage.removeItem(key);
            }
        } catch (_) {}
    }

    function init() {
        initThemeToggle();
        const params = new URLSearchParams(window.location.search || '');
        const safeNext = sanitizeReturnTo(params.get('next'));

        const signInBtn = document.getElementById('google-signin-btn');
        if (signInBtn) {
            signInBtn.setAttribute('href', buildStartHref(safeNext, false));
        }
        const switchBtn = document.getElementById('google-switch-btn');
        if (switchBtn) {
            switchBtn.setAttribute('href', buildStartHref(safeNext, true));
        }

        const clearBtn = document.getElementById('clear-auth-btn');
        if (clearBtn) {
            clearBtn.addEventListener('click', async function () {
                clearBrowserStorageKeys();
                try {
                    const me = await fetch('/auth/me', { credentials: 'same-origin', cache: 'no-store' });
                    if (me.ok) {
                        const info = await me.json();
                        await fetch('/auth/logout', {
                            method: 'POST',
                            credentials: 'same-origin',
                            headers: info?.csrf_token ? { 'X-CSRF-Token': info.csrf_token } : {},
                        });
                    }
                } catch (_) {}
                window.location.assign('/login?logged_out=1');
            });
        }

        const languageButton = document.querySelector('[data-testid="language-toggle"]');
        function renderLanguage() {
            if (languageButton && window.KabujiUI) {
                const next = window.KabujiUI.language === 'th' ? 'en' : 'th';
                languageButton.lang = next;
                languageButton.textContent = next === 'en' ? 'EN' : 'ไทย';
                languageButton.setAttribute('aria-label', next === 'en' ? 'Switch to English' : 'เปลี่ยนเป็นภาษาไทย');
            }
            renderStatusBanner(params.get('error') || '', params.get('logged_out') || '');
        }
        languageButton?.addEventListener('click', () => {
            if (!window.KabujiUI) return;
            window.KabujiUI.setLanguage(languageButton.lang);
            renderLanguage();
            document.dispatchEvent(new Event('kabuji-language-change'));
        });
        renderLanguage();
        loadCurrentOwnerSession(safeNext);
    }

    if (typeof window !== 'undefined' && typeof document !== 'undefined') {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', init);
        } else {
            init();
        }
    }

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {
            sanitizeReturnTo,
            buildStartHref,
            STATUS_MESSAGES,
        };
    }
})();
