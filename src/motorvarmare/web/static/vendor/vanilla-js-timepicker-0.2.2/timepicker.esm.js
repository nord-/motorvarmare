class EventEmitter {
    constructor() {
        this.listeners = new Map();
    }
    on(event, handler) {
        if (!this.listeners.has(event)) {
            this.listeners.set(event, new Set());
        }
        this.listeners.get(event).add(handler);
        return () => this.off(event, handler);
    }
    once(event, handler) {
        const wrapper = (detail) => {
            handler(detail);
            this.off(event, wrapper);
        };
        return this.on(event, wrapper);
    }
    off(event, handler) {
        var _a;
        (_a = this.listeners.get(event)) === null || _a === void 0 ? void 0 : _a.delete(handler);
    }
    emit(event, detail) {
        var _a;
        (_a = this.listeners.get(event)) === null || _a === void 0 ? void 0 : _a.forEach((h) => h(detail));
    }
    removeAllListeners(event) {
        if (event) {
            this.listeners.delete(event);
        }
        else {
            this.listeners.clear();
        }
    }
}

class State {
    constructor(initial) {
        this.subs = new Map();
        this.data = Object.assign({}, initial);
    }
    get(key) {
        return this.data[key];
    }
    set(key, value) {
        var _a;
        if (this.data[key] === value)
            return;
        const prev = this.data[key];
        this.data[key] = value;
        (_a = this.subs.get(key)) === null || _a === void 0 ? void 0 : _a.forEach((cb) => cb(value, prev));
    }
    patch(partial) {
        for (const key of Object.keys(partial)) {
            if (partial[key] !== undefined) {
                this.set(key, partial[key]);
            }
        }
    }
    getAll() {
        return Object.assign({}, this.data);
    }
    subscribe(key, cb) {
        if (!this.subs.has(key))
            this.subs.set(key, new Set());
        this.subs.get(key).add(cb);
        return () => { var _a; return (_a = this.subs.get(key)) === null || _a === void 0 ? void 0 : _a.delete(cb); };
    }
}

function digitsOnly(input) {
    return input.replace(/\D/g, '');
}
function validate(h, m, s) {
    if (h > 23 || m > 59 || s > 59)
        return null;
    return { h, m, s };
}
function parseRightFill(input, opts) {
    const digits = digitsOnly(input).slice(-6);
    if (!digits)
        return null;
    const width = opts.hasSeconds ? 6 : 4;
    const padded = digits.padStart(width, '0');
    const h = parseInt(padded.slice(0, 2), 10);
    const m = parseInt(padded.slice(2, 4), 10);
    const s = opts.hasSeconds ? parseInt(padded.slice(4, 6), 10) : 0;
    return validate(h, m, s);
}
function parseLeftFill(input, opts) {
    const digits = digitsOnly(input);
    if (!digits)
        return null;
    let h, m, s = 0;
    if (digits.length <= 2) {
        // 1-2 digits = hours only
        h = parseInt(digits, 10);
        m = 0;
    }
    else if (!opts.hasSeconds) {
        // 3 digits → H:MM, 4 digits → HH:MM
        const hPart = digits.length === 3 ? digits.slice(0, 1) : digits.slice(0, 2);
        const mPart = digits.length === 3 ? digits.slice(1, 3) : digits.slice(2, 4);
        h = parseInt(hPart, 10);
        m = parseInt(mPart, 10);
    }
    else {
        // With seconds: 5 digits → H:MM:SS, 6 digits → HH:MM:SS
        const hPart = digits.length <= 5 ? digits.slice(0, 1) : digits.slice(0, 2);
        const rest = digits.slice(hPart.length);
        h = parseInt(hPart, 10);
        m = parseInt(rest.slice(0, 2), 10);
        s = parseInt((rest.slice(2, 4) || '0').padEnd(2, '0'), 10);
    }
    return validate(h, m, s);
}
function parseSmart(input, opts) {
    // Smart: 1-2 digits = hours (same as left-fill), 3-4 = HHMM
    return parseLeftFill(input, opts);
}
function parseAny(input, opts, strategy = 'right-fill') {
    switch (strategy) {
        case 'right-fill': return parseRightFill(input, opts);
        case 'left-fill': return parseLeftFill(input, opts);
        case 'smart': return parseSmart(input, opts);
    }
}

function tokenize(format) {
    return {
        hasHours: /HH|hh/.test(format),
        hasMinutes: /mm/.test(format),
        hasSeconds: /ss/.test(format),
        is12h: /hh/.test(format) || /\ba\b/.test(format),
    };
}
function pad2(n) {
    return String(n).padStart(2, '0');
}
function formatTime(time, format) {
    let { h, m, s } = time;
    let result = format;
    const is12h = /hh/.test(format) || /\ba\b/.test(format);
    if (is12h) {
        const ampm = h < 12 ? 'AM' : 'PM';
        const h12 = h % 12 === 0 ? 12 : h % 12;
        result = result
            .replace('hh', pad2(h12))
            .replace(/\ba\b/, ampm);
    }
    else {
        result = result.replace('HH', pad2(h));
    }
    result = result
        .replace('mm', pad2(m))
        .replace('ss', pad2(s));
    return result;
}
function parsedToDate(time) {
    const d = new Date();
    d.setHours(time.h, time.m, time.s, 0);
    return d;
}

function on(target, event, handler, options) {
    target.addEventListener(event, handler, options);
    return () => target.removeEventListener(event, handler, options);
}
function dispatch(target, name, detail, cancelable = false) {
    const event = new CustomEvent(name, { bubbles: true, composed: true, cancelable, detail });
    return target.dispatchEvent(event);
}

async function runGuard(guard) {
    if (!guard)
        return true;
    return Boolean(await guard());
}
async function runValidate(validate, value) {
    if (!validate)
        return { ok: true };
    const result = await validate(value);
    if (result === true)
        return { ok: true };
    if (result === false)
        return { ok: false };
    return { ok: false, message: result };
}

/** Seconds since midnight — the common currency for every range comparison. */
function toSeconds(t) {
    return t.h * 3600 + t.m * 60 + t.s;
}
/**
 * Parse a `minTime`/`maxTime` boundary.
 *
 * Boundaries are deliberately parsed independently of the display `format`:
 * `"9:00"`, `"09:00"`, `"09:00:30"` and `"03:00 PM"` all mean what they say, so a
 * 12-hour picker doesn't need its boundaries written in 12-hour form.
 */
function parseBoundary(raw) {
    var _a, _b, _c;
    const m = /^\s*(\d{1,2})(?::(\d{1,2}))?(?::(\d{1,2}))?\s*(?:([ap])\.?m?\.?)?\s*$/i.exec(raw);
    if (!m)
        return null;
    let h = Number(m[1]);
    const min = Number((_a = m[2]) !== null && _a !== void 0 ? _a : 0);
    const s = Number((_b = m[3]) !== null && _b !== void 0 ? _b : 0);
    const meridiem = (_c = m[4]) === null || _c === void 0 ? void 0 : _c.toLowerCase();
    if (meridiem === 'p' && h < 12)
        h += 12; // 3 PM → 15, 12 PM stays 12
    else if (meridiem === 'a' && h === 12)
        h = 0; // 12 AM → 0 (midnight)
    if (h > 23 || min > 59 || s > 59)
        return null;
    return { h, m: min, s };
}
const DAY_START = 0;
const DAY_END = 24 * 3600 - 1;
/** Resolve the configured boundaries to a seconds-since-midnight window. */
function rangeWindow(minTime, maxTime) {
    const lo = minTime ? parseBoundary(minTime) : null;
    const hi = maxTime ? parseBoundary(maxTime) : null;
    return {
        min: lo ? toSeconds(lo) : DAY_START,
        max: hi ? toSeconds(hi) : DAY_END,
    };
}
/**
 * Grid values that are entirely outside the window.
 *
 * `span` maps a cell value to the `[from, to]` seconds it covers — an hour cell
 * covers a whole hour, so it stays clickable as long as *some* minute within it
 * is allowed. Otherwise a boundary like `09:30` would lock out 9 o'clock entirely.
 */
