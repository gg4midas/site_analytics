/* site_analytics 设置中心（独立 UI，参考 Clicky 风格）v1.9.8 */
(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function pageVer() {
    try {
      var s = document.querySelector('script[src*="settings.js"]');
      var m = s && s.src.match(/[?&]v=([^&#]+)/);
      return m ? decodeURIComponent(m[1]) : '';
    } catch (e) { return ''; }
  }
  function toast(msg, isErr) {
    var el = $('toast');
    if (!el) return;
    el.className = 's-toast' + (isErr ? ' err' : '');
    el.textContent = msg;
    el.style.display = 'block';
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.style.display = 'none'; }, 3400);
  }
  function req(url, opts) {
    opts = opts || {};
    var init = { method: opts.method || 'GET', headers: {}, credentials: 'same-origin' };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    return fetch(url, init).then(function (r) {
      if (r.status === 401) { location.href = '/login'; throw new Error(t('未登录')); }
      return r.json().catch(function () { return { status: false, error: 'HTTP ' + r.status }; });
    });
  }
  function fmtTime(ms) {
    if (!ms) return '—';
    var d = new Date(ms);
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function copyText(txt, okMsg) {
    function done() { toast(okMsg || t('已复制到剪贴板')); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done).catch(function () { fallback(txt, done); });
    } else { fallback(txt, done); }
  }
  function fallback(txt, done) {
    try {
      var ta = document.createElement('textarea');
      ta.value = txt; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); } catch (e) {}
      document.body.removeChild(ta); done();
    } catch (e) { toast(t('复制失败'), true); }
  }

  var me = null;
  var managedSites = [];
  var blockedRows = [];
  var userRows = [];

  function buildEmbedCode(siteKey) {
    var origin = location.origin;
    var ver = pageVer();
    var code = '<script>\n(function(){\n'
      + '  var s=document.createElement("script");\n'
      + '  s.src="' + origin + '/tracker.js' + (ver ? '?v=' + encodeURIComponent(ver) : '') + '";\n'
      + '  s.defer=true;\n'
      + '  s.setAttribute("data-endpoint","' + origin + '/api/event");\n';
    if (siteKey) code += '  s.setAttribute("data-id","' + siteKey + '");\n';
    code += '  document.head.appendChild(s);\n})();\n<\/script>';
    return code;
  }
  function refreshDeployCode() {
    var el = $('deployCode');
    if (el) el.textContent = buildEmbedCode();
  }

  /* ---------------- 站点与埋点 ---------------- */
  function loadSites() {
    req('/api/site').then(function (j) {
      if (!j || !j.status) { toast((j && j.error) || t('加载失败'), true); return; }
      managedSites = j.sites || [];
      renderSites();
    }).catch(function () { toast(t('加载失败'), true); });
  }
  function renderSites() {
    var el = $('siteList');
    if (!el) return;
    if (!managedSites.length) {
      el.innerHTML = '<div class="s-empty">' + esc(t('还没有手动添加的站点。在上方添加或部署埋点后，访问过的域名会自动出现。')) + '</div>';
      return;
    }
    var h = '';
    for (var i = 0; i < managedSites.length; i++) {
      var s = managedSites[i];
      var badge = s.site_key ? '<span class="s-badge ok">' + esc(t('令牌已启用')) + '</span>'
                             : '<span class="s-badge warn">' + esc(t('宽松模式')) + '</span>';
      var sub = s.site_key ? (t('部署令牌：') + s.site_key)
                           : t('未启用站点令牌（已知站点照常接收；建议「启用令牌」后用新代码重新嵌入）');
      h += '<div class="s-item">'
        + '<div class="s-item-main"><div class="s-item-name">' + esc(s.site)
        + (s.label ? '<span class="s-label">' + esc(s.label) + '</span>' : '') + badge + '</div>'
        + '<div class="s-item-sub">' + esc(sub) + '</div></div>'
        + '<div class="s-item-acts">'
        + '<button class="s-mini" type="button" data-a="copy-key" data-i="' + i + '">' + esc(t('复制埋点代码')) + '</button>'
        + '<button class="s-mini" type="button" data-a="regen" data-i="' + i + '">' + esc(s.site_key ? t('重新生成令牌') : t('启用令牌')) + '</button>'
        + '<button class="s-mini" type="button" data-a="up" data-i="' + i + '"' + (i === 0 ? ' disabled' : '') + '>▲</button>'
        + '<button class="s-mini" type="button" data-a="down" data-i="' + i + '"' + (i === managedSites.length - 1 ? ' disabled' : '') + '>▼</button>'
        + '<button class="s-mini dim" type="button" data-a="del" data-i="' + i + '">' + esc(t('删除')) + '</button>'
        + '</div></div>';
    }
    el.innerHTML = h;
  }
  function addSite() {
    var site = ($('newSite').value || '').trim();
    var label = ($('newLabel').value || '').trim();
    if (!site) { toast(t('请输入要监控的域名'), true); return; }
    req('/api/site', { method: 'POST', body: { site: site, label: label } }).then(function (j) {
      if (!j || !j.status) { toast(t('添加失败：') + ((j && j.error) || t('未知错误')), true); return; }
      $('newSite').value = ''; $('newLabel').value = '';
      toast(t('已添加 {n}，可用列表里的「复制埋点代码」嵌入网站。', j.site || site));
      loadSites();
    }).catch(function () { toast(t('添加失败'), true); });
  }
  function onSiteAction(btn) {
    var act = btn.getAttribute('data-a');
    var i = parseInt(btn.getAttribute('data-i'), 10);
    var s = managedSites[i];
    if (!s) return;
    if (act === 'copy-key') {
      copyText(buildEmbedCode(s.site_key || ''), t('已复制「{n}」的埋点代码', s.site));
      return;
    }
    if (act === 'regen') {
      var q = s.site_key ? t('确定重新生成「{n}」的部署令牌？\n生成后须用新代码重新嵌入该站点，旧令牌立即失效。', s.site)
                         : t('为「{n}」生成并启用部署令牌？\n启用后旧的无令牌嵌入会被拒绝，须用新代码重新嵌入。', s.site);
      if (!confirm(q)) return;
      req('/api/site/key', { method: 'POST', body: { site: s.site } }).then(function (j) {
        if (!j || !j.status) { toast(t('生成失败：') + ((j && j.error) || t('未知错误')), true); return; }
        toast(t('已重新生成「{n}」的部署令牌，请用新代码重新嵌入。', s.site));
        loadSites();
      }).catch(function () { toast(t('生成失败'), true); });
      return;
    }
    if (act === 'del') {
      if (!confirm(t('确定删除站点「{n}」及其全部访问数据？\n此操作不可恢复。', s.site))) return;
      fetch('/api/site?site=' + encodeURIComponent(s.site), { method: 'DELETE', credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (!j || !j.status) { toast(t('删除失败：') + ((j && j.error) || t('未知错误')), true); return; }
          toast(t('已删除站点 {n}（含全部访问数据）。', s.site));
          loadSites();
        }).catch(function () { toast(t('删除失败'), true); });
      return;
    }
    if (act === 'up' || act === 'down') {
      var j2 = act === 'up' ? i - 1 : i + 1;
      if (j2 < 0 || j2 >= managedSites.length) return;
      var tmp = managedSites[i]; managedSites[i] = managedSites[j2]; managedSites[j2] = tmp;
      renderSites();
      var order = managedSites.map(function (x) { return x.site; });
      req('/api/site/reorder', { method: 'POST', body: { order: order } }).then(function (j) {
        if (!j || !j.status) { toast(t('保存排序失败：') + ((j && j.error) || t('未知错误')), true); loadSites(); }
      }).catch(function () { toast(t('保存排序失败'), true); });
    }
  }

  /* ---------------- 数据与保留 ---------------- */
  function loadSettings() {
    req('/api/admin/settings').then(function (j) {
      if (!j || !j.status) return;
      if ($('retentionDays')) $('retentionDays').value = j.retention_days;
      if ($('tzOffset')) $('tzOffset').value = j.timezone_offset;
      if ($('leadPatterns')) $('leadPatterns').value = (j.lead_patterns || []).join('\n');
      if ($('exportEnabledChk')) $('exportEnabledChk').checked = !!j.export_enabled;
    }).catch(function () {});
  }
  function saveRetention() {
    var inp = $('retentionDays');
    var days = parseInt(inp.value, 10);
    var out = $('retentionResult');
    if (!days || days < 7 || days > 3650) { toast(t('保留天数需为 7–3650 之间的整数'), true); return; }
    req('/api/admin/settings', { method: 'POST', body: { retention_days: days } }).then(function (j) {
      if (j && j.status) {
        var d = (j.data && j.data.retention_days) || days;
        if (out) out.textContent = t('已保存：保留 {n} 天', d);
        toast(t('已保存数据保留期为 {n} 天。', d));
      } else {
        if (out) out.textContent = t('保存失败');
        toast(t('保存失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('保存失败'), true); });
  }
  function cleanupNow() {
    var days = parseInt($('retentionDays').value, 10);
    var useDays = (days >= 7 && days <= 3650) ? days : null;
    var target = useDays || t('当前保留期');
    if (!confirm(t('确定清理超过保留期（{n} 天）的事件与屏蔽记录？此操作不可恢复。', target))) return;
    req('/api/admin/settings', { method: 'POST', body: { cleanup_now: true, days: useDays || undefined } }).then(function (j) {
      var out = $('retentionResult');
      if (j && j.status) {
        var n = (j.data && j.data.deleted) || 0;
        if (out) out.textContent = t('已清理 {n} 条过期事件', n);
        toast(t('已清理 {n} 条过期事件', n));
      } else {
        if (out) out.textContent = t('清理失败');
        toast(t('清理失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('清理失败'), true); });
  }
  function saveTimezone() {
    var v = parseFloat($('tzOffset').value);
    var out = $('tzResult');
    if (isNaN(v) || v < -12 || v > 14) { toast(t('时区偏移应在 -12 ~ +14 之间'), true); return; }
    req('/api/admin/settings', { method: 'POST', body: { timezone_offset: v } }).then(function (j) {
      if (j && j.status) {
        if (out) out.textContent = t('已保存设置。');
        toast(t('已保存设置。'));
      } else {
        if (out) out.textContent = t('保存失败');
        toast(t('保存失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('保存失败'), true); });
  }
  function saveLeadPatterns() {
    var lines = ($('leadPatterns').value || '').split('\n');
    req('/api/admin/settings', { method: 'POST', body: { lead_patterns: lines } }).then(function (j) {
      var out = $('leadResult');
      if (j && j.status) {
        if (out) out.textContent = t('已保存设置。');
        toast(t('已保存设置。'));
      } else {
        if (out) out.textContent = t('保存失败');
        toast(t('保存失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('保存失败'), true); });
  }
  function resetLeadPatterns() {
    req('/api/admin/settings', { method: 'POST', body: { lead_patterns: [] } }).then(function (j) {
      var out = $('leadResult');
      if (j && j.status) {
        if (out) out.textContent = t('已恢复默认设置。');
        toast(t('已恢复默认设置。'));
        loadSettings();
      } else {
        toast(t('保存失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('保存失败'), true); });
  }

  /* ---------------- 数据合规 ---------------- */
  function saveExport() {
    var on = !!($('exportEnabledChk') && $('exportEnabledChk').checked);
    var out = $('exportResult');
    req('/api/admin/settings', { method: 'POST', body: { export_enabled: on } }).then(function (j) {
      if (j && j.status) {
        var val = !!(j.data && j.data.export_enabled);
        if ($('exportEnabledChk')) $('exportEnabledChk').checked = val;
        if (out) out.textContent = val ? t('已开启 CSV 导出') : t('已关闭 CSV 导出');
        toast(val ? t('已开启 CSV 导出（管理员可在看板访客页 / 概览页导出）') : t('已关闭 CSV 导出'));
      } else {
        if (out) out.textContent = t('保存失败');
        toast(t('保存失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('保存失败'), true); });
  }
  function deleteVisitor() {
    var inp = $('dsrVisitorId');
    var vid = inp ? (inp.value || '').trim() : '';
    var out = $('dsrResult');
    if (!vid) { toast(t('请输入完整访客 ID'), true); return; }
    if (!confirm(t('确定硬删除访客「{n}」在全部站点的所有事件与屏蔽记录？此操作不可恢复。', vid))) return;
    req('/api/admin/delete-visitor', { method: 'POST', body: { visitor: vid } }).then(function (j) {
      if (j && j.status) {
        var m = t('已删除 {n} 条事件、{m} 条屏蔽记录', { n: j.deleted_events || 0, m: j.deleted_blocked || 0 });
        if (out) out.textContent = m;
        toast(m);
        inp.value = '';
      } else {
        if (out) out.textContent = t('删除失败');
        toast(t('删除失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('删除失败'), true); });
  }

  /* ---------------- 屏蔽访客 ---------------- */
  function loadBlocked() {
    var q = ($('blockedQ') && $('blockedQ').value || '').trim();
    var url = '/api/admin/blocked?limit=300' + (q ? '&q=' + encodeURIComponent(q) : '');
    req(url).then(function (j) {
      if (!j || !j.status) { toast((j && j.error) || t('加载失败'), true); return; }
      blockedRows = j.data || [];
      renderBlocked(q);
    }).catch(function () { toast(t('加载失败'), true); });
  }
  function renderBlocked(q) {
    var el = $('blockedList');
    var cnt = $('blockedCount');
    if (cnt) cnt.textContent = t('已显示 {n} 条', blockedRows.length);
    if (!el) return;
    if (!blockedRows.length) {
      el.innerHTML = '<div class="s-empty">' + esc(q ? t('没有匹配的已屏蔽访客。') : t('暂无已屏蔽访客。')) + '</div>';
      return;
    }
    var h = '<div class="s-scroll"><table class="s-table"><thead><tr>'
      + '<th>' + esc(t('访客')) + '</th><th>' + esc(t('站点')) + '</th><th>' + esc(t('运营商')) + '</th>'
      + '<th>' + esc(t('屏蔽原因')) + '</th><th>' + esc(t('时间')) + '</th><th></th></tr></thead><tbody>';
    for (var i = 0; i < blockedRows.length; i++) {
      var b = blockedRows[i];
      h += '<tr><td class="mono" title="' + esc(b.visitor) + '">' + esc(String(b.visitor || '').slice(0, 18)) + '</td>'
        + '<td>' + esc(b.site || '—') + '</td>'
        + '<td>' + esc(b.isp || '—') + (b.asn ? ' <span class="s-tag">AS' + esc(b.asn) + '</span>' : '') + '</td>'
        + '<td title="' + esc(b.reason) + '">' + esc(String(b.reason || '').slice(0, 42)) + '</td>'
        + '<td class="mono">' + esc(fmtTime(b.created)) + '</td>'
        + '<td class="acts"><button class="s-mini" type="button" data-a="unblock" data-i="' + i + '">' + esc(t('恢复')) + '</button></td></tr>';
    }
    h += '</tbody></table></div>';
    el.innerHTML = h;
  }
  function unblockVisitor(btn) {
    var i = parseInt(btn.getAttribute('data-i'), 10);
    var b = blockedRows[i];
    if (!b) return;
    if (!confirm(t('恢复访客「{n}」？其历史事件将重新计入统计。', b.visitor))) return;
    req('/api/admin/unblock', { method: 'POST', body: { visitor: b.visitor } }).then(function (j) {
      if (j && j.status) { toast(t('已恢复访客。')); loadBlocked(); }
      else { toast(t('恢复失败：') + ((j && j.error) || t('未知错误')), true); }
    }).catch(function () { toast(t('恢复失败'), true); });
  }

  function blockVisitor() {
    var vid = ($('blockVisitorId') && $('blockVisitorId').value || '').trim();
    var site = ($('blockSite') && $('blockSite').value || '').trim();
    var reason = ($('blockReason') && $('blockReason').value || '').trim();
    var out = $('blockResult');
    if (!vid) { if (out) out.textContent = t('请输入完整访客 ID'); return; }
    req('/api/admin/block', { method: 'POST', body: { visitor: vid, site: site, reason: reason } }).then(function (j) {
      if (j && j.status) {
        if (out) out.textContent = t('已屏蔽 {n}', vid);
        if ($('blockVisitorId')) $('blockVisitorId').value = '';
        if ($('blockReason')) $('blockReason').value = '';
        loadBlocked();
      } else {
        if (out) out.textContent = t('屏蔽失败：') + ((j && j.error) || t('未知错误'));
      }
    }).catch(function () { if (out) out.textContent = t('屏蔽失败'); });
  }

  /* ---------------- 用户管理 ---------------- */
  function loadUsers() {
    req('/api/admin/users').then(function (j) {
      if (!j || !j.status) return;
      userRows = j.data || [];
      renderUsers();
    }).catch(function () {});
  }
  function renderUsers() {
    var el = $('userList');
    if (!el) return;
    if (!userRows.length) { el.innerHTML = '<div class="s-empty">' + esc(t('暂无用户。')) + '</div>'; return; }
    var h = '<table class="s-table"><thead><tr><th>' + esc(t('用户名')) + '</th><th>' + esc(t('角色')) + '</th>'
      + '<th>' + esc(t('状态')) + '</th><th>' + esc(t('最近登录')) + '</th><th></th></tr></thead><tbody>';
    for (var i = 0; i < userRows.length; i++) {
      var u = userRows[i];
      var roleTag = u.role === 'admin' ? '<span class="s-tag admin">' + esc(t('管理员')) + '</span>' : '<span class="s-tag">' + esc(t('普通用户')) + '</span>';
      var stTag = u.status === 'active' ? '<span class="s-tag active">' + esc(t('启用')) + '</span>' : '<span class="s-tag disabled">' + esc(t('待审 / 停用')) + '</span>';
      h += '<tr><td><b>' + esc(u.username) + '</b></td><td>' + roleTag + '</td><td>' + stTag + '</td>'
        + '<td class="mono">' + esc(fmtTime(u.last_login)) + '</td><td class="acts">'
        + '<button class="s-mini" type="button" data-a="role" data-i="' + i + '">' + esc(u.role === 'admin' ? t('设为普通') : t('设为管理员')) + '</button>'
        + '<button class="s-mini" type="button" data-a="status" data-i="' + i + '">' + esc(u.status === 'active' ? t('停用') : t('启用')) + '</button>'
        + '<button class="s-mini" type="button" data-a="resetpwd" data-i="' + i + '">' + esc(t('重置密码')) + '</button>'
        + '<button class="s-mini dim" type="button" data-a="del" data-i="' + i + '">' + esc(t('删除')) + '</button>'
        + '</td></tr>';
    }
    h += '</tbody></table>';
    el.innerHTML = h;
  }
  function userAction(body, okMsg) {
    return req('/api/admin/user', { method: 'POST', body: body }).then(function (j) {
      if (j && j.status) { toast(okMsg || t('操作成功')); loadUsers(); }
      else { toast(t('操作失败：') + ((j && j.error) || t('未知错误')), true); }
    }).catch(function () { toast(t('操作失败'), true); });
  }
  function onUserAction(btn) {
    var act = btn.getAttribute('data-a');
    var i = parseInt(btn.getAttribute('data-i'), 10);
    var u = userRows[i];
    if (!u) return;
    if (act === 'role') {
      userAction({ action: 'role', username: u.username, role: u.role === 'admin' ? 'viewer' : 'admin' },
        u.role === 'admin' ? t('已设为普通用户') : t('已设为管理员'));
    } else if (act === 'status') {
      userAction({ action: 'status', username: u.username, status: u.status === 'active' ? 'disabled' : 'active' },
        u.status === 'active' ? t('已停用该账号') : t('已启用该账号'));
    } else if (act === 'resetpwd') {
      var np = prompt(t('为 {n} 设置新密码（至少 6 位）：', u.username));
      if (np === null) return;
      if (!np || np.length < 6) { toast(t('密码至少 6 位'), true); return; }
      userAction({ action: 'reset_password', username: u.username, password: np }, t('已重置密码'));
    } else if (act === 'del') {
      if (!confirm(t('确定删除用户「{n}」？此操作不可恢复。', u.username))) return;
      userAction({ action: 'delete', username: u.username }, t('已删除用户'));
    }
  }
  function createUser() {
    var username = ($('newUser').value || '').trim();
    var pwd = $('newUserPwd').value || '';
    var role = $('newUserRole').value || 'viewer';
    if (!username) { toast(t('请输入用户名'), true); return; }
    if (pwd.length < 6) { toast(t('密码至少 6 位'), true); return; }
    req('/api/admin/users', { method: 'POST', body: { username: username, password: pwd, role: role } }).then(function (j) {
      if (j && j.status) {
        toast(t('已创建用户 {n}', username));
        $('newUser').value = ''; $('newUserPwd').value = '';
        loadUsers();
      } else {
        toast(t('创建失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('创建失败'), true); });
  }

  /* ---------------- 账户安全 ---------------- */
  function changePwd() {
    var oldp = $('pwdOld').value || '';
    var np = $('pwdNew').value || '';
    var np2 = $('pwdNew2').value || '';
    var out = $('pwdResult');
    if (!oldp) { toast(t('请输入当前密码'), true); return; }
    if (np.length < 6) { toast(t('密码至少 6 位'), true); return; }
    if (np !== np2) { toast(t('两次输入的新密码不一致'), true); return; }
    req('/api/user/password', { method: 'POST', body: { old: oldp, new: np } }).then(function (j) {
      if (j && j.status) {
        if (out) out.textContent = t('密码已修改，请重新登录…');
        toast(t('密码已修改，请重新登录'));
        setTimeout(function () { location.href = '/login'; }, 1200);
      } else {
        if (out) out.textContent = t('修改失败');
        toast(t('修改失败：') + ((j && j.error) || t('未知错误')), true);
      }
    }).catch(function () { toast(t('修改失败'), true); });
  }

  /* ---------------- 导航、绑定与启动 ---------------- */
  function markNav() {
    var hash = (location.hash || '#sites').replace('#', '');
    var links = document.querySelectorAll('.s-nav-i');
    for (var i = 0; i < links.length; i++) {
      var href = links[i].getAttribute('href') || '';
      links[i].classList.toggle('on', href === '#' + hash);
    }
  }
  function bindClick(id, fn) {
    var el = $(id);
    if (el) el.addEventListener('click', fn);
  }
  function bind() {
    var bt = $('btnTheme');
    if (bt) {
      bt.textContent = document.documentElement.getAttribute('data-theme') === 'light' ? '☀' : '☾';
      bt.addEventListener('click', function () {
        var next = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
        document.documentElement.setAttribute('data-theme', next);
        try { localStorage.setItem('sa_theme', next); } catch (e) {}
        bt.textContent = next === 'light' ? '☀' : '☾';
      });
    }
    bindClick('btnLogout', function () {
      fetch('/api/logout', { method: 'POST', credentials: 'same-origin' }).catch(function () {}).then(function () {
        location.href = '/login';
      });
    });
    bindClick('btnAddSite', addSite);
    var sl = $('siteList');
    if (sl) sl.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('button[data-a]') : null;
      if (b) onSiteAction(b);
    });
    bindClick('btnSaveRetention', saveRetention);
    bindClick('btnCleanup', cleanupNow);
    bindClick('btnSaveTz', saveTimezone);
    bindClick('btnSaveLead', saveLeadPatterns);
    bindClick('btnResetLead', resetLeadPatterns);
    bindClick('btnSaveExport', saveExport);
    bindClick('btnDeleteVisitor', deleteVisitor);
    bindClick('btnBlockedSearch', loadBlocked);
    bindClick('btnBlockVisitor', blockVisitor);
    var bq = $('blockedQ');
    if (bq) bq.addEventListener('keydown', function (e) { if (e.key === 'Enter') loadBlocked(); });
    var bl = $('blockedList');
    if (bl) bl.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('button[data-a]') : null;
      if (b && b.getAttribute('data-a') === 'unblock') unblockVisitor(b);
    });
    bindClick('btnCreateUser', createUser);
    var ul = $('userList');
    if (ul) ul.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('button[data-a]') : null;
      if (b) onUserAction(b);
    });
    bindClick('btnChangePwd', changePwd);
    var copies = document.querySelectorAll('[data-copy]');
    for (var i = 0; i < copies.length; i++) {
      copies[i].addEventListener('click', function () {
        var id = this.getAttribute('data-copy');
        var el = $(id);
        if (el) copyText(el.textContent || '', t('已复制到剪贴板'));
      });
    }
    var navs = document.querySelectorAll('.s-nav-i');
    for (var j = 0; j < navs.length; j++) navs[j].addEventListener('click', function () { setTimeout(markNav, 0); });
    window.addEventListener('hashchange', markNav);
  }
  function init() {
    try { applyI18n(); document.title = t('设置中心') + ' · Site Analytics'; } catch (e) {}
    markNav();
    bind();
    refreshDeployCode();
    req('/api/me').then(function (j) {
      if (!j || !j.status) { location.href = '/login'; return; }
      me = j.user;
      var roleTxt = (me.role === 'admin') ? t('管理员') : t('普通用户（只读）');
      $('meName').textContent = me.username;
      $('meRole').textContent = roleTxt;
      $('acctName').textContent = me.username;
      $('acctRole').textContent = roleTxt;
      if (me.role !== 'admin') {
        document.body.classList.add('viewer');
        $('viewerNotice').style.display = 'block';
      }
      refreshDeployCode();
      if (me.role === 'admin') { loadSettings(); loadSites(); loadBlocked(); loadUsers(); }
      markNav();
    }).catch(function () { location.href = '/login'; });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
