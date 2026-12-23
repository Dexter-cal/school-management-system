/* Bitende Junior School - inline SVG icon system (no emojis, no icon fonts).
 * Loaded before app.js. Two entry points:
 *   svgIcon(name, size)  -> inline SVG markup string for a named icon
 *   safeIcon(raw, size)  -> maps legacy short codes / initials used across app.js
 *                            to proper icons (D, U, C, T, S, $, TT, TA, RC, GL, ...)
 */
(function () {
  'use strict';

  var P = {
    dashboard: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    users: '<circle cx="9" cy="8" r="3.2"/><path d="M3.5 20c.6-3.4 2.9-5.2 5.5-5.2s4.9 1.8 5.5 5.2"/><circle cx="17" cy="9" r="2.4"/><path d="M16 14.4c2.4.2 4 1.6 4.5 4.1"/>',
    user: '<circle cx="12" cy="8" r="3.4"/><path d="M5 20c.8-3.6 3.6-5.6 7-5.6s6.2 2 7 5.6"/>',
    classes: '<path d="M4 7l8-4 8 4-8 4-8-4z"/><path d="M6 9.5V15c0 1.7 2.7 3 6 3s6-1.3 6-3V9.5"/><path d="M20 7v6"/>',
    teacher: '<path d="M2 8.5L12 4l10 4.5L12 13 2 8.5z"/><path d="M6 11v4.5c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5V11"/><path d="M21 9v6"/>',
    students: '<circle cx="8" cy="9" r="3"/><path d="M2.5 20c.6-3.2 2.7-5 5.5-5s4.9 1.8 5.5 5"/><circle cx="16.5" cy="10" r="2.6"/><path d="M15.5 15.2c2.3.3 3.9 1.7 4.4 4.3"/>',
    book: '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15.5H6.5A2.5 2.5 0 0 0 4 21V5.5z"/><path d="M4 18.5A2.5 2.5 0 0 1 6.5 16H20"/><path d="M9 8h7"/>',
    clipboard: '<rect x="6" y="4" width="12" height="17" rx="2"/><path d="M9 4a3 3 0 0 1 6 0"/><path d="M9 11l2 2 4-4"/>',
    fileText: '<path d="M6 3h8l4 4v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path d="M14 3v5h5"/><path d="M9 12h6M9 16h6"/>',
    calendarCheck: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/><path d="M9 15.5l2 2 4-4"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    dollar: '<circle cx="12" cy="12" r="9"/><path d="M12 6.5v11"/><path d="M14.8 9c-.5-1-1.6-1.5-2.8-1.5-1.6 0-2.8.8-2.8 2.2 0 2.9 5.6 1.5 5.6 4.4 0 1.4-1.2 2.3-2.8 2.3-1.4 0-2.6-.6-3-1.7"/>',
    wallet: '<rect x="3" y="6" width="18" height="13" rx="2.5"/><path d="M3 10h18"/><path d="M16 15h2"/>',
    card: '<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M3 10h18"/><path d="M7 15h4"/>',
    receipt: '<path d="M6 3h12v18l-2.4-1.6L13.2 21l-2.4-1.6L8.4 21 6 19.4V3z"/><path d="M9.5 8h5M9.5 12h5"/>',
    banknote: '<rect x="3" y="7" width="18" height="11" rx="2"/><circle cx="12" cy="12.5" r="2.6"/><path d="M6.5 10.5v4M17.5 10.5v4"/>',
    message: '<path d="M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9l-4.6 3.6c-.4.3-.9 0-.9-.5V6a1 1 0 0 1 1-1z"/><path d="M8 10h8M8 13.5h5"/>',
    megaphone: '<path d="M3 11v3l3 .5V19a1 1 0 0 0 1 1h2a1 1 0 0 0 1-1v-3.9l10 2.4V6.5L6 9.5H4a1 1 0 0 0-1 1v.5z"/><path d="M20.5 10.5a2.5 2.5 0 0 1 0 3"/>',
    calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/>',
    calendarRange: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/><path d="M8 14h8"/>',
    bell: '<path d="M6 10a6 6 0 0 1 12 0c0 4 1.4 5.4 2 6H4c.6-.6 2-2 2-6z"/><path d="M10 19.5a2.2 2.2 0 0 0 4 0"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2.8l1.2 2.6 2.8-.6 1.5 2.4 2.6 1.2-.6 2.8 2 2-2 2 .6 2.8-2.6 1.2-1.5 2.4-2.8-.6L12 21.2l-1.2-2.6-2.8.6-1.5-2.4-2.6-1.2.6-2.8-2-2 2-2-.6-2.8 2.6-1.2L9 2.8l1.2 2.6 1.8-.6z" stroke-width="1.2"/>',
    shield: '<path d="M12 3l7.5 3v5.5c0 4.6-3.2 7.9-7.5 9.5-4.3-1.6-7.5-4.9-7.5-9.5V6L12 3z"/><path d="M9 12l2 2 4-4"/>',
    listCheck: '<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 6h.5M4 12h.5M4 18h.5" stroke-width="2.2"/>',
    printer: '<path d="M7 8V4h10v4"/><rect x="4" y="8" width="16" height="8" rx="1.5"/><path d="M7 14h10v7H7v-7z"/>',
    file: '<path d="M6 3h8l4 4v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path d="M14 3v5h5"/>',
    pencil: '<path d="M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19l-4 1z"/><path d="M14.5 6.5l3 3"/>',
    trendingUp: '<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    award: '<circle cx="12" cy="9" r="5.5"/><path d="M8.5 13.5L7 21l5-2.5L17 21l-1.5-7.5"/>',
    upload: '<path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M4 20h16"/>',
    box: '<path d="M3.5 7.5L12 3l8.5 4.5v9L12 21l-8.5-4.5v-9z"/><path d="M3.5 7.5L12 12l8.5-4.5M12 12v9"/>',
    checkCircle: '<circle cx="12" cy="12" r="9"/><path d="M8.5 12.5l2.4 2.4 4.8-5"/>',
    tag: '<path d="M4 4h7l9 9-7 7-9-9V4z"/><circle cx="8.5" cy="8.5" r="1.4"/>',
    handshake: '<path d="M3 8l4-3 5 2 5-2 4 3v6l-6 5-3-2.5L9 19l-6-5V8z"/><path d="M12 7l-2.5 5.5M12 7l2.5 5.5"/>',
    calendarPlus: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/><path d="M12 13v5M9.5 15.5h5"/>',
    alertCircle: '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v6"/><path d="M12 16.5h.01" stroke-width="2.4"/>',
    send: '<path d="M4 11.5L20 4l-7.5 16-2.5-6.5-6-2z"/><path d="M10 13.5L20 4"/>',
    mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7.5l9 6 9-6"/>',
    scroll: '<path d="M6 4h12v13"/><path d="M18 17a2.5 2.5 0 0 1-5 0V6a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v2h4"/><path d="M6 17a2.5 2.5 0 0 0 5 0V6"/><path d="M4 20h12"/>',
    idCard: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8.5" cy="11" r="2.2"/><path d="M5.5 16c.5-1.6 1.6-2.4 3-2.4s2.5.8 3 2.4"/><path d="M14 9.5h4M14 13h4"/>',
    cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="10" y="10" width="4" height="4"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/>',
    logout: '<path d="M14 4h5a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-5"/><path d="M10 8l-4 4 4 4"/><path d="M6 12h10"/>',
    menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
    x: '<path d="M6 6l12 12M18 6L6 18"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
    eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/>',
    eyeOff: '<path d="M4 4l16 16"/><path d="M9.9 5.9A9.7 9.7 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a17.5 17.5 0 0 1-2.8 3.6M6.6 6.6C4 8.4 2.5 12 2.5 12S6 18.5 12 18.5c1 0 2-.2 2.9-.5"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    chevronLeft: '<path d="M14.5 5.5L8 12l6.5 6.5"/>',
    chevronRight: '<path d="M9.5 5.5L16 12l-6.5 6.5"/>',
    chevronDown: '<path d="M5.5 9.5L12 16l6.5-6.5"/>',
    check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    doubleCheck: '<path d="M3 13l4 4L15 9"/><path d="M10 13l3.5 3.5L21 9"/>',
    alert: '<path d="M12 4L2.5 20h19L12 4z"/><path d="M12 10.5v4M12 17h.01" stroke-width="2"/>',
    clockWarn: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    filter: '<path d="M4 5h16l-6 7.5V19l-4 2v-8.5L4 5z"/>',
    arrows: '<path d="M5 9h10l-3-3M19 15H9l3 3"/>',
    home: '<path d="M4 11l8-7 8 7"/><path d="M6 10v10h12V10"/>',
    key: '<circle cx="8" cy="14" r="4"/><path d="M11 11L20 2M16 6l3 3M13 9l2 2"/>',
    swap: '<path d="M7 8h13l-3.5-3.5M17 16H4l3.5 3.5"/>',
    circle: '<circle cx="12" cy="12" r="8"/>'
  };

  // Legacy short codes / initials used by the NAV registry, notification
  // categories, quick actions and dashboards in app.js.
  var LEGACY_MAP = {
    D: 'dashboard', U: 'users', C: 'classes', T: 'teacher', S: 'students',
    SU: 'book', SB: 'book', MC: 'students', P: 'trendingUp', TM: 'calendarRange',
    AP: 'clipboard', RC: 'fileText', G: 'award', PQ: 'printer', PD: 'printer',
    EX: 'pencil', AI: 'cpu', CM: 'send', CE: 'pencil', DL: 'mail',
    TT: 'calendarRange', TA: 'calendarCheck', CH: 'message', AN: 'megaphone',
    EV: 'calendar', AL: 'scroll', CR: 'idCard', SE: 'shield', F: 'dollar',
    FG: 'tag', FI: 'wallet', PR: 'banknote', MP: 'banknote', CB: 'wallet',
    IP: 'calendarPlus', FP: 'handshake', MF: 'card', DB: 'box',
    EX2: 'receipt', ADJ: 'swap', GL: 'users', ST: 'gear', LO: 'logout',
    A: 'megaphone', E: 'calendar', '*': 'bell', K: 'search', L: 'listCheck',
    CL: 'classes', '$': 'dollar', W: 'wallet', N: 'bell',
    R: 'fileText', SEC: 'shield', PP: 'banknote', DP: 'box', GB: 'clipboard'
  };

  function escName(name) {
    return String(name || '').trim();
  }

  function svgIcon(name, size) {
    var s = parseInt(size, 10) || 18;
    var key = escName(name);
    var path = P[key] || P.file;
    return '<svg viewBox="0 0 24 24" width="' + s + '" height="' + s + '" fill="none" ' +
      'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" ' +
      'aria-hidden="true" focusable="false" style="flex:none;vertical-align:-3px">' + path + '</svg>';
  }

  // Legacy safeIcon() replacement. Exposed under svgSafeIcon so app.js's own
  // safeIcon (defined later, same global name) can delegate without recursion.
  window.svgSafeIcon = function (raw, size) {
    var key = escName(raw);
    var mapped = LEGACY_MAP[key] || LEGACY_MAP[key.toUpperCase()] || null;
    if (mapped) return svgIcon(mapped, size);
    return svgIcon(key, size);
  };
  window.safeIcon = window.svgSafeIcon;
  window.svgIcon = svgIcon;
  window.ICONS = P;
})();
