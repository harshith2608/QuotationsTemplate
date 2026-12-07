// Sizes for the cabinet designer and the cut list (Workshop): kept in mm, shown and typed in the business's size unit
// (Settings → Units: window.KI_UNITS). Feet & inches: 7'6"  7' 6  7-6  7 6 → 7.5 ft · 9" → 9 in · a plain 7.5 → 7.5 ft.
window.WSU = (function () {
  const U = window.KI_UNITS || {size: 'ftin', perFoot: null, sizeLabel: 'ft & in'};
  const MM_FT = 304.8;
  function parseFtIn(v) {
    let t = String(v ?? '').trim().toLowerCase().replace(/,/g, '').replace(/[′’]/g, "'").replace(/[″”]/g, '"');
    if (!t) return null;
    if (/^\d*\.?\d+$/.test(t)) return parseFloat(t);
    let m = t.match(/^(\d+)\s*[-\s]\s*(\d*\.?\d+)$/);
    if (m) return +m[1] + parseFloat(m[2]) / 12;
    m = t.match(/^(\d*\.?\d+)\s*(?:"|''|in|inch|inches)$/);
    if (m) return parseFloat(m[1]) / 12;
    m = t.match(/^(?:(\d*\.?\d+)\s*(?:'|ft|feet|foot))?\s*-?\s*(?:(\d*\.?\d+)\s*(?:"|''|in|inch|inches)?)?$/);
    if (m && (m[1] || m[2])) return parseFloat(m[1] || 0) + parseFloat(m[2] || 0) / 12;
    return null;
  }
  function fmtFtIn(ft) {
    const total = Math.round(Math.abs(ft) * 24) / 2, f = Math.floor(total / 12);   // to the nearest half inch
    const inch = Math.round((total - f * 12) * 10) / 10;
    return (ft < 0 ? '-' : '') + f + "'" + (inch ? inch + '"' : '');
  }
  const metric = U.size !== 'ftin';
  return {
    metric, label: U.sizeLabel || 'ft & in',
    // mm → '2'11.5"' / '900 mm' / '90 cm' / '35.4 in'
    fmt(mm) {
      if (mm === null || mm === undefined || isNaN(mm)) return '';
      if (!metric) return fmtFtIn(mm / MM_FT);
      const v = mm / MM_FT * U.perFoot;
      return (U.size === 'mm' ? Math.round(v) : Math.round(v * 10) / 10) + ' ' + U.size;
    },
    // typed text → mm (0 when it can't be read). A unit typed with the number wins (900mm, 90 cm, 2'6").
    parse(text) {
      const t = String(text ?? '').trim().toLowerCase().replace(/,/g, '');
      if (!t) return 0;
      const m = t.match(/^(\d*\.?\d+)\s*(mm|cm|m)$/);
      if (m) return parseFloat(m[1]) * ({mm: 1, cm: 10, m: 1000}[m[2]]);
      if (!metric || /['"]|ft|feet|foot|inch/.test(t)) { const f = parseFtIn(t); return f ? f * MM_FT : 0; }
      const n = parseFloat(t);
      return isNaN(n) ? 0 : n / U.perFoot * MM_FT;
    },
  };
})();