function disabledValues(items, span, minTime, maxTime) {
    if (!minTime && !maxTime)
        return [];
    const { min, max } = rangeWindow(minTime, maxTime);
    return items.filter((value) => {
        const [from, to] = span(value);
        return to < min || from > max;
    });
}

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (k === 'class')
            node.className = v;
        else
            node.setAttribute(k, v);
    }
    for (const child of children) {
        if (child == null)
            continue;
        node.append(typeof child === 'string' ? document.createTextNode(child) : child);
    }
    return node;
}
const SVG_ARROW_UP = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>`;
const SVG_ARROW_DOWN = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>`;

/**
 * Update a button label without replacing its Text node. Assigning
 * `textContent` swaps the node out; if that happens between mousedown and
 * mouseup (Safari blurs the input on button mousedown, which triggers
 * autofill → setValue → update()), WebKit never dispatches the click because
 * its target left the document. Mutating `data` keeps the node alive.
 */
function setText(btn, text) {
    const node = btn.firstChild;
    if ((node === null || node === void 0 ? void 0 : node.nodeType) === Node.TEXT_NODE) {
        if (node.data !== text)
            node.data = text;
    }
    else {
        btn.textContent = text;
    }
}
class PickerView {
    constructor(opts) {
        this.opts = opts;
        this.renderSeq = 0;
        this.prevCellClasses = [];
        this.root = this.build();
    }
    build() {
        const wrap = el('div', { class: 'vtp-picker', role: 'group' });
        wrap.append(this.buildColumn('hour'));
        wrap.append(el('span', { class: 'vtp-colon', 'aria-hidden': 'true' }, ':'));
        wrap.append(this.buildColumn('minute'));
        if (this.opts.hasSeconds) {
            wrap.append(el('span', { class: 'vtp-colon', 'aria-hidden': 'true' }, ':'));
            wrap.append(this.buildColumn('second'));
        }
        if (this.opts.is12h) {
            const ampm = el('div', { class: 'vtp-ampm' });
            this.amBtn = el('button', { class: 'vtp-ampm-btn', type: 'button', 'aria-label': this.opts.locale.amLabel }, this.opts.locale.amLabel);
            this.pmBtn = el('button', { class: 'vtp-ampm-btn', type: 'button', 'aria-label': this.opts.locale.pmLabel }, this.opts.locale.pmLabel);
            this.amBtn.addEventListener('click', () => { var _a, _b; return (_b = (_a = this.opts).onAmPmToggle) === null || _b === void 0 ? void 0 : _b.call(_a, 'AM'); });
            this.pmBtn.addEventListener('click', () => { var _a, _b; return (_b = (_a = this.opts).onAmPmToggle) === null || _b === void 0 ? void 0 : _b.call(_a, 'PM'); });
            ampm.append(this.amBtn, this.pmBtn);
            wrap.append(ampm);
        }
        return wrap;
    }
    buildColumn(unit) {
        var _a, _b, _c;
        const col = el('div', { class: 'vtp-column', role: 'spinbutton', 'aria-label': this.opts.locale[`${unit}sLabel`] });
        const upBtn = el('button', { class: 'vtp-arrow vtp-arrow-up', type: 'button', 'aria-label': `Increase ${unit}` });
        upBtn.innerHTML = SVG_ARROW_UP;
        const valueBtn = el('button', { class: 'vtp-time-value', type: 'button', tabindex: '0' }, '00');
        valueBtn.setAttribute('aria-label', `${unit}, click to select from list`);
        const downBtn = el('button', { class: 'vtp-arrow vtp-arrow-down', type: 'button', 'aria-label': `Decrease ${unit}` });
        downBtn.innerHTML = SVG_ARROW_DOWN;
        const step = unit === 'hour' ? this.opts.hourStep
            : unit === 'minute' ? this.opts.minuteStep
                : ((_a = this.opts.secondStep) !== null && _a !== void 0 ? _a : 1);
        const onChange = unit === 'hour' ? this.opts.onHourChange
            : unit === 'minute' ? this.opts.onMinuteChange
                : (_b = this.opts.onSecondChange) !== null && _b !== void 0 ? _b : (() => { });
        const onClick = unit === 'hour' ? this.opts.onHourClick
            : unit === 'minute' ? this.opts.onMinuteClick
                : (_c = this.opts.onSecondClick) !== null && _c !== void 0 ? _c : (() => { });
        // Pointer presses step immediately on pointerdown and auto-repeat while
        // held. The click that follows the same press must not step again, so
        // click only handles keyboard activation (Enter/Space → detail === 0).
        let repeatDelay;
        let repeatTimer;
        const stopPress = () => {
            clearTimeout(repeatDelay);
            clearInterval(repeatTimer);
            document.removeEventListener('pointerup', stopPress, true);
            document.removeEventListener('pointercancel', stopPress, true);
        };
        const startPress = (e, delta) => {
            if (e.button !== 0)
                return;
            stopPress();
            onChange(delta);
            repeatDelay = setTimeout(() => {
                repeatTimer = setInterval(() => onChange(delta), 100);
            }, 400);
            document.addEventListener('pointerup', stopPress, true);
            document.addEventListener('pointercancel', stopPress, true);
        };
        for (const [btn, delta] of [[upBtn, step], [downBtn, -step]]) {
            btn.addEventListener('pointerdown', (e) => startPress(e, delta));
            btn.addEventListener('pointerleave', stopPress);
            btn.addEventListener('click', (e) => { if (e.detail === 0)
                onChange(delta); });
        }
        valueBtn.addEventListener('click', onClick);
        if (unit === 'hour')
            this.hourVal = valueBtn;
        else if (unit === 'minute')
            this.minuteVal = valueBtn;
        else
            this.secondVal = valueBtn;
        col.append(upBtn, valueBtn, downBtn);
        return col;
    }
    update(h, m, s, ampm) {
        setText(this.hourVal, String(this.opts.is12h ? (h % 12 || 12) : h).padStart(2, '0'));
        this.hourVal.setAttribute('aria-valuenow', String(h));
        setText(this.minuteVal, String(m).padStart(2, '0'));
        this.minuteVal.setAttribute('aria-valuenow', String(m));
        if (this.secondVal) {
            setText(this.secondVal, String(s).padStart(2, '0'));
            this.secondVal.setAttribute('aria-valuenow', String(s));
        }
        if (this.amBtn && this.pmBtn && ampm) {
            this.amBtn.classList.toggle('vtp-active', ampm === 'AM');
            this.pmBtn.classList.toggle('vtp-active', ampm === 'PM');
        }
        if (this.opts.renderCell && this.opts.format) {
            this.applyRenderCell({ h, m, s }, this.opts.format);
        }
    }
    async applyRenderCell(parsed, format) {
        const seq = ++this.renderSeq;
        const timeStr = formatTime(parsed, format);
        let result;
        try {
            result = await Promise.resolve(this.opts.renderCell(timeStr));
        }
        catch (_a) {
            return;
        }
        if (this.renderSeq !== seq)
            return;
        const buttons = [this.hourVal, this.minuteVal, this.secondVal]
            .filter((b) => Boolean(b));
        // Remove classes applied by the previous render
        if (this.prevCellClasses.length) {
            buttons.forEach((btn) => btn.classList.remove(...this.prevCellClasses));
        }
        const newClasses = result.className
            ? (Array.isArray(result.className) ? result.className : [result.className]).filter(Boolean)
            : [];
        buttons.forEach((btn) => {
            if (newClasses.length)
                btn.classList.add(...newClasses);
            if (result.title !== undefined)
                btn.title = result.title;
            else
                btn.removeAttribute('title');
        });
        this.prevCellClasses = newClasses;
    }
}

