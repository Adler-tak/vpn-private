/* VPN Private — Admin UI Helpers: RTL-Safe Toggles, Ctrl+K Palette, Gateways/Tools & Chart.js Defaults */
(function () {
  'use strict';

  function esc(val) {
    if (typeof window.escapeHtml === 'function') return window.escapeHtml(String(val == null ? '' : val));
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function translateLabel(text) {
    if (document.documentElement.lang === 'en' && typeof window.adminTranslate === 'function') {
      return window.adminTranslate(text);
    }
    return text;
  }

  /* ---- Unified Toast Bridge ---- */
  window.showAdvToast = function (msg, type) {
    if (typeof window.showToast === 'function') {
      window.showToast(msg, type);
    }
  };

  /* ---- RTL-Safe Button Toggles ---- */
  function findToggleButtons(checkboxId) {
    var btns = Array.prototype.slice.call(
      document.querySelectorAll('[data-rtl-toggle-for="' + checkboxId + '"]')
    );
    return btns;
  }

  function applyToggleVisual(btn, on) {
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(on));
    btn.classList.toggle('is-on', on);

    var spans = btn.querySelectorAll('span');
    var dotEl = btn.querySelector('.toggle-dot, [data-rtl-toggle-dot]') || (spans.length >= 2 ? spans[0] : null);
    var labelEl = btn.querySelector('[data-rtl-toggle-label]') || (spans.length >= 2 ? spans[spans.length - 1] : spans[0]);

    if (dotEl) {
      dotEl.className = on
        ? 'toggle-dot w-2 h-2 rounded-full bg-emerald-400 animate-pulse'
        : 'toggle-dot w-2 h-2 rounded-full bg-[#71717a]';
    }
    if (labelEl) {
      labelEl.textContent = translateLabel(on ? 'روشن (فعال)' : 'خاموش (غیرفعال)');
    }
  }

  function syncRtlToggleButton(checkboxId) {
    if (!checkboxId) return;
    var chk = typeof checkboxId === 'string' ? document.getElementById(checkboxId) : checkboxId;
    if (!chk || !chk.id) return;
    var on = Boolean(chk.checked);
    findToggleButtons(chk.id).forEach(function (btn) {
      applyToggleVisual(btn, on);
    });
  }

  function initRtlToggleButton(btnOrId) {
    var el = typeof btnOrId === 'string' ? document.getElementById(btnOrId) : btnOrId;
    if (!el) return null;
    if (el.tagName === 'INPUT' && el.type === 'checkbox') {
      syncRtlToggleButton(el.id);
      return el;
    }
    var targetId = el.getAttribute('data-rtl-toggle-for');
    if (targetId) {
      el.dataset.rtlToggleBound = '1';
      syncRtlToggleButton(targetId);
    }
    return el;
  }

  window.syncRtlToggleButton = syncRtlToggleButton;
  window.initRtlToggleButton = initRtlToggleButton;

  function initRtlToggleDelegation() {
    document.querySelectorAll('[data-rtl-toggle-for]').forEach(function (btn) {
      initRtlToggleButton(btn);
    });

    document.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('[data-rtl-toggle-for]') : null;
      if (!btn || btn.disabled) return;
      var targetId = btn.getAttribute('data-rtl-toggle-for');
      var chk = targetId ? document.getElementById(targetId) : null;
      if (!chk) return;
      chk.checked = !chk.checked;
      syncRtlToggleButton(chk.id);
      chk.dispatchEvent(new Event('change', { bubbles: true }));
    });

    document.addEventListener('change', function (e) {
      var target = e.target;
      if (target && target.tagName === 'INPUT' && target.type === 'checkbox' && target.id) {
        if (findToggleButtons(target.id).length) {
          syncRtlToggleButton(target.id);
        }
      }
    });
  }

  /* ---- Ctrl+K Command Palette ---- */
  function initCtrlKPalette() {
    var modal = document.getElementById('ctrlk-modal');
    var input = document.getElementById('ctrlk-input');
    var results = document.getElementById('ctrlk-results');
    if (!modal || !input || !results) return;

    function getNavItems() {
      var seen = new Set();
      var list = [];
      document.querySelectorAll('#admin-sidebar .nav-item, aside button, nav button, [data-tab]').forEach(function (el) {
        var text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        if (!text) return;
        var key = (el.getAttribute('onclick') || el.getAttribute('data-tab') || text).trim();
        if (seen.has(key)) return;
        seen.add(key);
        list.push({ el: el, text: text });
      });
      return list;
    }

    var QUICK_ACTIONS = [
      {
        prefix: '+ ',
        label: 'ایجاد اشتراک جدید',
        badge: 'Action',
        keywords: 'ایجاد اشتراک سریع کانفیگ دستی create subscription sub action',
        run: function () {
          if (typeof window.openQuickCreateSubModal === 'function') {
            window.openQuickCreateSubModal();
          }
        }
      },
      {
        prefix: '',
        label: 'ایجاد بک‌آپ فوری از دیتابیس',
        badge: 'Backup',
        keywords: 'بکاپ بک‌آپ فوری تهیه دیتابیس پشتیبان backup db',
        run: function () {
          if (typeof window.triggerManualBackupNow === 'function') {
            window.triggerManualBackupNow();
          }
        }
      }
    ];

    function closeModal() {
      modal.classList.add('hidden');
      modal.classList.remove('flex');
    }

    function render(query) {
      var q = (query || '').trim().toLowerCase();
      var actionItems = QUICK_ACTIONS.filter(function (a) {
        if (!q) return true;
        var translated = translateLabel(a.label).toLowerCase();
        return a.label.toLowerCase().indexOf(q) !== -1 ||
          translated.indexOf(q) !== -1 ||
          a.keywords.toLowerCase().indexOf(q) !== -1;
      }).map(function (a) {
        return {
          kind: 'action',
          label: (a.prefix || '') + translateLabel(a.label),
          badge: a.badge,
          run: a.run
        };
      });

      var navItems = getNavItems().filter(function (i) {
        return !q || i.text.toLowerCase().indexOf(q) !== -1;
      }).slice(0, 10).map(function (i) {
        return {
          kind: 'nav',
          label: i.text,
          el: i.el
        };
      });

      var combined = actionItems.concat(navItems);
      if (!combined.length) {
        results.innerHTML = '<div class="px-3 py-4 text-center text-xs text-[#a1a1aa]">' + esc(translateLabel('موردی یافت نشد')) + '</div>';
        return;
      }

      results.innerHTML = combined.map(function (item, idx) {
        if (item.kind === 'action') {
          return '<button type="button" data-idx="' + idx + '" class="w-full flex items-center justify-between gap-2 text-start px-3 py-2 text-xs font-medium text-[#fafafa] bg-[#18181b]/70 hover:bg-[#18181b] border border-[#27272a]/80 rounded-lg transition">' +
            '<span>' + esc(item.label) + '</span>' +
            '<span class="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[#06b6d4]/15 text-[#06b6d4]">' + esc(item.badge) + '</span>' +
            '</button>';
        }
        return '<button type="button" data-idx="' + idx + '" class="w-full text-start px-3 py-2 text-sm text-[#fafafa] hover:bg-[#18181b] rounded-lg transition">' + esc(item.label) + '</button>';
      }).join('');

      results.querySelectorAll('button[data-idx]').forEach(function (btn, idx) {
        btn.addEventListener('click', function () {
          var chosen = combined[idx];
          closeModal();
          if (!chosen) return;
          if (chosen.kind === 'action' && typeof chosen.run === 'function') {
            chosen.run();
          } else if (chosen.el) {
            chosen.el.click();
          }
        });
      });
    }

    function openModal() {
      modal.classList.remove('hidden');
      modal.classList.add('flex');
      input.value = '';
      render('');
      setTimeout(function () { input.focus(); }, 20);
    }

    window.openCtrlKModal = openModal;
    window.closeCtrlKModal = closeModal;

    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (modal.classList.contains('hidden')) openModal();
        else closeModal();
      } else if (e.key === 'Escape' && !modal.classList.contains('hidden')) {
        closeModal();
      }
    });

    document.addEventListener('click', function (e) {
      var trigger = e.target && e.target.closest ? e.target.closest('[data-ctrlk-open]') : null;
      if (trigger) {
        e.preventDefault();
        openModal();
      }
    });

    modal.addEventListener('click', function (e) {
      if (e.target === modal) closeModal();
    });

    input.addEventListener('input', function () {
      render(input.value);
    });
  }

  window.triggerManualBackupNow = async function () {
    try {
      var res = await fetch('/api/v1/admin/system/backup-now', { method: 'POST', credentials: 'include' });
      var data = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(data.detail || 'خطا در بکاپ');
      window.showAdvToast('✅ بکاپ ایجاد شد: ' + (data.backup_file || 'ok'), 'success');
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا در بکاپ'), 'error');
    }
  };

  /* ---- Single-Provider Payment Gateways ---- */
  window.singleGatewayIds = window.singleGatewayIds || {};

  window.advToggleGatewaySwitch = function (provider) {
    var chk = document.getElementById('gw-' + provider + '-enabled');
    if (!chk) return;
    chk.checked = !chk.checked;
    var on = chk.checked;
    syncRtlToggleButton(chk.id);
    chk.dispatchEvent(new Event('change', { bubbles: true }));

    var sw = document.getElementById('gw-' + provider + '-switch');
    if (sw && !sw.hasAttribute('data-rtl-toggle-for')) {
      sw.className = on
        ? 'w-10 h-5 rounded-full bg-[#06b6d4] p-0.5 flex items-center justify-end transition-all cursor-pointer'
        : 'w-10 h-5 rounded-full bg-[#27272a] p-0.5 flex items-center justify-start transition-all cursor-pointer';
    }

    var badge = document.getElementById('gw-' + provider + '-badge');
    if (badge) {
      badge.className = on
        ? 'inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-[#10b981]/15 text-[#10b981]'
        : 'inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-[#27272a] text-[#a1a1aa]';
      badge.innerHTML = on
        ? '<span class="w-1.5 h-1.5 rounded-full bg-[#10b981] animate-pulse"></span><span>' + esc(translateLabel('روشن (فعال)')) + '</span>'
        : '<span class="w-1.5 h-1.5 rounded-full bg-[#a1a1aa]"></span><span>' + esc(translateLabel('خاموش (غیرفعال)')) + '</span>';
    }
  };

  window.advSaveSingleGateway = async function (provider, btn) {
    if (btn) btn.disabled = true;
    try {
      var titleEl = document.getElementById('gw-' + provider + '-title');
      var tokenEl = document.getElementById('gw-' + provider + '-token');
      var minEl = document.getElementById('gw-' + provider + '-min');
      var maxEl = document.getElementById('gw-' + provider + '-max');
      var chkEl = document.getElementById('gw-' + provider + '-enabled');

      var title = ((titleEl && titleEl.value) || '').trim() || provider.toUpperCase();
      var token = ((tokenEl && tokenEl.value) || '').trim();
      var min_amount_toman = Number((minEl && minEl.value) || 0);
      var max_amount_toman = Number((maxEl && maxEl.value) || 0);
      var is_active = chkEl ? Boolean(chkEl.checked) : true;

      var existingId = window.singleGatewayIds && window.singleGatewayIds[provider];
      var url = existingId
        ? '/api/v1/admin/payments/gateways/' + encodeURIComponent(existingId)
        : '/api/v1/admin/payments/gateways';
      var method = existingId ? 'PUT' : 'POST';

      var payload = existingId
        ? {
            title: title,
            is_active: is_active,
            config: {
              token: token,
              merchant: token,
              api_key: token,
              pin: token,
              min_amount_toman: min_amount_toman,
              max_amount_toman: max_amount_toman
            }
          }
        : {
            provider: provider,
            title: title,
            is_active: is_active,
            config: {
              token: token,
              merchant: token,
              api_key: token,
              pin: token,
              min_amount_toman: min_amount_toman,
              max_amount_toman: max_amount_toman
            }
          };

      var res = await fetch(url, {
        method: method,
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      var d = await res.json().catch(function () { return {}; });
      if (res.ok && !existingId) {
        var createdId = (d.gateway && d.gateway.id) || d.id;
        if (createdId) {
          window.singleGatewayIds = window.singleGatewayIds || {};
          window.singleGatewayIds[provider] = createdId;
        }
      }
      window.showAdvToast(
        res.ok ? ('✅ درگاه ' + title + ' با موفقیت ثبت شد') : ('❌ ' + (d.detail || 'خطا در ثبت درگاه')),
        res.ok ? 'success' : 'error'
      );
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا در ثبت درگاه'), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  /* ---- Payments Bulk Review ---- */
  window.advBulkReview = async function (action, btn) {
    if (btn) btn.disabled = true;
    try {
      var raw = (document.getElementById('adv-bulk-ids') && document.getElementById('adv-bulk-ids').value) || '';
      var payment_ids = raw.split(/[\s,]+/).map(function (s) { return s.trim(); }).filter(Boolean);
      if (!payment_ids.length) {
        window.showAdvToast('❌ شناسه فیشی وارد نشده است.', 'error');
        return;
      }
      var res = await fetch('/api/v1/admin/payments/bulk-review', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ payment_ids: payment_ids, action: action })
      });
      var d = await res.json().catch(function () { return {}; });
      window.showAdvToast(
        res.ok ? ('✅ تعداد ' + (d.updated_count || 0) + ' فیش پردازش شد') : ('❌ ' + (d.detail || 'خطا')),
        res.ok ? 'success' : 'error'
      );
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا'), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  /* ---- Server Tools & Location Stats ---- */
  window.advPingServer = async function (btn) {
    if (btn) btn.disabled = true;
    try {
      var id = ((document.getElementById('adv-srv-src') && document.getElementById('adv-srv-src').value) || '').trim();
      if (!id) {
        window.showAdvToast('❌ شناسه سرور مبدا را وارد کنید.', 'error');
        return;
      }
      var res = await fetch('/api/v1/admin/servers/' + encodeURIComponent(id) + '/ping', {
        method: 'POST',
        credentials: 'include'
      });
      var d = await res.json().catch(function () { return {}; });
      window.showAdvToast(
        res.ok
          ? (d.reachable ? ('🟢 سرور آنلاین (' + d.latency_ms + ' ms)') : '🔴 سرور غیرقابل دسترس')
          : ('❌ ' + (d.detail || 'خطا')),
        res.ok && d.reachable ? 'success' : 'error'
      );
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا'), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  window.advMigrateServer = async function (btn) {
    if (btn) btn.disabled = true;
    try {
      var src = ((document.getElementById('adv-srv-src') && document.getElementById('adv-srv-src').value) || '').trim();
      var target_server_id = ((document.getElementById('adv-srv-dst') && document.getElementById('adv-srv-dst').value) || '').trim();
      if (!src || !target_server_id) {
        window.showAdvToast('❌ شناسه سرور مبدا و مقصد الزامی است.', 'error');
        return;
      }
      var res = await fetch('/api/v1/admin/servers/' + encodeURIComponent(src) + '/migrate', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_server_id: target_server_id })
      });
      var d = await res.json().catch(function () { return {}; });
      window.showAdvToast(
        res.ok ? ('✅ ' + (d.migrated_count || 0) + ' سرویس منتقل شد') : ('❌ ' + (d.detail || 'خطا')),
        res.ok ? 'success' : 'error'
      );
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا'), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  window.advLoadLocationStats = async function (btn) {
    if (btn) btn.disabled = true;
    try {
      var res = await fetch('/api/v1/admin/locations/traffic-stats', { credentials: 'include' });
      var d = await res.json().catch(function () { return {}; });
      var box = document.getElementById('adv-loc-stats');
      if (!box) return;
      if (!res.ok) {
        window.showAdvToast('❌ ' + (d.detail || 'خطا در دریافت آمار'), 'error');
        return;
      }
      var rows = d.locations || [];
      if (!rows.length) {
        box.innerHTML = '<div class="text-xs text-[#a1a1aa] p-3">داده‌ای یافت نشد</div>';
        return;
      }
      box.innerHTML =
        '<table class="w-full text-start text-xs border-collapse">' +
        '<thead class="bg-[#18181b] text-[10px] uppercase text-[#a1a1aa] border-b border-[#27272a]">' +
        '<tr><th class="py-2.5 px-4">لوکیشن</th><th class="py-2.5 px-4">سرور</th><th class="py-2.5 px-4">اشتراک فعال</th><th class="py-2.5 px-4">مصرف / کل (GB)</th></tr>' +
        '</thead><tbody class="divide-y divide-[#27272a]">' +
        rows.map(function (l) {
          return '<tr>' +
            '<td class="py-2.5 px-4 font-mono text-[#fafafa]" dir="ltr">' + esc(l.location_code) + '</td>' +
            '<td class="py-2.5 px-4 text-[#fafafa]">' + esc(l.server_name) + '</td>' +
            '<td class="py-2.5 px-4 font-mono text-[#fafafa]" dir="ltr">' + esc(l.active_subscriptions) + '</td>' +
            '<td class="py-2.5 px-4 font-mono text-[#a1a1aa]" dir="ltr">' + esc(l.used_gb) + ' / ' + esc(l.limit_gb) + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا'), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  /* ---- Reseller Tenant Settings ---- */
  window.advLoadReseller = async function () {
    try {
      var uid = ((document.getElementById('adv-res-uid') && document.getElementById('adv-res-uid').value) || '').trim();
      if (!uid) {
        window.showAdvToast('❌ شناسه نماینده را وارد کنید.', 'error');
        return;
      }
      var res = await fetch('/api/v1/admin/resellers/' + encodeURIComponent(uid) + '/tenant', { credentials: 'include' });
      var d = await res.json().catch(function () { return {}; });
      if (!res.ok) {
        window.showAdvToast('❌ ' + (d.detail || 'یافت نشد'), 'error');
        return;
      }
      if (document.getElementById('adv-res-brand')) document.getElementById('adv-res-brand').value = d.brand_name || '';
      if (document.getElementById('adv-res-disc')) document.getElementById('adv-res-disc').value = d.discount_percent || 0;
      if (document.getElementById('adv-res-quota')) document.getElementById('adv-res-quota').value = d.monthly_quota_toman || 0;
      if (document.getElementById('adv-res-bot')) document.getElementById('adv-res-bot').value = d.bot_username || '';
      window.showAdvToast('✅ اطلاعات نماینده بارگذاری شد', 'success');
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا'), 'error');
    }
  };

  window.advSaveReseller = async function () {
    try {
      var uid = ((document.getElementById('adv-res-uid') && document.getElementById('adv-res-uid').value) || '').trim();
      if (!uid) {
        window.showAdvToast('❌ شناسه نماینده را وارد کنید.', 'error');
        return;
      }
      var res = await fetch('/api/v1/admin/resellers/' + encodeURIComponent(uid) + '/tenant', {
        method: 'PUT',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          brand_name: ((document.getElementById('adv-res-brand') && document.getElementById('adv-res-brand').value) || '').trim(),
          discount_percent: Number((document.getElementById('adv-res-disc') && document.getElementById('adv-res-disc').value) || 0),
          monthly_quota_toman: Number((document.getElementById('adv-res-quota') && document.getElementById('adv-res-quota').value) || 0),
          bot_username: ((document.getElementById('adv-res-bot') && document.getElementById('adv-res-bot').value) || '').trim()
        })
      });
      var d = await res.json().catch(function () { return {}; });
      window.showAdvToast(
        res.ok ? '✅ تنظیمات نماینده ذخیره شد' : ('❌ ' + (d.detail || 'خطا')),
        res.ok ? 'success' : 'error'
      );
    } catch (err) {
      window.showAdvToast('❌ ' + (err.message || 'خطا'), 'error');
    }
  };

  /* ---- Chart.js Zinc & Cyan Defaults ---- */
  function initChartDefaults() {
    if (typeof window.Chart === 'undefined') return;
    var fontFamily = document.documentElement.dir === 'ltr'
      ? "'Inter', 'Vazirmatn', sans-serif"
      : "'Vazirmatn', 'Inter', sans-serif";
    var C = window.Chart;
    C.defaults.color = '#a1a1aa';
    C.defaults.borderColor = '#27272a';
    if (C.defaults.font) C.defaults.font.family = fontFamily;
    if (C.defaults.plugins && C.defaults.plugins.legend && C.defaults.plugins.legend.labels) {
      C.defaults.plugins.legend.labels.color = '#a1a1aa';
    }
    if (C.defaults.plugins && C.defaults.plugins.tooltip) {
      C.defaults.plugins.tooltip.backgroundColor = '#18181b';
      C.defaults.plugins.tooltip.borderColor = '#27272a';
      C.defaults.plugins.tooltip.borderWidth = 1;
      C.defaults.plugins.tooltip.titleColor = '#fafafa';
      C.defaults.plugins.tooltip.bodyColor = '#22d3ee';
    }
    if (C.defaults.elements && C.defaults.elements.line) {
      C.defaults.elements.line.borderColor = '#06b6d4';
    }
    if (C.defaults.elements && C.defaults.elements.point) {
      C.defaults.elements.point.backgroundColor = '#06b6d4';
      C.defaults.elements.point.borderColor = '#09090b';
    }
  }

  function initAdminJs() {
    if (window.__adminJsInit) return;
    window.__adminJsInit = true;
    initRtlToggleDelegation();
    initCtrlKPalette();
    initChartDefaults();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAdminJs);
  } else {
    initAdminJs();
  }
})();
