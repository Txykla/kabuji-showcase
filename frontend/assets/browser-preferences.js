(() => {
    const display = {
        theme: { key: 'kabuji_theme', values: ['dark', 'light'] },
        language: { key: 'kabuji_language', values: ['th', 'en'] },
        currency: { key: 'webull_currency', values: ['THB', 'USD'] }
    };
    const displayMemoryKey = 'kabuji_remember_display';
    const tradingViewKey = 'kabuji_tradingview_v1';

    function read(scope, key) {
        try { return globalThis[scope].getItem(key); } catch (_) { return null; }
    }

    function write(scope, key, value) {
        try {
            if (value === null) globalThis[scope].removeItem(key);
            else globalThis[scope].setItem(key, value);
            return true;
        } catch (_) {
            return false;
        }
    }

    function readDisplay(scope, { key, values }) {
        const value = read(scope, key);
        return values.includes(value) ? value : null;
    }

    function remembersDisplay() {
        // Values saved by earlier versions were selected by the user.
        return read('localStorage', displayMemoryKey) === '1' ||
            Object.values(display).some(setting => readDisplay('localStorage', setting) !== null);
    }

    function getDisplay(name) {
        return readDisplay('sessionStorage', display[name]) ?? readDisplay('localStorage', display[name]);
    }

    function setDisplay(name, value) {
        const { key } = display[name];
        if (remembersDisplay() && write('localStorage', key, value)) {
            write('sessionStorage', key, null);
        } else {
            write('sessionStorage', key, value);
        }
    }

    function setDisplayMemory(enabled, current) {
        const destination = enabled ? 'localStorage' : 'sessionStorage';
        const previous = enabled ? 'sessionStorage' : 'localStorage';
        const saved = Object.entries(display).map(([name, { key }]) => {
            const existing = getDisplay(name);
            const value = enabled || existing !== null ? current[name] ?? existing : null;
            if (value !== null && !write(destination, key, value) && enabled) return false;
            const removed = write(previous, key, null);
            return enabled || removed || read(previous, key) === null;
        });
        const stored = write('localStorage', displayMemoryKey, enabled ? '1' : null);
        return saved.every(Boolean) && (stored || !enabled && !remembersDisplay());
    }

    function tradingViewAllowed() {
        return read('localStorage', tradingViewKey) === '1';
    }

    function setTradingViewAllowed(allowed) {
        return write('localStorage', tradingViewKey, allowed ? '1' : null) ||
            (!allowed && !tradingViewAllowed());
    }

    window.KabujiPreferences = Object.freeze({
        getDisplay, setDisplay, remembersDisplay, setDisplayMemory,
        tradingViewAllowed, setTradingViewAllowed
    });
})();