class GridView {
    constructor(opts) {
        this.opts = opts;
        this.cells = [];
        this.root = this.build();
    }
    build() {
        const wrap = el('div', {});
        const header = el('div', { class: 'vtp-header' });
        const backBtn = el('button', { class: 'vtp-back-btn', type: 'button', 'aria-label': 'Back' }, '‹');
        backBtn.addEventListener('click', () => this.opts.onBack());
        const title = el('span', { class: 'vtp-title' }, this.opts.label);
        header.append(backBtn, title);
        const isHours = this.opts.label.toLowerCase().includes('hod') || this.opts.items.length === 24;
        const gridClass = isHours ? 'vtp-grid-hours' : 'vtp-grid-minutes';
        const grid = el('div', {
            class: `vtp-grid ${gridClass}`,
            role: 'grid',
            'aria-label': this.opts.label,
        });
        this.cells = this.opts.items.map((val, idx) => {
            var _a, _b, _c, _d;
            const data = (_a = this.opts.cellData) === null || _a === void 0 ? void 0 : _a[idx];
            const isDisabledByList = (_c = (_b = this.opts.disabled) === null || _b === void 0 ? void 0 : _b.includes(val)) !== null && _c !== void 0 ? _c : false;
            const isDisabledByData = (data === null || data === void 0 ? void 0 : data.clickable) === false;
            const isDisabled = isDisabledByList || isDisabledByData;
            const isSelected = val === this.opts.selected;
            const display = this.opts.pad !== false ? String(val).padStart(2, '0') : String(val);
            const cell = el('button', {
                class: 'vtp-cell',
                type: 'button',
                role: 'gridcell',
                'aria-selected': String(isSelected),
                'aria-disabled': String(isDisabled),
                'aria-label': (_d = data === null || data === void 0 ? void 0 : data.title) !== null && _d !== void 0 ? _d : display,
                tabindex: isSelected ? '0' : '-1',
            }, display);
            if (data === null || data === void 0 ? void 0 : data.title)
                cell.title = data.title;
            if (data === null || data === void 0 ? void 0 : data.className) {
                const classes = Array.isArray(data.className) ? data.className : [data.className];
                cell.classList.add(...classes);
            }
            cell.addEventListener('click', () => {
                if (!isDisabled)
                    this.opts.onSelect(val);
            });
            return cell;
        });
        // cells are direct children of grid — CSS grid layout requires this
        grid.append(...this.cells);
        wrap.append(header, grid);
        return wrap;
    }
    updateSelected(value) {
        this.cells.forEach((cell, i) => {
            const isSelected = this.opts.items[i] === value;
            cell.setAttribute('aria-selected', String(isSelected));
            cell.tabIndex = isSelected ? 0 : -1;
        });
        this.opts.selected = value;
    }
    focus() {
        var _a;
        const selected = this.cells.find((c) => c.getAttribute('aria-selected') === 'true');
        (_a = (selected !== null && selected !== void 0 ? selected : this.cells[0])) === null || _a === void 0 ? void 0 : _a.focus();
    }
}

function computePosition(anchor, dropdown, preferred = 'auto', container = document.body) {
    var _a, _b;
    const ar = anchor.getBoundingClientRect();
    const dr = dropdown.getBoundingClientRect();
    const cr = (_b = (_a = container.getBoundingClientRect) === null || _a === void 0 ? void 0 : _a.call(container)) !== null && _b !== void 0 ? _b : { top: 0, bottom: window.innerHeight};
    // Use visualViewport when available so the dropdown is positioned relative
    // to the visible area even when the virtual keyboard has resized the viewport.
    const vv = typeof window !== 'undefined' ? window.visualViewport : null;
    const viewportHeight = vv ? vv.height : window.innerHeight;
    const viewportWidth = vv ? vv.width : window.innerWidth;
    // pageLeft/pageTop give the visual viewport origin in page (document) coordinates.
    const scrollX = vv ? vv.pageLeft : window.scrollX;
    const scrollY = vv ? vv.pageTop : window.scrollY;
    const spaceBelow = Math.min(cr.bottom, viewportHeight) - ar.bottom;
    const spaceAbove = ar.top - Math.max(cr.top, 0);
    let placement = preferred === 'auto'
        ? spaceBelow >= dr.height || spaceBelow >= spaceAbove
            ? 'bottom'
            : 'top'
        : preferred;
    let top;
    let left = ar.left + scrollX;
    if (placement === 'bottom') {
        top = ar.bottom + scrollY + 4;
        if (top + dr.height > scrollY + viewportHeight) {
            placement = 'top';
        }
    }
    if (placement === 'top') {
        top = ar.top + scrollY - dr.height - 4;
        if (top < scrollY)
            top = ar.bottom + scrollY + 4;
    }
    top !== null && top !== void 0 ? top : (top = ar.bottom + scrollY + 4);
    // Prevent horizontal overflow within the visual viewport
    if (left + dr.width > scrollX + viewportWidth) {
        left = scrollX + viewportWidth - dr.width - 8;
    }
    if (left < scrollX)
        left = scrollX + 8;
    return { top, left, placement };
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
function createFocusTrap(container) {
    let enabled = false;
    function handleKeydown(e) {
        if (!enabled || e.key !== 'Tab')
            return;
        const focusables = Array.from(container.querySelectorAll(FOCUSABLE));
        if (!focusables.length)
            return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey) {
            if (document.activeElement === first) {
                e.preventDefault();
                last.focus();
            }
        }
        else {
            if (document.activeElement === last) {
                e.preventDefault();
                first.focus();
            }
        }
    }
    document.addEventListener('keydown', handleKeydown);
    return {
        activate() { enabled = true; },
        deactivate() {
            enabled = false;
            document.removeEventListener('keydown', handleKeydown);
        },
    };
}

function createLiveRegion() {
    const region = document.createElement('div');
    region.className = 'vtp-live';
    region.setAttribute('aria-live', 'polite');
    region.setAttribute('aria-atomic', 'true');
    document.body.appendChild(region);
    return {
        el: region,
        announce(msg) {
            region.textContent = '';
            requestAnimationFrame(() => { region.textContent = msg; });
        },
    };
}

