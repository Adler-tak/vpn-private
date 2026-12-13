/* VPN Private v3.12: design tokens for Tailwind + FA/EN language layer.
 * Persian is the source language of the markup; English is produced from the
 * dictionary in admin_i18n_en.json (injected as window.ADMIN_I18N_EN). */
(function () {
  'use strict';

  var neutral = { 50: '#fafafa', 100: '#fafafa', 200: '#e4e4e7', 300: '#d4d4d8', 400: '#a1a1aa', 500: '#8b8b94', 600: '#52525b', 700: '#3f3f46', 800: '#27272a', 900: '#121215', 950: '#09090b' };
  var cyan = { 50: '#ecfeff', 100: '#cffafe', 200: '#a5f3fc', 300: '#67e8f9', 400: '#22d3ee', 500: '#06b6d4', 600: '#06b6d4', 700: '#0e7490', 800: '#155e75', 900: '#164e63', 950: '#083344' };
  if (window.tailwind) {
    window.tailwind.config = {
      theme: {
        extend: {
          colors: {
            slate: neutral, gray: neutral,
            indigo: cyan, purple: cyan, violet: cyan, blue: cyan, sky: cyan, cyan: cyan,
            canvas: '#09090b', card: '#121215', surface: '#18181b', line: '#27272a', muted: '#a1a1aa'
          }
        }
      }
    };
  }

  var lang = 'fa';
  try { if (localStorage.getItem('admin_lang') === 'en') lang = 'en'; } catch (e) {}
  var root = document.documentElement;
  root.lang = lang;
  root.dir = lang === 'en' ? 'ltr' : 'rtl';

  function setLanguage(next) {
    if (next === lang) return;
    try { localStorage.setItem('admin_lang', next); } catch (e) { return; }
    window.location.reload();
  }
  window.setAdminLanguage = setLanguage;

  function buildSwitch(extraClass) {
    var box = document.createElement('div');
    box.className = 'lang-switch ' + (extraClass || '');
    box.setAttribute('data-no-i18n', '');
    box.setAttribute('dir', 'ltr');
    [['en', 'EN'], ['fa', 'فارسی']].forEach(function (item) {
      var b = document.createElement('button');
      b.type = 'button';
      b.id = 'lang-' + item[0] + (extraClass ? '-login' : '');
      b.textContent = item[1];
      b.setAttribute('aria-pressed', String(item[0] === lang));
      b.addEventListener('click', function () { setLanguage(item[0]); });
      box.appendChild(b);
    });
    return box;
  }

  var DICT = window.ADMIN_I18N_EN || {};
  var LETTER = /[ء-يپ-ی]/;
  var ANY_FA = /[؀-ۿ]/;
  var fragments = null;

  function latinDigits(s) {
    return s.replace(/[۰-۹]/g, function (d) { return String(d.charCodeAt(0) - 0x06f0); })
      .replace(/٬/g, ',').replace(/٫/g, '.').replace(/٪/g, '%')
      .replace(/،/g, ',').replace(/؟/g, '?').replace(/؛/g, ';');
  }

  function escapeRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

  function translate(text) {
    if (!text || !ANY_FA.test(text)) return text;
    var lead = text.match(/^\s*/)[0], tail = text.match(/\s*$/)[0];
    var core = text.trim().replace(/\s+/g, ' ');
    if (Object.prototype.hasOwnProperty.call(DICT, core)) return lead + DICT[core] + tail;
    if (LETTER.test(core)) {
      if (!fragments) {
        fragments = Object.keys(DICT).filter(function (k) { return k.length > 1; })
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
  window.adminTranslate = function (s) { return lang === 'en' ? translate(String(s)) : s; };

  var ATTRS = ['placeholder', 'title', 'data-label', 'aria-label', 'alt'];
  var SKIP = 'script,style,textarea,[data-no-i18n],[contenteditable="true"]';

  function translateTextNode(node) {
    var parent = node.parentElement;
    if (!parent || !ANY_FA.test(node.nodeValue) || parent.closest(SKIP)) return;
    // keep the submitted value of options that rely on their label
    if (parent.tagName === 'OPTION' && !parent.hasAttribute('value')) parent.setAttribute('value', parent.textContent);
    var next = translate(node.nodeValue);
    if (next !== node.nodeValue) node.nodeValue = next;
  }

  function translateAttrs(el) {
    if (el.closest('[data-no-i18n]')) return;
    ATTRS.forEach(function (name) {
      var v = el.getAttribute(name);
      if (v && ANY_FA.test(v)) {
        var next = translate(v);
        if (next !== v) el.setAttribute(name, next);
      }
    });
  }

  function translateTree(node) {
    if (node.nodeType === 3) { translateTextNode(node); return; }
    if (node.nodeType !== 1) return;
    translateAttrs(node);
    node.querySelectorAll('*').forEach(translateAttrs);
    var walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    var list = [];
    while (walker.nextNode()) list.push(walker.currentNode);
    list.forEach(translateTextNode);
  }

  function startEnglish() {
    document.title = translate(document.title);
    translateTree(document.body);
    new MutationObserver(function (records) {
      records.forEach(function (r) {
        if (r.type === 'characterData') translateTextNode(r.target);
        else if (r.type === 'attributes') translateAttrs(r.target);
        else r.addedNodes.forEach(translateTree);
      });
    }).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  }

  if (lang === 'en') {
    ['alert', 'confirm', 'prompt'].forEach(function (name) {
      var native = window[name].bind(window);
      window[name] = function (msg, def) {
        var m = msg === undefined ? '' : translate(String(msg));
        return name === 'prompt' ? native(m, def) : native(m);
      };
    });
    // Persian-locale formatting inside the app code becomes English formatting
    [[Number.prototype, 'toLocaleString'], [Date.prototype, 'toLocaleString'], [Date.prototype, 'toLocaleDateString'], [Date.prototype, 'toLocaleTimeString']].forEach(function (pair) {
      var proto = pair[0], name = pair[1], native = proto[name];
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

  // Sub-tabs (Figma "Settings Sub-areas" pattern) for views with several unrelated
  // sections. Blocks are picked by position among the container's children; ids and
  // handlers are untouched. [key, label, child indexes]; unlisted children stay visible.
  // If the child count no longer matches, the view is left as a single page.
  var VIEW_TABS = {
    settings: { count: 9, tabs: [['general', 'عمومی', [8]], ['trial', 'اکانت تست', [0]], ['health', 'مانیتورینگ سلامت', [1]], ['payments', 'روش‌های پرداخت', [2]],
      ['webpath', 'مسیر وب‌پنل', [3]], ['security', 'امنیت و ۲FA', [4]], ['bots', 'ربات‌ها', [5]], ['admins', 'ادمین‌های ربات', [6]], ['broadcast', 'پیام همگانی', [7]]] },
    'telegram-bot': { inner: true, count: 6, tabs: [['bots', 'ربات‌ها', [2, 4]], ['proxy', 'پروکسی', [3]], ['texts', 'متون ربات', [5]]] },
    'flash-sale': { inner: true, count: 3, tabs: [['flash', 'تخفیف صاعقه‌ای', [0]], ['winback', 'بازگشت مشتری', [1]], ['downtime', 'جبران قطعی', [2]]] },
    'payment-gateways': { inner: true, count: 13, tabs: [['cards', 'کارت به کارت', [3]], ['crypto', 'رمزارز', [4]], ['shaparak', 'شاپرک و زرین‌پال', [5, 6, 7]], ['newgw', 'درگاه‌های جدید', [11]], ['stripe', 'استرایپ', [8]], ['wallet', 'قوانین کیف پول', [9]], ['autoverify', 'تایید خودکار', [12]]] },
    servers: { count: 11, tabs: [['panels', 'پنل‌ها و همگام‌سازی', [0]], ['matrix', 'ماتریس لوکیشن‌ها', [1]], ['live-targets', 'Live Target', [9]], ['nodes', 'سرورها', [2, 3, 4, 5, 6, 8]], ['backups', 'پشتیبان‌ها', [7]], ['tools', 'ابزار سرور و انتقال', [10]]] },
    subscriptions: { count: 4, tabs: [['panel', 'همه کانفیگ‌های پنل‌ها', [3]], ['managed', 'سرویس‌های سامانه', [0, 1, 2]]] },
    products: { count: 4, tabs: [['plans', 'پلن‌ها', [0, 1]], ['coupons', 'کدهای تخفیف', [2]], ['rate', 'نرخ دلار', [3]]] }
  };

  function buildSubTabs(name) {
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
      b.setAttribute('role', 'tab');
      b.textContent = tab[1];
      b.addEventListener('click', function () { show(tab[0]); });
      bar.appendChild(b);
    });
    if (box.classList.contains('grid')) {
      box.classList.add('subtab-single');
      box.parentNode.insertBefore(bar, box);
    } else {
      // above the first tabbed block, whatever order the tabs are listed in
      box.insertBefore(bar, panes[Math.min.apply(null, conf.tabs.map(function (t) { return Math.min.apply(null, t[2]); }))]);
    }
    var saved = null;
    try { saved = sessionStorage.getItem(storeKey); } catch (e) {}
    show(conf.tabs.some(function (t) { return t[0] === saved; }) ? saved : conf.tabs[0][0]);
  }

  document.addEventListener('DOMContentLoaded', function () {
    Object.keys(VIEW_TABS).forEach(buildSubTabs);
    var actions = document.querySelector('#app-view header > div:last-child');
    if (actions) actions.insertBefore(buildSwitch(''), actions.firstChild);
    var login = document.getElementById('login-view');
    if (login) login.appendChild(buildSwitch('lang-switch-login'));
    if (lang === 'en') startEnglish();
  });
})();
