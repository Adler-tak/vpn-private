/* Figma additions: stat cards, sidebar badges, global search, user filters,
 * bulk actions, service drawer and general settings. Uses the page's own
 * helpers (apiFetch, showToast, formatNumber, escapeHtml, setTab). */
(function () {
  'use strict';

  var selected = new Set();

  function $(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(text, cls, onClick) {
    var b = el('button', cls, text);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  }

  /* ---- stat cards ---- */
  var CARDS = {
    payments: [['فیش‌های در انتظار', 'payments.pending'], ['تاییدشده امروز', 'payments.approved_today'], ['درآمد امروز (تومان)', 'payments.revenue_today_toman'], ['ردشده امروز', 'payments.rejected_today']],
    users: [['کل کاربران', 'users.total'], ['جدید در این هفته', 'users.new_week'], ['نمایندگان', 'users.resellers'], ['مجموع کیف پول (تومان)', 'users.wallet_total_toman']],
    tickets: [['تیکت‌های باز', 'tickets.open'], ['میانگین اولین پاسخ (دقیقه)', 'tickets.avg_first_reply_min'], ['بسته‌شده در این هفته', 'tickets.closed_week'], ['بی‌پاسخ بیش از ۱ ساعت', 'tickets.unanswered_1h']],
    'lucky-wheel': [['چرخش‌های امروز', 'wheel.spins_today'], ['بازیکنان امروز', 'wheel.players_today'], ['جوایز این هفته', 'wheel.prizes_week']]
  };

  function buildCards() {
    Object.keys(CARDS).forEach(function (view) {
      if (view === 'dashboard') return;
      var box = $('tab-' + view + '-view');
      if (!box || box.querySelector(':scope > .stat-row')) return;
      var row = el('div', 'stat-row');
      CARDS[view].forEach(function (card) {
        var item = el('div', 'stat-card glass-card');
        item.appendChild(el('div', 'stat-label', card[0]));
        var value = el('div', 'stat-value font-mono', '—');
        value.dataset.stat = card[1];
        item.appendChild(value);
        row.appendChild(item);
      });
      box.insertBefore(row, box.firstElementChild);
    });
  }

  function setStat(key, value) {
    document.querySelectorAll('[data-stat="' + key + '"]').forEach(function (node) {
      node.textContent = value === null || value === undefined ? '—' : formatNumber(value);
    });
  }

  function setBadge(view, count) {
    var link = document.querySelector('aside [onclick*="setTab(\'' + view + '\')"]');
    if (!link) return;
    var n = Number(count || 0);
    var label = n > 999 ? '999+' : String(n);
    var existing = link.querySelector('[id^="badge-"]');
    if (existing && !existing.classList.contains('w-2')) {
      existing.textContent = label;
      existing.hidden = false;
      existing.classList.toggle('hidden', !n);
      return;
    }
    var badge = link.querySelector('.nav-count');
    if (!badge) { badge = el('span', 'nav-count'); link.appendChild(badge); }
    badge.textContent = label;
    badge.hidden = !n;
  }

  var lastLoad = 0;
  async function refreshInsights(force) {
    if ($('app-view').classList.contains('hidden')) return;
    if (!force && Date.now() - lastLoad < 15000) return;
    lastLoad = Date.now();
    try {
      var data = await apiFetch('/insights');
      ['payments', 'users', 'tickets', 'wheel', 'dashboard'].forEach(function (group) {
        Object.keys(data[group]).forEach(function (key) { setStat(group + '.' + key, data[group][key]); });
      });
      setStat('traffic', Math.round(data.dashboard.total_traffic_bytes / 1073741824));
      Object.keys(data.badges).forEach(function (view) { setBadge(view, data.badges[view]); });
      var list = $('server-health-list');
      if (list) {
        list.textContent = '';
        data.dashboard.servers.forEach(function (server) {
          var line = el('div', 'health-line');
          var name = el('span', 'text-[#fafafa]', server.name);
          name.setAttribute('data-no-i18n', '');
          line.appendChild(name);
          var state = !server.active ? 'غیرفعال' : (server.healthy ? 'آنلاین' : 'قطع');
          line.appendChild(el('span', server.active && server.healthy ? 'text-emerald-400' : 'text-rose-400', state));
          list.appendChild(line);
        });
        if (!data.dashboard.servers.length) list.appendChild(el('div', 'text-[#a1a1aa] text-xs', 'هنوز هیچ پنل فعالی اضافه نشده است.'));
      }
    } catch (e) { lastLoad = 0; }
  }

  async function refreshOnline() {
    try {
      var res = await apiFetch('/subscriptions/online-clients');
      setStat('online', res.online_count);
    } catch (e) { setStat('online', null); }
  }

  /* ---- users: role filter ---- */
  function wrapUsers() {
    var original = window.renderUsersTable;
    var view = $('tab-users-view');
    if (typeof original !== 'function' || !view || view.querySelector('.range-bar')) return;
    var role = 'all';
    var bar = el('div', 'range-bar');
    [['all', 'همه'], ['customer', 'مشتریان'], ['reseller', 'نمایندگان'], ['admin', 'مدیران']].forEach(function (item) {
      var b = button(item[1], '', function () {
        role = item[0];
        bar.querySelectorAll('button').forEach(function (other) { other.setAttribute('aria-pressed', String(other === b)); });
        currentUsersPage = 1;
        window.renderUsersTable();
      });
      b.setAttribute('aria-pressed', String(item[0] === role));
      bar.appendChild(b);
    });
    view.insertBefore(bar, view.children[1]);
    window.renderUsersTable = function () {
      var source = Array.isArray(cachedUsers) ? cachedUsers : [];
      if (role === 'all') {
        original();
        return;
      }
      var filtered = source.filter(function (u) {
        var r = u.role || 'customer';
        return role === 'admin' ? r !== 'customer' && r !== 'reseller' : r === role;
      });
      cachedUsers = filtered;
      try {
        original();
      } finally {
        cachedUsers = source;
      }
    };
  }

  /* ---- global search ---- */
  function buildSearch() {
    var input = $('global-search-input');
    var results = $('global-search-results');
    var wrap = input ? (input.closest('.global-search') || $('header-global-search') || input.parentElement) : null;

    if (!input) {
      var header = document.querySelector('#app-view header > div:last-child');
      if (!header) return;
      wrap = el('div', 'global-search');
      input = el('input');
      input.type = 'search';
      input.id = 'global-search-input';
      input.placeholder = 'جستجوی کاربر یا کانفیگ...';
      results = el('div', 'global-results');
      results.id = 'global-search-results';
      results.hidden = true;
      wrap.appendChild(input);
      wrap.appendChild(results);
      header.insertBefore(wrap, header.firstChild);
    } else if (!results) {
      results = el('div', 'global-results');
      results.id = 'global-search-results';
      results.hidden = true;
      (wrap || input.parentElement).appendChild(results);
    }

    if (input.dataset.searchBound === '1') return;
    input.dataset.searchBound = '1';

    function go(view, searchId, query) {
      results.hidden = true;
      setTab(view);
      if (view === 'subscriptions') {
        if (typeof window.activateSubTab === 'function') window.activateSubTab('subscriptions', 'managed');
        else { var tab = $('subscriptions-tab-managed'); if (tab) tab.click(); }
      }
      var box = $(searchId);
      if (box) { box.value = query; box.dispatchEvent(new Event('input')); box.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter' })); }
      if (view === 'users') loadUsers(query);
    }

    var timer;
    input.addEventListener('input', function () {
      clearTimeout(timer);
      var q = input.value.trim();
      if (q.length < 2) { results.hidden = true; return; }
      timer = setTimeout(async function () {
        try {
          var found = await Promise.all([apiFetch('/users?limit=5&q=' + encodeURIComponent(q)), apiFetch('/subscriptions?limit=1000')]);
          if (input.value.trim() !== q) return;
          results.textContent = '';
          (found[0].items || []).forEach(function (u) {
            var label = ((u.first_name || '') + (u.username ? ' @' + u.username : '') + ' · ' + u.telegram_id).trim();
            var b = button(label, '', function () { go('users', 'user-search-input', String(u.telegram_id)); });
            b.setAttribute('data-no-i18n', '');
            results.appendChild(b);
          });
          (found[1].items || []).filter(function (s) { return String(s.email).toLowerCase().indexOf(q.toLowerCase()) !== -1; }).slice(0, 5).forEach(function (s) {
            var b = button(s.email, '', function () { go('subscriptions', 'sub-search-input', s.email); });
            b.setAttribute('data-no-i18n', '');
            results.appendChild(b);
          });
          if (!results.children.length) results.appendChild(el('div', 'text-[#a1a1aa] text-xs p-2', 'نتیجه‌ای پیدا نشد.'));
          results.hidden = false;
        } catch (e) { results.hidden = true; }
      }, 300);
    });
    input.addEventListener('search', function () {
      if (!input.value.trim()) results.hidden = true;
    });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') results.hidden = true;
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !results.hidden) results.hidden = true;
    });
    document.addEventListener('click', function (e) {
      if (wrap ? !wrap.contains(e.target) : (e.target !== input && !results.contains(e.target))) {
        results.hidden = true;
      }
    });
  }

  /* ---- services: bulk actions ---- */
  function subById(id) { return cachedSubscriptions.find(function (s) { return s.id === id; }); }

  function post(path, body) {
    return apiFetch(path, { method: 'POST', body: body ? JSON.stringify(body) : undefined });
  }

  var ACTIONS = {
    days: function (s, n) { return post('/subscriptions/' + s.id + '/extend', { add_days: n, add_traffic_gb: 0 }); },
    gb: function (s, n) { return post('/subscriptions/' + s.id + '/extend', { add_days: 0, add_traffic_gb: n }); },
    toggle: function (s) { return post('/subscriptions/' + s.id + '/toggle-status'); },
    ban: function (s) { return post('/users/' + s.user_id + '/toggle-ban'); }
  };

  var busy = false;
  async function run(subs, action, amount, question) {
    if (busy || !subs.length || !confirm(question + ' (' + subs.length + ')')) return;
    busy = true;
    var failed = 0;
    for (var i = 0; i < subs.length; i++) {
      try { await ACTIONS[action](subs[i], amount); } catch (e) { failed++; }
    }
    busy = false;
    showToast(failed ? 'انجام شد؛ تعداد ناموفق: ' + failed : 'انجام شد.', failed ? 'error' : 'success');
    selected.clear();
    closeDrawer();
    await loadSubscriptions();
    updateBulkBar();
  }

  function chosen() { return Array.from(selected).map(subById).filter(Boolean); }

  // one ban call per user, only for those not already banned
  function bannable(subs) {
    var seen = new Set();
    return subs.filter(function (s) {
      if (s.user_banned || seen.has(s.user_id)) return false;
      seen.add(s.user_id);
      return true;
    });
  }

  function buildBulkBar() {
    var tbody = $('subscriptions-tbody');
    if (!tbody) return;
    var card = tbody.closest('.glass-card') || tbody.closest('table').parentElement;
    var bar = el('div', 'bulk-bar');
    bar.id = 'bulk-bar';
    bar.hidden = true;
    var count = el('span', 'font-bold text-cyan-400');
    count.id = 'bulk-count';
    bar.appendChild(el('span', '', 'انتخاب‌شده:'));
    bar.appendChild(count);
    bar.appendChild(button('تمدید ۳۰ روز', '', function () { run(chosen(), 'days', 30, 'سرویس‌های انتخاب‌شده ۳۰ روز تمدید شوند؟'); }));
    bar.appendChild(button('افزودن ۵۰ گیگ', '', function () { run(chosen(), 'gb', 50, 'به سرویس‌های انتخاب‌شده ۵۰ گیگ اضافه شود؟'); }));
    bar.appendChild(button('فعال / غیرفعال', '', function () { run(chosen(), 'toggle', 0, 'وضعیت سرویس‌های انتخاب‌شده تغییر کند؟'); }));
    bar.appendChild(button('مسدودسازی کاربران', 'danger', function () { run(bannable(chosen()), 'ban', 0, 'کاربران صاحب این سرویس‌ها مسدود شوند؟'); }));
    bar.appendChild(button('لغو انتخاب', '', function () { selected.clear(); filterAndRenderSubscriptions(false); }));
    card.parentElement.insertBefore(bar, card);

    var original = window.filterAndRenderSubscriptions;
    window.filterAndRenderSubscriptions = function (resetPage) {
      original(resetPage);
      tbody.querySelectorAll('tr').forEach(function (row) {
        var idHolder = row.querySelector('button[data-id]') || row.querySelector('[data-id]');
        if (!idHolder) return;
        var id = idHolder.dataset.id;
        var box = el('input', 'bulk-check');
        box.type = 'checkbox';
        box.checked = selected.has(id);
        box.setAttribute('aria-label', 'انتخاب سرویس');
        box.addEventListener('change', function () {
          if (box.checked) selected.add(id); else selected.delete(id);
          updateBulkBar();
        });
        var cell = row.cells[0].firstElementChild || row.cells[0];
        cell.insertBefore(box, cell.firstChild);
        var info = button('', 'drawer-open bi bi-layout-sidebar', function () { openDrawer(id); });
        info.title = 'جزئیات و تمدید سریع';
        cell.appendChild(info);
      });
      updateBulkBar();
    };
  }

  function updateBulkBar() {
    var bar = $('bulk-bar');
    if (!bar) return;
    bar.hidden = !selected.size;
    $('bulk-count').textContent = String(selected.size);
  }

  /* ---- service drawer (bottom sheet on phones) ---- */
  function closeDrawer() {
    var drawer = $('sub-drawer');
    if (drawer) drawer.remove();
  }

  function openDrawer(id) {
    var s = subById(id);
    if (!s) return;
    closeDrawer();
    var back = el('div', 'drawer-back');
    back.id = 'sub-drawer';
    back.addEventListener('click', function (e) { if (e.target === back) closeDrawer(); });
    var panel = el('div', 'drawer-panel');
    var title = el('h3', 'text-sm font-bold text-[#fafafa] break-all', s.email);
    title.setAttribute('data-no-i18n', '');
    panel.appendChild(button('✕', 'drawer-close', closeDrawer));
    panel.appendChild(title);
    [['کاربر', s.customer_name + ' · ' + s.customer_telegram_id], ['پلن', s.plan_name || '—'], ['لوکیشن', s.location_display || s.location || '—'],
      ['مصرف', s.used_gb + ' / ' + (s.is_unlimited ? '∞' : s.total_gb) + ' GB'], ['انقضا', s.expires_at], ['وضعیت', s.status === 'ACTIVE' ? 'فعال' : (s.status === 'EXPIRED' ? 'منقضی شده' : 'غیرفعال'), true]].forEach(function (row) {
      var line = el('div', 'health-line');
      line.appendChild(el('span', 'text-[#a1a1aa]', row[0]));
      var value = el('span', '', row[1]);
      if (!row[2]) value.setAttribute('data-no-i18n', '');
      value.dir = 'auto';
      line.appendChild(value);
      panel.appendChild(line);
    });
    var grid = el('div', 'drawer-actions');
    [['+۷ روز', 'days', 7], ['+۳۰ روز', 'days', 30], ['+۹۰ روز', 'days', 90], ['+۱۰ گیگ', 'gb', 10], ['+۵۰ گیگ', 'gb', 50]].forEach(function (item) {
      grid.appendChild(button(item[0], '', function () { run([s], item[1], item[2], 'این تغییر روی سرویس اعمال شود؟'); }));
    });
    grid.appendChild(button('دریافت کانفیگ', '', function () { closeDrawer(); viewSubDetails(s.id); }));
    grid.appendChild(button(s.status === 'ACTIVE' ? 'تعلیق سرویس' : 'فعال‌سازی سرویس', 'danger', function () { run([s], 'toggle', 0, 'وضعیت این سرویس تغییر کند؟'); }));
    if (!s.user_banned) grid.appendChild(button('مسدودسازی کاربر', 'danger', function () { run([s], 'ban', 0, 'این کاربر مسدود شود؟'); }));
    panel.appendChild(grid);
    back.appendChild(panel);
    document.body.appendChild(back);
  }

  /* ---- general settings ---- */
  async function loadStore() {
    try { showStore(await apiFetch('/store-settings')); } catch (e) { /* not signed in yet */ }
  }

  function showStore(data) {
    if ($('store-brand')) $('store-brand').value = data.brand_name;
    var maint = $('store-maintenance');
    if (maint) {
      maint.checked = Boolean(data.maintenance_mode);
      window.syncRtlToggleButton?.('store-maintenance');
    }
    if ($('store-domain')) $('store-domain').textContent = location.host;
    if ($('store-ssl')) $('store-ssl').textContent = location.protocol === 'https:' ? 'فعال' : 'غیرفعال';
    var brand = document.querySelector('aside [data-brand]');
    if (brand) brand.textContent = data.brand_name;
  }

  window.saveStoreSettings = async function () {
    var maintenance = $('store-maintenance').checked;
    if (maintenance && !confirm('با روشن شدن حالت تعمیرات، مشتریان نمی‌توانند خرید یا تمدید کنند. ادامه می‌دهید؟')) return;
    try {
      showStore(await post('/store-settings', { maintenance_mode: maintenance, brand_name: $('store-brand').value }));
      showToast('تنظیمات ذخیره شد.', 'success');
    } catch (e) { showToast(e.message, 'error'); }
  };

  document.addEventListener('DOMContentLoaded', function () {
    if (!$('app-view') || typeof window.setTab !== 'function') return;
    var brandNode = Array.from(document.querySelectorAll('aside *')).find(function (n) { return !n.children.length && n.textContent.trim() === 'VPN Private'; });
    if (brandNode) { brandNode.setAttribute('data-brand', ''); brandNode.setAttribute('data-no-i18n', ''); }
    buildCards();
    wrapUsers();
    buildSearch();
    buildBulkBar();

    var setTabOriginal = window.setTab;
    window.setTab = function (name) {
      setTabOriginal(name);
      closeDrawer();
      refreshInsights(true);
      if (name === 'dashboard') refreshOnline();
      if (name === 'settings') loadStore();
    };

    // the app becomes visible after sign-in
    var started = false;
    function start() {
      if (started || $('app-view').classList.contains('hidden')) return;
      started = true;
      refreshInsights(true);
      refreshOnline();
      loadStore();
    }
    new MutationObserver(start).observe($('app-view'), { attributes: true, attributeFilter: ['class'] });
    start();
    setInterval(function () { if (!document.hidden) refreshInsights(false); }, 60000);
  });
})();
