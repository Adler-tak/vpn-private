/* VPN Private — Tailwind Zinc & Cyan tokens, declarative sub-tabs, and FA/EN language layer.
 * Persian is the source language of the markup; English is produced from the
 * dictionary in admin_i18n_en.json (injected as window.ADMIN_I18N_EN). */
(function () {
  'use strict';

  var lang = 'fa';
  try {
    if (localStorage.getItem('admin_lang') === 'en') lang = 'en';
  } catch (e) {}

  var root = document.documentElement;
  root.lang = lang;
  root.dir = lang === 'en' ? 'ltr' : 'rtl';

  var zinc = {
    50: '#fafafa',
    100: '#f4f4f5',
    200: '#e4e4e7',
    300: '#d4d4d8',
    400: '#a1a1aa',
    500: '#71717a',
    600: '#52525b',
    700: '#3f3f46',
    800: '#27272a',
    900: '#121215',
    950: '#09090b'
  };
  var cyan = {
    50: '#ecfeff',
    100: '#cffafe',
    200: '#a5f3fc',
    300: '#67e8f9',
    400: '#22d3ee',
    500: '#06b6d4',
    600: '#06b6d4',
    700: '#0e7490',
    800: '#155e75',
    900: '#164e63',
    950: '#083344'
  };

  if (window.tailwind) {
    window.tailwind.config = {
      theme: {
        extend: {
          colors: {
            slate: zinc,
            gray: zinc,
            zinc: zinc,
            indigo: cyan,
            purple: cyan,
            violet: cyan,
            blue: cyan,
            sky: cyan,
            cyan: cyan,
            canvas: '#09090b',
            card: '#121215',
            surface: '#18181b',
            line: '#27272a',
            muted: '#a1a1aa'
          },
          fontFamily: {
            sans: lang === 'en'
              ? ['Inter', 'Vazirmatn', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'sans-serif']
              : ['Vazirmatn', 'Inter', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'sans-serif'],
            mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'Vazirmatn', 'monospace']
          }
        }
      }
    };
  }

  function setLanguage(next) {
    if (next === lang) return;
    try {
      localStorage.setItem('admin_lang', next);
    } catch (e) {
      return;
    }
    window.location.reload();
  }
  window.setAdminLanguage = setLanguage;

  function buildSwitch(extraClass) {
    var box = document.createElement('div');
    box.className = 'lang-switch' + (extraClass ? ' ' + extraClass : '');
    box.setAttribute('data-no-i18n', '');
    box.setAttribute('dir', 'ltr');
    [['en', 'EN'], ['fa', 'فارسی']].forEach(function (item) {
      var b = document.createElement('button');
      b.type = 'button';
      b.id = 'lang-' + item[0] + (extraClass ? '-login' : '');
      b.textContent = item[1];
      b.setAttribute('aria-pressed', String(item[0] === lang));
      b.addEventListener('click', function () {
        setLanguage(item[0]);
      });
      box.appendChild(b);
    });
    return box;
  }

  var DICT = window.ADMIN_I18N_EN || {};
  var LETTER = /[ء-يپ-ی]/;
  var ANY_FA = /[؀-ۿ]/;
  var fragments = null;

  function latinDigits(s) {
    return s
      .replace(/[۰-۹]/g, function (d) { return String(d.charCodeAt(0) - 0x06f0); })
      .replace(/٬/g, ',')
      .replace(/٫/g, '.')
      .replace(/٪/g, '%')
      .replace(/،/g, ',')
      .replace(/؟/g, '?')
      .replace(/؛/g, ';');
  }

  function escapeRe(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function translate(text) {
    if (!text || !ANY_FA.test(text)) return text;
    var lead = text.match(/^\s*/)[0];
    var tail = text.match(/\s*$/)[0];
    var core = text.trim().replace(/\s+/g, ' ');
    if (Object.prototype.hasOwnProperty.call(DICT, core)) return lead + DICT[core] + tail;
    if (LETTER.test(core)) {
      if (!fragments) {
        fragments = Object.keys(DICT)
          .filter(function (k) { return k.length > 1; })
          .sort(function (a, b) { return b.length - a.length; })
          .map(function (k) {
            var before = LETTER.test(k.charAt(0)) ? '(^|[^\\u0621-\\u06cc\\u200c])' : '()';
            var after = LETTER.test(k.charAt(k.length - 1)) ? '(?![\\u0621-\\u06cc\\u200c])' : '';
            return [k, new RegExp(before + escapeRe(k) + after, 'g'), DICT[k]];
          });
      }
      for (var i = 0; i < fragments.length; i++) {
        var f = fragments[i];
        if (core.indexOf(f[0]) === -1) continue;
        core = core.replace(f[1], function (m, p) { return p + f[2]; });
        if (!LETTER.test(core)) break;
      }
    }
    return lead + latinDigits(core) + tail;
  }
  window.adminTranslate = function (s) {
    return lang === 'en' ? translate(String(s)) : s;
  };

  var ATTRS = ['placeholder', 'title', 'data-label', 'aria-label', 'alt'];
  var SKIP = 'script,style,textarea,[data-no-i18n],[contenteditable="true"]';

  function translateTextNode(node) {
    var parent = node.parentElement;
    if (!parent || !ANY_FA.test(node.nodeValue) || parent.closest(SKIP)) return;
    if (parent.tagName === 'OPTION' && !parent.hasAttribute('value')) {
      parent.setAttribute('value', parent.textContent);
    }
    var next = translate(node.nodeValue);
    if (next !== node.nodeValue) node.nodeValue = next;
  }

  function translateAttrs(el) {
    if (!el || el.nodeType !== 1 || el.closest('[data-no-i18n]')) return;
    ATTRS.forEach(function (name) {
      var v = el.getAttribute(name);
      if (v && ANY_FA.test(v)) {
        var next = translate(v);
        if (next !== v) el.setAttribute(name, next);
      }
    });
  }

  function translateTree(node) {
    if (!node) return;
    if (node.nodeType === 3) {
      translateTextNode(node);
      return;
    }
    if (node.nodeType !== 1) return;
    translateAttrs(node);
    node.querySelectorAll('*').forEach(translateAttrs);
    var walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    var list = [];
    while (walker.nextNode()) list.push(walker.currentNode);
    list.forEach(translateTextNode);
  }
  window.adminTranslateTree = translateTree;

  function startEnglish() {
    document.title = translate(document.title);
    translateTree(document.body);
    new MutationObserver(function (records) {
      records.forEach(function (r) {
        if (r.type === 'characterData') translateTextNode(r.target);
        else if (r.type === 'attributes') translateAttrs(r.target);
        else r.addedNodes.forEach(translateTree);
      });
    }).observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ATTRS
    });
  }

  if (lang === 'en') {
    ['alert', 'confirm', 'prompt'].forEach(function (name) {
      var native = window[name].bind(window);
      window[name] = function (msg, def) {
        var m = msg === undefined ? '' : translate(String(msg));
        return name === 'prompt' ? native(m, def) : native(m);
      };
    });
    [[Number.prototype, 'toLocaleString'], [Date.prototype, 'toLocaleString'], [Date.prototype, 'toLocaleDateString'], [Date.prototype, 'toLocaleTimeString']].forEach(function (pair) {
      var proto = pair[0];
      var name = pair[1];
      var native = proto[name];
      proto[name] = function (locale, options) {
        if (typeof locale === 'string' && locale.indexOf('fa') === 0) locale = 'en-US';
        return native.call(this, locale, options);
      };
    });
    if (window.CanvasRenderingContext2D) {
      ['fillText', 'measureText'].forEach(function (name) {
        var native = CanvasRenderingContext2D.prototype[name];
        CanvasRenderingContext2D.prototype[name] = function () {
          var args = Array.prototype.slice.call(arguments);
          if (typeof args[0] === 'string') args[0] = translate(args[0]);
          return native.apply(this, args);
        };
      });
    }
  }

  /* ---- Declarative Segmented Sub-Tabs ([data-subtab-group]) ---- */
  function getOwnSubTabNodes(groupEl, selector) {
    return Array.prototype.slice.call(groupEl.querySelectorAll(selector)).filter(function (el) {
      return el.closest('[data-subtab-group]') === groupEl;
    });
  }

  function showDeclarativeSubTab(groupEl, key, persist) {
    if (!groupEl) return;
    var viewName = groupEl.getAttribute('data-subtab-group') || '';
    var buttons = getOwnSubTabNodes(groupEl, '[data-subtab-btn]');
    var panes = getOwnSubTabNodes(groupEl, '[data-subtab-pane]');
    if (!buttons.length && !panes.length) return;

    var hasKey = buttons.some(function (b) { return b.getAttribute('data-subtab-btn') === key; }) ||
      panes.some(function (p) { return p.getAttribute('data-subtab-pane') === key; });
    var targetKey = hasKey
      ? key
      : (buttons[0] ? buttons[0].getAttribute('data-subtab-btn') : panes[0].getAttribute('data-subtab-pane'));

    buttons.forEach(function (btn) {
      var on = btn.getAttribute('data-subtab-btn') === targetKey;
      btn.setAttribute('aria-selected', String(on));
      btn.classList.toggle('active', on);
      btn.tabIndex = on ? 0 : -1;
    });

    panes.forEach(function (pane) {
      var on = pane.getAttribute('data-subtab-pane') === targetKey;
      pane.classList.toggle('subtab-hidden', !on);
      pane.setAttribute('aria-hidden', String(!on));
    });

    if (persist !== false && viewName) {
      try {
        sessionStorage.setItem('admin_subtab_' + viewName, targetKey);
      } catch (e) {}
    }

    try {
      groupEl.dispatchEvent(new CustomEvent('subtabchange', {
        bubbles: true,
        detail: { group: viewName, key: targetKey }
      }));
    } catch (e) {}
  }

  function initSubTabGroup(groupEl) {
    if (!groupEl) return;
    var viewName = groupEl.getAttribute('data-subtab-group') || '';
    var buttons = getOwnSubTabNodes(groupEl, '[data-subtab-btn]');
    var panes = getOwnSubTabNodes(groupEl, '[data-subtab-pane]');
    if (!buttons.length || !panes.length) return;

    var tablist = buttons[0].closest('[role="tablist"], .subtabs');
    if (tablist && !tablist.getAttribute('role')) tablist.setAttribute('role', 'tablist');

    buttons.forEach(function (btn, idx) {
      if (!btn.getAttribute('role')) btn.setAttribute('role', 'tab');
      if (btn.dataset.subtabBound === '1') return;
      btn.dataset.subtabBound = '1';
      btn.addEventListener('click', function () {
        showDeclarativeSubTab(groupEl, btn.getAttribute('data-subtab-btn'), true);
      });
      btn.addEventListener('keydown', function (e) {
        var isRtl = document.documentElement.dir === 'rtl';
        var nextIdx = -1;
        if (e.key === 'ArrowRight') nextIdx = isRtl ? idx - 1 : idx + 1;
        else if (e.key === 'ArrowLeft') nextIdx = isRtl ? idx + 1 : idx - 1;
        else if (e.key === 'Home') nextIdx = 0;
        else if (e.key === 'End') nextIdx = buttons.length - 1;
        if (nextIdx >= 0) {
          e.preventDefault();
          var target = buttons[(nextIdx + buttons.length) % buttons.length];
          target.focus();
          showDeclarativeSubTab(groupEl, target.getAttribute('data-subtab-btn'), true);
        }
      });
    });

    panes.forEach(function (pane) {
      if (!pane.getAttribute('role')) pane.setAttribute('role', 'tabpanel');
    });

    var saved = null;
    if (viewName) {
      try {
        saved = sessionStorage.getItem('admin_subtab_' + viewName);
      } catch (e) {}
    }
    showDeclarativeSubTab(groupEl, saved, false);
  }

  window.initSubTabGroup = initSubTabGroup;
  window.activateSubTab = function (viewName, key) {
    var groupEl = document.querySelector('[data-subtab-group="' + viewName + '"]');
    if (groupEl) {
      showDeclarativeSubTab(groupEl, key, true);
      return true;
    }
    var legacyBtn = document.getElementById(viewName + '-tab-' + key);
    if (legacyBtn) {
      legacyBtn.click();
      return true;
    }
    return false;
  };

  /* ---- Fallback Sub-Tabs (used only if VIEW_TABS exists and no [data-subtab-group] is present) ---- */
  var VIEW_TABS = {
    settings: {
      count: 9,
      tabs: [
        ['general', 'عمومی', [8]], ['trial', 'اکانت تست', [0]], ['health', 'مانیتورینگ سلامت', [1]],
        ['payments', 'روش‌های پرداخت', [2]], ['webpath', 'مسیر وب‌پنل', [3]], ['security', 'امنیت و ۲FA', [4]],
        ['bots', 'ربات‌ها', [5]], ['admins', 'ادمین‌های ربات', [6]], ['broadcast', 'پیام همگانی', [7]]
      ]
    },
    'telegram-bot': {
      inner: true,
      count: 6,
      tabs: [['bots', 'ربات‌ها', [2, 4]], ['proxy', 'پروکسی', [3]], ['texts', 'متون ربات', [5]]]
    },
    'flash-sale': {
      inner: true,
      count: 3,
      tabs: [['flash', 'تخفیف صاعقه‌ای', [0]], ['winback', 'بازگشت مشتری', [1]], ['downtime', 'جبران قطعی', [2]]]
    },
    'payment-gateways': {
      inner: true,
      count: 13,
      tabs: [
        ['cards', 'کارت به کارت', [3]], ['crypto', 'رمزارز', [4]], ['shaparak', 'شاپرک و زرین‌پال', [5, 6, 7]],
        ['newgw', 'درگاه‌های جدید', [11]], ['stripe', 'استرایپ', [8]], ['wallet', 'قوانین کیف پول', [9]], ['autoverify', 'تایید خودکار', [12]]
      ]
    },
    servers: {
      count: 11,
      tabs: [
        ['panels', 'پنل‌ها و همگام‌سازی', [0]], ['matrix', 'ماتریس لوکیشن‌ها', [1]], ['live-targets', 'Live Target', [9]],
        ['nodes', 'سرورها', [2, 3, 4, 5, 6, 8]], ['backups', 'پشتیبان‌ها', [7]], ['tools', 'ابزار سرور و انتقال', [10]]
      ]
    },
    subscriptions: {
      count: 4,
      tabs: [['panel', 'همه کانفیگ‌های پنل‌ها', [3]], ['managed', 'سرویس‌های سامانه', [0, 1, 2]]]
    },
    products: {
      count: 4,
      tabs: [['plans', 'پلن‌ها', [0, 1]], ['coupons', 'کدهای تخفیف', [2]], ['rate', 'نرخ دلار', [3]]]
    }
  };

  function buildSubTabsFallback(name) {
    if (document.querySelector('[data-subtab-group="' + name + '"]')) return;
    if (typeof VIEW_TABS === 'undefined' || !VIEW_TABS[name]) return;
    var conf = VIEW_TABS[name];
    var box = document.getElementById('tab-' + name + '-view');
    if (box && conf.inner) box = box.firstElementChild;
    if (!box || box.children.length !== conf.count) return;
    var panes = Array.prototype.slice.call(box.children);
    var storeKey = 'admin_subtab_' + name;
    var bar = document.createElement('div');
    bar.className = 'subtabs';
    bar.setAttribute('role', 'tablist');
    function show(key) {
      conf.tabs.forEach(function (tab, i) {
        var on = tab[0] === key;
        tab[2].forEach(function (n) { panes[n].classList.toggle('subtab-hidden', !on); });
        bar.children[i].setAttribute('aria-selected', String(on));
      });
      try { sessionStorage.setItem(storeKey, key); } catch (e) {}
    }
    conf.tabs.forEach(function (tab) {
      var b = document.createElement('button');
      b.type = 'button';
      b.id = name + '-tab-' + tab[0];
      b.className = 'subtab-btn';
      b.setAttribute('role', 'tab');
      b.textContent = tab[1];
      b.addEventListener('click', function () { show(tab[0]); });
      bar.appendChild(b);
    });
    if (box.classList.contains('grid')) {
      box.classList.add('subtab-single');
      box.parentNode.insertBefore(bar, box);
    } else {
      box.insertBefore(bar, panes[Math.min.apply(null, conf.tabs.map(function (t) { return Math.min.apply(null, t[2]); }))]);
    }
    var saved = null;
    try { saved = sessionStorage.getItem(storeKey); } catch (e) {}
    show(conf.tabs.some(function (t) { return t[0] === saved; }) ? saved : conf.tabs[0][0]);
  }

  function syncTableDataLabels(root) {
    var scope = root && root.querySelectorAll ? root : document;
    var tables = scope.querySelectorAll('table');
    tables.forEach(function (tbl) {
      var ths = tbl.querySelectorAll('thead th');
      if (!ths.length) return;
      var labels = [];
      ths.forEach(function (th) {
        labels.push((th.textContent || '').replace(/\s+/g, ' ').trim());
      });
      tbl.querySelectorAll('tbody tr').forEach(function (tr) {
        var tds = tr.querySelectorAll(':scope > td');
        if (tds.length <= 1) return;
        tds.forEach(function (td, idx) {
          if (td.hasAttribute('colspan')) return;
          var lbl = labels[idx] || '';
          if (lbl && td.getAttribute('data-label') !== lbl) {
            td.setAttribute('data-label', lbl);
          }
        });
      });
    });
  }
  window.syncTableDataLabels = syncTableDataLabels;

  var _labelTimer = null;
  function scheduleTableLabelSync() {
    if (_labelTimer) clearTimeout(_labelTimer);
    _labelTimer = setTimeout(function () { syncTableDataLabels(document); }, 60);
  }

  function applyAdminTheme(theme) {
    var t = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', t);
    try { localStorage.setItem('admin_theme', t); } catch (e) {}
    var icon = document.getElementById('theme-toggle-icon');
    if (icon) {
      icon.className = t === 'light' ? 'bi bi-moon-stars text-sm sm:text-base' : 'bi bi-sun text-sm sm:text-base';
    }
  }
  window.applyAdminTheme = applyAdminTheme;
  window.toggleAdminTheme = function () {
    var cur = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
    applyAdminTheme(cur === 'light' ? 'dark' : 'light');
  };
  try {
    applyAdminTheme(localStorage.getItem('admin_theme') || 'dark');
  } catch (e) {}

  function initAllUi() {
    document.querySelectorAll('[data-subtab-group]').forEach(initSubTabGroup);
    if (typeof VIEW_TABS !== 'undefined') {
      Object.keys(VIEW_TABS).forEach(buildSubTabsFallback);
    }
    var headerEl = document.querySelector('#app-view header');
    if (headerEl && !headerEl.querySelector('.lang-switch')) {
      var slot = document.getElementById('header-lang-switch-slot') || headerEl.querySelector(':scope > div:last-child');
      if (slot) slot.insertBefore(buildSwitch(''), slot.firstChild);
    }
    var login = document.getElementById('login-view');
    if (login && !login.querySelector('.lang-switch')) {
      login.appendChild(buildSwitch('lang-switch-login'));
    }
    syncTableDataLabels(document);
    var tabContainer = document.getElementById('tab-container');
    if (tabContainer && typeof MutationObserver !== 'undefined' && !tabContainer.dataset.labelObserver) {
      tabContainer.dataset.labelObserver = '1';
      new MutationObserver(scheduleTableLabelSync).observe(tabContainer, { childList: true, subtree: true });
    }
    if (lang === 'en') startEnglish();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAllUi);
  } else {
    initAllUi();
  }
})();