const KEY_MAP = {
    ArrowUp: 'increment',
    ArrowDown: 'decrement',
    PageUp: 'increment-large',
    PageDown: 'decrement-large',
    Home: 'min',
    End: 'max',
    Escape: 'close',
    Enter: 'confirm',
    ArrowRight: 'next-col',
    ArrowLeft: 'prev-col',
};
function resolveKeyAction(e) {
    var _a;
    return (_a = KEY_MAP[e.key]) !== null && _a !== void 0 ? _a : null;
}

const en = {
    title: 'Select time',
    hoursLabel: 'Hours',
    minutesLabel: 'Minutes',
    secondsLabel: 'Seconds',
    amLabel: 'AM',
    pmLabel: 'PM',
    nowLabel: 'Now',
    clearLabel: 'Clear',
    confirmLabel: 'OK',
};

const sk = {
    title: 'Vyber čas',
    hoursLabel: 'Hodiny',
    minutesLabel: 'Minúty',
    secondsLabel: 'Sekundy',
    amLabel: 'AM',
    pmLabel: 'PM',
    nowLabel: 'Teraz',
    clearLabel: 'Vymazať',
    confirmLabel: 'OK',
};

const cs = {
    title: 'Vyberte čas',
    hoursLabel: 'Hodiny',
    minutesLabel: 'Minuty',
    secondsLabel: 'Sekundy',
    amLabel: 'AM',
    pmLabel: 'PM',
    nowLabel: 'Nyní',
    clearLabel: 'Vymazat',
    confirmLabel: 'OK',
};

const de = {
    title: 'Zeit wählen',
    hoursLabel: 'Stunden',
    minutesLabel: 'Minuten',
    secondsLabel: 'Sekunden',
    amLabel: 'AM',
    pmLabel: 'PM',
    nowLabel: 'Jetzt',
    clearLabel: 'Löschen',
    confirmLabel: 'OK',
};

const builtins = { en, sk, cs, de };
const custom = {};
function resolveLocale(locale) {
    var _a, _b;
    if (!locale)
        return en;
    if (typeof locale === 'object')
        return locale;
    return (_b = (_a = custom[locale]) !== null && _a !== void 0 ? _a : builtins[locale]) !== null && _b !== void 0 ? _b : en;
}

class Dropdown {
    constructor(anchor, opts, callbacks) {
        this.anchor = anchor;
        this.opts = opts;
        this.callbacks = callbacks;
        this.pickerFooter = null;
        this.currentView = 'picker';
        this.parsed = { h: 0, m: 0, s: 0 };
        this.ampm = 'AM';
        this.container = this.buildContainer();
        this.focusTrap = createFocusTrap(this.container);
        this.liveRegion = createLiveRegion();
        this.showPickerView();
        this.attachKeyboard();
    }
    // ─── Public ───────────────────────────────────────────────────────────────
    show(parsed) {
        var _a;
        this.parsed = Object.assign({}, parsed);
        this.ampm = parsed.h < 12 ? 'AM' : 'PM';
        const target = ((_a = this.opts.container) !== null && _a !== void 0 ? _a : document.body);
        target.appendChild(this.container);
        this.position();
        this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.ampm);
        this.focusTrap.activate();
        this.outsideClickCleanup = this.attachOutsideClick();
        this.vpCleanup = this.attachViewportResize();
    }
    hide() {
        var _a, _b;
        this.container.remove();
        this.liveRegion.el.remove();
        this.focusTrap.deactivate();
        (_a = this.outsideClickCleanup) === null || _a === void 0 ? void 0 : _a.call(this);
        (_b = this.vpCleanup) === null || _b === void 0 ? void 0 : _b.call(this);
        this.vpCleanup = undefined;
    }
    update(parsed) {
        this.parsed = Object.assign({}, parsed);
        this.ampm = parsed.h < 12 ? 'AM' : 'PM';
        if (this.currentView === 'picker') {
            this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.ampm);
        }
    }
    /**
     * Rebuild the visible dropdown from the current options (used by `setOptions`).
     * Everything — locale, format, steps, theme, footer — is baked in at build time,
     * so the cheapest correct refresh is a swap of the whole container. An open
     * hour/minute grid is dismissed in the process; the selected time is preserved.
     */
    refresh() {
        if (!this.container.isConnected)
            return;
        const previous = this.container;
        this.focusTrap.deactivate();
        this.setView('picker');
        this.container = this.buildContainer();
        previous.replaceWith(this.container);
        this.focusTrap = createFocusTrap(this.container);
        this.attachKeyboard();
        this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.ampm);
        this.position();
        this.focusTrap.activate();
    }
    // ─── Build ────────────────────────────────────────────────────────────────
    buildContainer() {
        var _a, _b, _c, _d, _e, _f, _g, _h;
        const tokens = tokenize((_a = this.opts.format) !== null && _a !== void 0 ? _a : 'HH:mm');
        const is12h = tokens.is12h;
        const locale = resolveLocale(this.opts.locale);
        const uniqueId = `vtp-${Math.random().toString(36).slice(2, 8)}`;
        const container = el('div', {
            class: 'vtp-dropdown',
            role: 'dialog',
            'aria-modal': 'false',
            'aria-label': locale.title,
            id: uniqueId,
            'data-vtp-theme': (_b = this.opts.theme) !== null && _b !== void 0 ? _b : 'auto',
            'data-animation': (_c = this.opts.animation) !== null && _c !== void 0 ? _c : 'fade',
        });
        container.style.setProperty('--vtp-z', String((_d = this.opts.zIndex) !== null && _d !== void 0 ? _d : 1000));
        this.anchor.setAttribute('aria-controls', uniqueId);
        // Header (picker mode only)
        this.pickerHeader = el('div', { class: 'vtp-header' });
        const title = el('span', { class: 'vtp-title' }, locale.title);
        this.pickerHeader.append(title);
        container.append(this.pickerHeader);
        // PickerView
        this.pickerView = new PickerView({
            locale,
            is12h,
            hasSeconds: tokens.hasSeconds,
            hourStep: (_e = this.opts.hourStep) !== null && _e !== void 0 ? _e : 1,
            minuteStep: (_f = this.opts.minuteStep) !== null && _f !== void 0 ? _f : 5,
            secondStep: (_g = this.opts.secondStep) !== null && _g !== void 0 ? _g : 1,
            onHourClick: () => this.switchView('hours'),
            onMinuteClick: () => this.switchView('minutes'),
            onSecondClick: tokens.hasSeconds ? () => this.switchView('seconds') : undefined,
            onHourChange: (delta) => this.changeUnit('hour', delta),
            onMinuteChange: (delta) => this.changeUnit('minute', delta),
            onSecondChange: tokens.hasSeconds ? (delta) => this.changeUnit('second', delta) : undefined,
            onAmPmToggle: is12h ? (ap) => this.toggleAmPm(ap) : undefined,
            renderCell: this.opts.renderCell,
            format: (_h = this.opts.format) !== null && _h !== void 0 ? _h : 'HH:mm',
        });
        container.append(this.pickerView.root);
        // Footer
        this.pickerFooter = this.buildFooter(locale);
        if (this.pickerFooter)
            container.append(this.pickerFooter);
        return container;
    }
    buildFooter(locale) {
        const showNow = this.opts.showNowButton;
        const showClear = this.opts.showClearButton;
        const showConfirm = this.opts.showConfirmButton;
        if (!showNow && !showClear && !showConfirm)
            return null;
        const footer = el('div', { class: 'vtp-footer' });
        if (showNow) {
            const nowBtn = el('button', { class: 'vtp-btn vtp-btn-now', type: 'button' }, locale.nowLabel);
            nowBtn.addEventListener('click', () => {
                const now = new Date();
                this.parsed = { h: now.getHours(), m: now.getMinutes(), s: now.getSeconds() };
                this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.parsed.h < 12 ? 'AM' : 'PM');
                if (!this.opts.showConfirmButton)
                    this.commit();
            });
            footer.append(nowBtn);
        }
        if (showClear) {
            const clearBtn = el('button', { class: 'vtp-btn vtp-btn-clear', type: 'button' }, locale.clearLabel);
            clearBtn.addEventListener('click', () => {
                this.parsed = { h: 0, m: 0, s: 0 };
                this.pickerView.update(0, 0, 0, 'AM');
                if (!this.opts.showConfirmButton) {
                    this.callbacks.onChange({ h: -1, m: -1, s: -1 }); // sentinel for clear
                    this.callbacks.onClose();
                }
            });
            footer.append(clearBtn);
        }
        if (showConfirm) {
            const confirmBtn = el('button', { class: 'vtp-btn vtp-btn-confirm', type: 'button' }, locale.confirmLabel);
            confirmBtn.addEventListener('click', () => this.commit());
            footer.append(confirmBtn);
        }
        return footer;
    }
    // ─── Views ────────────────────────────────────────────────────────────────
    showPickerView() {
        this.currentView = 'picker';
    }
    /** Set the active view and notify the picker (drives `onViewChange` / `vtp:viewchange`). */
    setView(view) {
        var _a, _b;
        if (this.currentView === view)
            return;
        this.currentView = view;
        (_b = (_a = this.callbacks).onViewChange) === null || _b === void 0 ? void 0 : _b.call(_a, view);
    }
    async switchView(view) {
        var _a, _b, _c, _d;
        this.setView(view);
        // Remove old grid if present
        const existing = this.container.querySelector('.vtp-grid-wrap');
        existing === null || existing === void 0 ? void 0 : existing.remove();
        const locale = resolveLocale(this.opts.locale);
        const tokens = tokenize((_a = this.opts.format) !== null && _a !== void 0 ? _a : 'HH:mm');
        const fmt = (_b = this.opts.format) !== null && _b !== void 0 ? _b : 'HH:mm';
        const items = view === 'hours'
            ? (tokens.is12h
                ? Array.from({ length: 12 }, (_, i) => i + 1)
                : Array.from({ length: 24 }, (_, i) => i))
            : view === 'minutes'
                ? Array.from({ length: Math.ceil(60 / ((_c = this.opts.minuteStep) !== null && _c !== void 0 ? _c : 5)) }, (_, i) => { var _a; return i * ((_a = this.opts.minuteStep) !== null && _a !== void 0 ? _a : 5); })
                : Array.from({ length: Math.ceil(60 / ((_d = this.opts.secondStep) !== null && _d !== void 0 ? _d : 1)) }, (_, i) => { var _a; return i * ((_a = this.opts.secondStep) !== null && _a !== void 0 ? _a : 1); });
        const selected = view === 'hours'
            ? (tokens.is12h ? (this.parsed.h % 12 || 12) : this.parsed.h)
            : view === 'minutes' ? this.parsed.m
                : this.parsed.s;
        const label = view === 'hours' ? locale.hoursLabel
            : view === 'minutes' ? locale.minutesLabel
                : locale.secondsLabel;
        // Hide picker chrome and show loading placeholder immediately
        this.pickerHeader.style.display = 'none';
        this.pickerView.root.style.display = 'none';
        if (this.pickerFooter)
            this.pickerFooter.style.display = 'none';
        const wrap = el('div', { class: 'vtp-grid-wrap' });
        this.container.appendChild(wrap);
        // Resolve cell data asynchronously if renderCell is provided
        let cellData;
        if (this.opts.renderCell) {
            const renderer = this.opts.renderCell;
            cellData = await Promise.all(items.map((val) => {
                const candidateParsed = view === 'hours'
                    ? { h: val, m: this.parsed.m, s: this.parsed.s }
                    : view === 'minutes'
                        ? { h: this.parsed.h, m: val, s: this.parsed.s }
                        : { h: this.parsed.h, m: this.parsed.m, s: val };
                const timeStr = formatTime(candidateParsed, fmt);
                return Promise.resolve(renderer(timeStr));
            }));
        }
        const grid = new GridView({
            locale,
            items,
            selected,
            disabled: this.outOfRangeItems(view, items, tokens.is12h),
            cellData,
            onSelect: (val) => this.onGridSelect(view, val),
            onBack: () => this.dismissGrid(),
            label,
        });
        wrap.append(grid.root);
        grid.focus();
    }
    /**
     * Grid values that `minTime`/`maxTime` rule out.
     *
     * Each cell is treated as the span of time it stands for, so a boundary of
     * `09:30` still leaves hour `09` clickable — only the minutes below `30`
     * disappear once the user drills into it.
     */
    outOfRangeItems(view, items, is12h) {
        const { minTime, maxTime } = this.opts;
        if (!minTime && !maxTime)
            return [];
        const hourOf = (val) => (is12h ? (val % 12) + (this.ampm === 'PM' ? 12 : 0) : val);
        const span = (val) => {
            if (view === 'hours') {
                const base = hourOf(val) * 3600;
                return [base, base + 3599];
            }
            if (view === 'minutes') {
                const base = this.parsed.h * 3600 + val * 60;
                return [base, base + 59];
            }
            const exact = this.parsed.h * 3600 + this.parsed.m * 60 + val;
            return [exact, exact];
        };
        return disabledValues(items, span, minTime, maxTime);
    }
    dismissGrid() {
        var _a;
        (_a = this.container.querySelector('.vtp-grid-wrap')) === null || _a === void 0 ? void 0 : _a.remove();
        this.pickerHeader.style.display = '';
        this.pickerView.root.style.display = '';
        if (this.pickerFooter)
            this.pickerFooter.style.display = '';
        this.setView('picker');
    }
    onGridSelect(view, val) {
        var _a, _b;
        if (view === 'hours') {
            const tokens = tokenize((_a = this.opts.format) !== null && _a !== void 0 ? _a : 'HH:mm');
            if (tokens.is12h) {
                // val is in 1-12 display space; convert to 0-23 internal hour
                this.parsed.h = val === 12
                    ? (this.ampm === 'AM' ? 0 : 12)
                    : (this.ampm === 'AM' ? val : val + 12);
            }
            else {
                this.parsed.h = val;
            }
        }
        else if (view === 'minutes') {
            this.parsed.m = val;
        }
        else {
            this.parsed.s = val;
        }
        this.dismissGrid();
        this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.parsed.h < 12 ? 'AM' : 'PM');
        if (!this.opts.showConfirmButton) {
            // Hours: always commit (update input) but keep dropdown open so user can pick minutes next.
            // Minutes / seconds: commit and close according to closeOnSelect.
            const shouldClose = view !== 'hours' && ((_b = this.opts.closeOnSelect) !== null && _b !== void 0 ? _b : true);
            this.commit(shouldClose);
        }
    }
    // ─── Units ────────────────────────────────────────────────────────────────
    changeUnit(unit, delta) {
        if (unit === 'hour') {
            this.parsed.h = ((this.parsed.h + delta) % 24 + 24) % 24;
        }
        else if (unit === 'minute') {
            this.parsed.m = ((this.parsed.m + delta) % 60 + 60) % 60;
        }
        else {
            this.parsed.s = ((this.parsed.s + delta) % 60 + 60) % 60;
        }
        this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.parsed.h < 12 ? 'AM' : 'PM');
        this.announce();
        if (!this.opts.showConfirmButton) {
            this.commit(false);
        }
    }
    toggleAmPm(ampm) {
        this.ampm = ampm;
        if (ampm === 'AM' && this.parsed.h >= 12)
            this.parsed.h -= 12;
        if (ampm === 'PM' && this.parsed.h < 12)
            this.parsed.h += 12;
        this.pickerView.update(this.parsed.h, this.parsed.m, this.parsed.s, this.ampm);
        if (!this.opts.showConfirmButton)
            this.commit(false);
    }
    commit(close = true) {
        var _a;
        this.callbacks.onChange(this.parsed);
        if (close && ((_a = this.opts.closeOnSelect) !== null && _a !== void 0 ? _a : true)) {
            this.callbacks.onClose();
        }
    }
    announce() {
        var _a;
        const format = (_a = this.opts.format) !== null && _a !== void 0 ? _a : 'HH:mm';
        this.liveRegion.announce(formatTime(this.parsed, format));
    }
    // ─── Position ─────────────────────────────────────────────────────────────
    position() {
        var _a;
        const result = computePosition(this.anchor, this.container, (_a = this.opts.position) !== null && _a !== void 0 ? _a : 'auto', this.opts.container);
        this.container.style.top = `${result.top}px`;
        this.container.style.left = `${result.left}px`;
        this.container.setAttribute('data-placement', result.placement);
    }
    // ─── Keyboard ─────────────────────────────────────────────────────────────
    attachKeyboard() {
        this.container.addEventListener('keydown', (e) => {
            var _a, _b, _c, _d;
            const action = resolveKeyAction(e);
            if (!action)
                return;
            switch (action) {
                case 'close':
                    e.preventDefault();
                    this.callbacks.onClose();
                    break;
                case 'confirm':
                    e.preventDefault();
                    this.commit();
                    break;
                case 'increment':
                    e.preventDefault();
                    this.changeUnit('hour', (_a = this.opts.hourStep) !== null && _a !== void 0 ? _a : 1);
                    break;
                case 'decrement':
                    e.preventDefault();
                    this.changeUnit('hour', -((_b = this.opts.hourStep) !== null && _b !== void 0 ? _b : 1));
                    break;
                case 'next-col':
                    e.preventDefault();
                    this.changeUnit('minute', (_c = this.opts.minuteStep) !== null && _c !== void 0 ? _c : 5);
                    break;
                case 'prev-col':
                    e.preventDefault();
                    this.changeUnit('minute', -((_d = this.opts.minuteStep) !== null && _d !== void 0 ? _d : 5));
                    break;
                case 'min':
                    e.preventDefault();
                    this.parsed.h = 0;
                    this.parsed.m = 0;
                    this.pickerView.update(0, 0, 0);
                    break;
                case 'max':
                    e.preventDefault();
                    this.parsed.h = 23;
                    this.parsed.m = 59;
                    this.pickerView.update(23, 59, 59);
                    break;
            }
        });
    }
    // ─── Visual viewport (mobile keyboard) ───────────────────────────────────
    attachViewportResize() {
        if (typeof window === 'undefined' || !window.visualViewport)
            return () => { };
        const vv = window.visualViewport;
        const reposition = () => this.position();
        vv.addEventListener('resize', reposition);
        vv.addEventListener('scroll', reposition);
        return () => {
            vv.removeEventListener('resize', reposition);
            vv.removeEventListener('scroll', reposition);
        };
    }
    // ─── Outside click ────────────────────────────────────────────────────────
    attachOutsideClick() {
        const handler = (e) => {
            if (!this.container.contains(e.target) && e.target !== this.anchor) {
                this.callbacks.onClose();
            }
        };
        document.addEventListener('mousedown', handler, true);
        return () => document.removeEventListener('mousedown', handler, true);
    }
}

const DEFAULTS = {
    format: 'HH:mm',
    locale: 'en',
    minTime: '',
    maxTime: '',
    hourStep: 1,
    minuteStep: 5,
    secondStep: 1,
    theme: 'auto',
    position: 'auto',
    zIndex: 1000,
    animation: 'fade',
    showClearButton: false,
    showNowButton: false,
    showConfirmButton: false,
    showToggleIcon: true,
    openOnFocus: true,
    closeOnSelect: true,
    readonlyInput: false,
    allowManualInput: true,
    parseStrategy: 'right-fill',
    autofill: true,
    emptyOk: true,
    strictMode: false,
};
class Timepicker {
    constructor(input, options = {}) {
        this.emitter = new EventEmitter();
        this.dropdown = null;
        this.cleanupFns = [];
        this.destroyed = false;
        this.pendingValue = null;
        this.addedInputMode = false;
        const el = typeof input === 'string'
            ? document.querySelector(input)
            : input;
        if (!el)
            throw new Error(`Timepicker: element not found for "${input}"`);
        this.input = el;
        this.opts = Object.assign(Object.assign(Object.assign({}, DEFAULTS), Timepicker.defaults), options);
        Timepicker.registry.set(el, this);
        this.state = new State({
            hour: 0,
            minute: 0,
            second: 0,
            isOpen: false,
            view: 'picker',
            rawValue: '',
        });
        this.init();
    }
    // ─── Init ────────────────────────────────────────────────────────────────
    init() {
        var _a;
        this.input.classList.add('vtp-input');
        this.input.setAttribute('autocomplete', 'off');
        this.input.setAttribute('autocorrect', 'off');
        this.input.setAttribute('autocapitalize', 'off');
        this.input.setAttribute('spellcheck', 'false');
        this.input.setAttribute('data-form-type', 'other'); // Dashlane / password managers
        this.input.setAttribute('data-lpignore', 'true'); // LastPass
        this.input.setAttribute('data-1p-ignore', ''); // 1Password
        this.input.setAttribute('role', 'presentation');
        this.input.setAttribute('aria-haspopup', 'dialog');
        this.input.setAttribute('aria-expanded', 'false');
        // Show a numeric keyboard on mobile when the user hasn't specified their own inputmode.
        if (!this.input.hasAttribute('inputmode')) {
            this.input.setAttribute('inputmode', 'numeric');
            this.addedInputMode = true;
        }
        const initialValue = (_a = this.opts.value) !== null && _a !== void 0 ? _a : this.opts.defaultValue;
        if (initialValue != null) {
            const strVal = initialValue instanceof Date
                ? formatTime({ h: initialValue.getHours(), m: initialValue.getMinutes(), s: initialValue.getSeconds() }, this.opts.format)
                : String(initialValue);
            this.input.value = strVal;
            const parsed = this.doParse(strVal);
            if (parsed)
                this.state.patch({ hour: parsed.h, minute: parsed.m, second: parsed.s, rawValue: strVal });
        }
        else if (this.input.value) {
            // Input was pre-filled externally (server HTML, JS before init) — sync state without touching input.value
            const parsed = this.doParse(this.input.value);
            if (parsed)
                this.state.patch({ rawValue: this.input.value, hour: parsed.h, minute: parsed.m, second: parsed.s });
        }
        if (this.opts.openOnFocus) {
            this.cleanupFns.push(on(this.input, 'focus', () => this.open()));
        }
        if (this.opts.allowManualInput) {
            this.cleanupFns.push(on(this.input, 'input', (e) => this.onRawInput(e.target.value)), on(this.input, 'blur', () => this.onBlur()), on(this.input, 'keydown', (e) => this.onInputKeydown(e)));
        }
        else {
            this.input.setAttribute('readonly', 'readonly');
        }
        // Option callbacks are NOT wired to the emitter here — every one of them is read
        // live from `this.opts` at its emit site, so `setOptions()` can add, replace or
        // remove any callback on a live instance. Registering them once would freeze the
        // set of callbacks that existed at construction time.
    }
    // ─── Public API ───────────────────────────────────────────────────────────
    async open() {
        var _a, _b, _c;
        if (this.state.get('isOpen') || this.destroyed)
            return;
        const allowed = await runGuard(this.opts.onBeforeOpen);
        if (!allowed)
            return;
        if (!dispatch(this.input, 'vtp:beforeopen', {}, true))
            return;
        this.state.set('isOpen', true);
        this.input.setAttribute('aria-expanded', 'true');
        if (this.pendingValue)
            await this.pendingValue;
        const stateRaw = this.state.get('rawValue') || this.input.value;
        const current = stateRaw
            ? (_a = this.doParse(stateRaw)) !== null && _a !== void 0 ? _a : { h: 0, m: 0, s: 0 }
            : { h: this.state.get('hour'), m: this.state.get('minute'), s: this.state.get('second') };
        this.dropdown = new Dropdown(this.input, this.opts, {
            onChange: async (parsed) => {
                if (parsed.h === -1) {
                    await this.clear();
                    return;
                }
                const formatted = formatTime(parsed, this.opts.format);
                await this.setValue(formatted);
            },
            onClose: () => this.close('select'),
            onViewChange: (view) => this.emitViewChange(view),
        });
        this.dropdown.show(current);
        (_c = (_b = this.opts).onOpen) === null || _c === void 0 ? void 0 : _c.call(_b);
        this.emitter.emit('vtp:open', { view: this.state.get('view') });
        dispatch(this.input, 'vtp:open', { view: this.state.get('view') });
    }
    async close(reason = 'api') {
        var _a, _b, _c;
        if (!this.state.get('isOpen'))
            return;
        this.state.set('isOpen', false);
        this.input.setAttribute('aria-expanded', 'false');
        (_a = this.dropdown) === null || _a === void 0 ? void 0 : _a.hide();
        this.dropdown = null;
        (_c = (_b = this.opts).onClose) === null || _c === void 0 ? void 0 : _c.call(_b, reason);
        this.emitter.emit('vtp:close', { reason });
        dispatch(this.input, 'vtp:close', { reason });
    }
    async toggle() {
        if (this.state.get('isOpen')) {
            await this.close('api');
        }
        else {
            await this.open();
        }
    }
    async setValue(value) {
        if (this.destroyed)
            return;
        const p = this._runSetValue(value);
        this.pendingValue = p;
        try {
            await p;
        }
        finally {
            if (this.pendingValue === p)
                this.pendingValue = null;
        }
    }
    async _runSetValue(value) {
        var _a;
        if (value === null || value === '') {
            if (this.opts.emptyOk) {
                await this.applyValue('', null);
            }
            return;
        }
        const strVal = value instanceof Date
            ? formatTime({ h: value.getHours(), m: value.getMinutes(), s: value.getSeconds() }, this.opts.format)
            : String(value);
        const parsed = this.doParse(strVal);
        if (!parsed) {
            this.fireInvalid('INVALID_TIME', `"${strVal}" is not a valid time`, strVal);
            return;
        }
        const formatted = formatTime(parsed, this.opts.format);
        if (!this.checkRange(parsed, formatted))
            return;
        const validation = await runValidate(this.opts.validate, formatted);
        if (!validation.ok) {
            this.fireInvalid('INVALID_TIME', (_a = validation.message) !== null && _a !== void 0 ? _a : 'Validation failed', formatted);
            return;
        }
        const allowed = await runGuard(() => { var _a, _b, _c; return (_c = (_b = (_a = this.opts).onBeforeChange) === null || _b === void 0 ? void 0 : _b.call(_a, formatted, this.state.get('rawValue'))) !== null && _c !== void 0 ? _c : true; });
        if (!allowed)
            return;
        if (!dispatch(this.input, 'vtp:beforechange', { next: formatted, prev: this.state.get('rawValue') }, true))
            return;
        await this.applyValue(formatted, parsed);
    }
    async clear() {
        await this.applyValue('', null);
    }
    async setNow() {
        await this.setValue(new Date());
    }
    getValue() {
        return this.state.get('rawValue');
    }
    getDate() {
        const v = this.state.get('rawValue');
        if (!v)
            return null;
        const parsed = this.doParse(v);
        if (!parsed)
            return null;
        return parsedToDate(parsed);
    }
    isOpen() {
        return this.state.get('isOpen');
    }
    async isValid() {
        var _a;
        const v = this.state.get('rawValue');
        if (!v)
            return (_a = this.opts.emptyOk) !== null && _a !== void 0 ? _a : true;
        const parsed = this.doParse(v);
        if (!parsed)
            return false;
        const formatted = formatTime(parsed, this.opts.format);
        const result = await runValidate(this.opts.validate, formatted);
        return result.ok;
    }
    on(event, handler) {
        return this.emitter.on(event, handler);
    }
    off(event, handler) {
        this.emitter.off(event, handler);
    }
    /**
     * Merge options into the live instance.
     *
     * - Any option can be changed at runtime, including callbacks: they are read
     *   live at emit time, so passing `onX` adds it and passing `undefined` removes it.
     * - An open dropdown is rebuilt immediately, so `minTime`/`maxTime`/`locale`/
     *   `format`/steps/footer buttons take effect without closing the picker.
     *   The rebuild returns the dropdown to its main (spinner) view.
     * - Changing `minTime`/`maxTime` re-validates the current value: an out-of-range
     *   value fires `vtp:invalid` (`BELOW_MIN`/`ABOVE_MAX`) but is **not** cleared.
     *
     * Options consumed once during construction (`value`, `defaultValue`,
     * `openOnFocus`, `allowManualInput`) cannot be changed this way.
     */
    setOptions(partial) {
        var _a;
        // Mutate in place: the open Dropdown holds a reference to this very object
        // (see `open()`). Replacing it would leave the dropdown on stale options.
        Object.assign(this.opts, partial);
        if ('minTime' in partial || 'maxTime' in partial)
            this.revalidateRange();
        (_a = this.dropdown) === null || _a === void 0 ? void 0 : _a.refresh();
    }
    focus() {
        this.input.focus();
    }
    destroy() {
        if (this.destroyed)
            return;
        this.destroyed = true;
        if (this.state.get('isOpen'))
            this.close('api');
        this.cleanupFns.forEach((fn) => fn());
        this.cleanupFns = [];
        this.emitter.removeAllListeners();
        this.input.classList.remove('vtp-input');
        this.input.removeAttribute('autocomplete');
        this.input.removeAttribute('autocorrect');
        this.input.removeAttribute('autocapitalize');
        this.input.removeAttribute('spellcheck');
        this.input.removeAttribute('data-form-type');
        this.input.removeAttribute('data-lpignore');
        this.input.removeAttribute('data-1p-ignore');
        this.input.removeAttribute('role');
        this.input.removeAttribute('aria-haspopup');
        this.input.removeAttribute('aria-expanded');
        if (this.addedInputMode)
            this.input.removeAttribute('inputmode');
        Timepicker.registry.delete(this.input);
        dispatch(this.input, 'vtp:destroy', {});
    }
    // ─── Static API ───────────────────────────────────────────────────────────
    static setDefaults(partial) {
        Timepicker.defaults = Object.assign(Object.assign({}, Timepicker.defaults), partial);
    }
    static autoInit(selector = '[data-timepicker]') {
        return Array.from(document.querySelectorAll(selector)).map((el) => { var _a; return new Timepicker(el, JSON.parse((_a = el.dataset.timepickerOptions) !== null && _a !== void 0 ? _a : '{}')); });
    }
    static parse(text, opts = {}) {
        const { strategy = 'right-fill', hasSeconds = false } = opts;
        const parseOpts = { hasSeconds };
        const parsed = strategy === 'left-fill' ? parseLeftFill(text, parseOpts)
            : strategy === 'smart' ? parseSmart(text, parseOpts)
                : parseRightFill(text, parseOpts);
        if (!parsed)
            return null;
        return formatTime(parsed, hasSeconds ? 'HH:mm:ss' : 'HH:mm');
    }
    static getInstance(el) {
        var _a;
        const input = typeof el === 'string'
            ? document.querySelector(el)
            : el;
        return input ? (_a = Timepicker.registry.get(input)) !== null && _a !== void 0 ? _a : null : null;
    }
    static format(date, format = 'HH:mm') {
        return formatTime({ h: date.getHours(), m: date.getMinutes(), s: date.getSeconds() }, format);
    }
    // ─── Private ──────────────────────────────────────────────────────────────
    doParse(raw) {
        var _a;
        const tokens = tokenize(this.opts.format);
        const parseOpts = { hasSeconds: tokens.hasSeconds };
        const strategy = (_a = this.opts.parseStrategy) !== null && _a !== void 0 ? _a : 'right-fill';
        const parsed = strategy === 'left-fill' ? parseLeftFill(raw, parseOpts)
            : strategy === 'smart' ? parseSmart(raw, parseOpts)
                : parseRightFill(raw, parseOpts);
        if (!parsed || !tokens.is12h)
            return parsed;
        // Apply AM/PM from the raw string when the format is 12-hour.
        // The digit-only parse returns hours in the 1-12 range; we convert to 0-23 here.
        const isPm = /pm/i.test(raw);
        const isAm = /am/i.test(raw);
        if (isPm && parsed.h < 12)
            parsed.h += 12; // 3 PM → 15, 12 PM stays 12
        else if (isAm && parsed.h === 12)
            parsed.h = 0; // 12 AM → 0 (midnight)
        return parsed;
    }
    async applyValue(formatted, parsed) {
        var _a, _b, _c, _d, _e, _f;
        const prev = this.state.get('rawValue');
        this.input.value = formatted;
        this.input.classList.remove('vtp-invalid');
        this.state.patch({
            rawValue: formatted,
            hour: (_a = parsed === null || parsed === void 0 ? void 0 : parsed.h) !== null && _a !== void 0 ? _a : 0,
            minute: (_b = parsed === null || parsed === void 0 ? void 0 : parsed.m) !== null && _b !== void 0 ? _b : 0,
            second: (_c = parsed === null || parsed === void 0 ? void 0 : parsed.s) !== null && _c !== void 0 ? _c : 0,
        });
        if (parsed)
            (_d = this.dropdown) === null || _d === void 0 ? void 0 : _d.update(parsed);
        const changeEvent = {
            value: formatted,
            date: parsed ? parsedToDate(parsed) : null,
            formatted,
            prev,
        };
        (_f = (_e = this.opts).onChange) === null || _f === void 0 ? void 0 : _f.call(_e, formatted, changeEvent);
        this.emitter.emit('vtp:change', changeEvent);
        dispatch(this.input, 'vtp:change', changeEvent);
    }
    checkRange(parsed, formatted) {
        const { minTime, maxTime } = this.opts;
        // Compare seconds since midnight, never the formatted strings: with a 12-hour
        // format `"03:00 PM" < "09:00"` is lexicographically true but wrong.
        const { min, max } = rangeWindow(minTime, maxTime);
        const secs = toSeconds(parsed);
        if (minTime && secs < min) {
            this.fireInvalid('BELOW_MIN', `${formatted} is before minTime ${minTime}`, formatted);
            return false;
        }
        if (maxTime && secs > max) {
            this.fireInvalid('ABOVE_MAX', `${formatted} is after maxTime ${maxTime}`, formatted);
            return false;
        }
        return true;
    }
    /**
     * Re-check the current value against the (just changed) minTime/maxTime.
     * Reports an out-of-range value via `vtp:invalid` but deliberately keeps it —
     * narrowing the range must not silently wipe what the user typed.
     */
    revalidateRange() {
        const raw = this.state.get('rawValue');
        if (!raw)
            return;
        const parsed = this.doParse(raw);
        if (!parsed)
            return;
        this.checkRange(parsed, formatTime(parsed, this.opts.format));
    }
    /** Single place where a view switch updates state and notifies. */
    emitViewChange(view) {
        var _a, _b;
        const prev = this.state.get('view');
        if (prev === view)
            return;
        this.state.set('view', view);
        (_b = (_a = this.opts).onViewChange) === null || _b === void 0 ? void 0 : _b.call(_a, view);
        this.emitter.emit('vtp:viewchange', { from: prev, to: view });
        dispatch(this.input, 'vtp:viewchange', { from: prev, to: view });
    }
    fireInvalid(code, message, value) {
        var _a, _b;
        const err = { code, message, value };
        (_b = (_a = this.opts).onInvalid) === null || _b === void 0 ? void 0 : _b.call(_a, err);
        this.emitter.emit('vtp:invalid', err);
        dispatch(this.input, 'vtp:invalid', err);
        this.input.classList.add('vtp-invalid');
    }
    onRawInput(raw) {
        var _a, _b;
        this.input.classList.remove('vtp-invalid');
        (_b = (_a = this.opts).onInput) === null || _b === void 0 ? void 0 : _b.call(_a, raw);
        this.emitter.emit('vtp:input', { raw });
        dispatch(this.input, 'vtp:input', { raw });
    }
    async onBlur() {
        if (!this.opts.autofill)
            return;
        const raw = this.input.value;
        if (!raw && this.opts.emptyOk)
            return;
        const parsed = this.doParse(raw);
        if (parsed) {
            await this.setValue(formatTime(parsed, this.opts.format));
        }
    }
    onInputKeydown(e) {
        if (e.key === 'Escape')
            this.close('escape');
        if (e.key === 'Enter')
            this.onBlur();
    }
}
Timepicker.defaults = {};
Timepicker.registry = new WeakMap();

export { Timepicker, formatTime, parseAny, parseLeftFill, parseRightFill, parseSmart, tokenize };
//# sourceMappingURL=timepicker.esm.js.map
