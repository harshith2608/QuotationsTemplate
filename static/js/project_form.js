/**
 * Dynamic Project Form
 * Measurements are entered as Feet + Inches and converted to decimal feet for calculation.
 */

'use strict';

// ─── State ────────────────────────────────────────────────────────────────────
let itemRates = {};  // { 'wood|work': rate }
let roomCounter = 0;
const rooms = {};  // { roomKey: { name, items: { itemKey: { name, lengthFt, lengthIn, widthFt, widthIn, wood_type, work_type } } } }
let masterRooms = [];
let masterItems = [];
let priceList = [];           // [{name, price, unit}] — fittings & accessories (Admin → Rates)
let modalItemType = 'measured';
let modalPriceTouched = false;

// Material catalogue — injected by templates/projects/form.html from app/catalog.py
const CATALOG = window.KI_CATALOG || { combos: [], defaultWood: '', defaultWork: '' };
// This business's words: Room or Area, its own examples (app/business.py)
const BIZ = window.KI_BIZ || { section: 'Room', sections: 'Rooms', example: 'Living Room', interiors: true,
  item: 'Wardrobe', description: 'Making safety door with block board, both side laminate finish, including safety grill' };
// 'Material|Work Type'; materials with a single rate (e.g. Glass) have an empty work type: 'Glass|'
function splitCombo(value) {
  const i = (value || '').indexOf('|');
  return i < 0 ? [CATALOG.defaultWood, CATALOG.defaultWork] : [value.slice(0, i), value.slice(i + 1)];
}
function comboLabel(wood, work) { return work ? `${wood} – ${work}` : (wood || ''); }
const DEFAULT_COMBO = CATALOG.defaultWood + '|' + CATALOG.defaultWork;
// BOQ lines (turned on per business): a line with its own description, quantity, unit and rate; any item can
// also carry a description
const NOS_ON_RATE = !!CATALOG.nosOnRate;   // No's on an area line is a factor on the rate (1.25), not pieces
const NO_RATES = !!CATALOG.noRates;     // an employee who can't see rates (app/rate_access.py): rates hidden
const BOQ = !!CATALOG.boq;
// Priced by material: one-off work as a lump sum (a BOQ line with unit "lump sum": Pooja civil works ₹30,000…)
const LUMP = !!CATALOG.lumpSum;
// The description sits on its own full-width row under the item's row (the name column is too narrow for it)
function addDescRow(tr, ik, value, handler, before, after) {
  if (!BOQ && tr.classList.contains('item-row-fixed')) return;     // priced by material: measured items and lump sums
  const d = document.createElement('tr');
  d.className = 'ki-desc-row';
  d.id = 'item_descrow_' + ik;
  d.innerHTML = `<td colspan="7" class="pt-0">${before || ''}
      <textarea class="form-control form-control-sm ki-item-desc" id="item_desc_${ik}" rows="2" maxlength="2000"
                placeholder="Description (optional): specification, what's included…" oninput="autoGrow(this); ${handler}">${escHtml(value || '')}</textarea>
      <div class="ki-line-tools" id="item_tools_${ik}">${after || ''}</div>
    </td>`;
  tr.after(d);
  autoGrow(d.querySelector('textarea'));
}
const BOQ_SAVED = CATALOG.boqSaved || [];
function _findBoq(name) {
  const n = (name || '').trim().toLowerCase();
  return n ? BOQ_SAVED.find(b => b.name.toLowerCase() === n) : null;
}
// Item options (Admin → Rates → Item options): sections such as Finish and Board; a line that comes in a section gets
// a choice from it. The rate is the base options' rate × (1 + the chosen %s) + the chosen ₹ per unit
// (Laminate ₹1,800 → Acrylic +25% ₹2,250 → on Century Bond +₹400 ₹2,650). A line keeps its non-base choices as
// "Acrylic|Century Bond" (option names are unique across sections).
const OPT_SECS = (CATALOG.boqFinishes && CATALOG.boqFinishes.sections) || [];
const FINISHES = OPT_SECS.length ? CATALOG.boqFinishes : null;
function _optParts(str) { return String(str || '').split('|').map(s => s.trim()).filter(Boolean); }
function _optFind(name) {
  const key = (name || '').toLowerCase();
  for (let si = 0; si < OPT_SECS.length; si++) {
    const i = OPT_SECS[si].options.findIndex(o => o.name.toLowerCase() === key);
    if (i >= 0) return { si, opt: OPT_SECS[si].options[i], base: i === 0 };
  }
  return null;
}
function _optExtras(str) {
  let pct = 0, amt = 0;
  _optParts(str).forEach(p => { const f = _optFind(p); if (f && !f.base) { pct += f.opt.extra || 0; amt += f.opt.amount || 0; } });
  return { pct, amt };
}
function _optTag(o) {
  if (o.amount) return ` (${o.amount > 0 ? '+' : '−'}₹${Math.abs(o.amount).toLocaleString('en-IN')})`;
  return o.extra ? ` (${o.extra > 0 ? '+' : ''}${o.extra}%)` : '';
}
function sectionOptions(si, selected) {
  const sec = OPT_SECS[si];
  const sel = (selected || sec.base).toLowerCase();
  return sec.options.map(o => `<option value="${escHtml(o.name)}" ${o.name.toLowerCase() === sel ? 'selected' : ''}>${escHtml(o.name + _optTag(o))}</option>`).join('');
}
// Sections chosen per quotation (Admin → Rates: "Choose per quotation"): the quotation's default in each, at the top
// of the form. New lines start on it; changing it moves every line still on the old default (lines changed on their
// own keep theirs). Not stored: on editing, it's the choice most of the quotation's lines in that section have.
const quoteDefault = {};
function _quoteSecs() { return OPT_SECS.map((s, si) => ({ s, si })).filter(x => x.s.quote); }
function _visibleOptSelects(si) {
  return Array.from(document.querySelectorAll(`select[id^="item_opt_"][id$="_${si}"]`))
    .filter(el => !document.getElementById(el.id.replace('item_opt_', 'item_optrow_'))?.classList.contains('d-none'));
}
function initQuoteOptions() {
  const card = document.getElementById('quoteOptionsCard'), box = document.getElementById('quoteOptions');
  const secs = _quoteSecs();
  if (!card || !box || !secs.length) return;
  secs.forEach(({ s, si }) => {
    const counts = {};
    _visibleOptSelects(si).forEach(el => { counts[el.value] = (counts[el.value] || 0) + 1; });
    const top = Object.keys(counts).sort((a, b) => counts[b] - counts[a])[0];
    quoteDefault[si] = top || s.base;
  });
  box.innerHTML = secs.map(({ s, si }) => `<label class="form-label small fw-medium mb-1" for="quote_opt_${si}">${escHtml(s.name)}</label>
    <select class="form-select form-select-sm mb-2" id="quote_opt_${si}" onchange="onQuoteOption(${si})">${sectionOptions(si, quoteDefault[si])}</select>`).join('');
  card.classList.remove('d-none');
}
function onQuoteOption(si) {
  const el = document.getElementById('quote_opt_' + si);
  if (!el) return;
  const old = (quoteDefault[si] || OPT_SECS[si].base).toLowerCase();
  quoteDefault[si] = el.value;
  _visibleOptSelects(si).forEach(sel => {
    if (sel.value.toLowerCase() !== old) return;              // changed on its own: keeps it
    const m = sel.id.match(/^item_opt_(.+)_\d+$/), ik = m && m[1];
    const rk = Object.keys(rooms).find(k => rooms[k].items[ik]);
    if (!rk) return;
    sel.value = el.value;
    onBoqFinish(rk, ik);
  });
}
// A line just added from a saved one: the quotation's defaults for the sections it comes in, the rate moved to match
function applyQuoteDefaults(rk, ik) {
  const saved = _findBoq(document.getElementById('item_name_' + ik)?.value);
  if (!saved || !saved.sections) return;
  let any = false;
  _quoteSecs().forEach(({ s, si }) => {
    const sel = document.getElementById(`item_opt_${ik}_${si}`);
    if (sel && saved.sections.includes(s.name) && quoteDefault[si] && quoteDefault[si] !== s.base) { sel.value = quoteDefault[si]; any = true; }
  });
  if (any) onBoqFinish(rk, ik);
}
// The line's choices from its selects (non-base ones only), plus any kept from before (renamed or removed since)
function _lineChoices(ik, saved) {
  const wrap = document.getElementById('item_finishwrap_' + ik);
  if (!wrap) return '';
  const out = [];
  let any = false;
  OPT_SECS.forEach((sec, si) => {
    const el = document.getElementById(`item_opt_${ik}_${si}`), row = document.getElementById(`item_optrow_${ik}_${si}`);
    if (!el || !row) return;
    const chosen = el.value.toLowerCase() !== sec.base.toLowerCase() ? el.value : '';
    const show = !!((saved && (saved.sections || (saved.finish && si === 0 ? [sec.name] : [])).includes(sec.name)) || chosen);
    row.classList.toggle('d-none', !show);
    row.classList.toggle('d-flex', show);
    if (show) { any = true; if (chosen) out.push(chosen); }
  });
  const kept = _optParts(wrap.dataset.kept);
  wrap.classList.toggle('d-none', !(any || kept.length));
  return out.concat(kept).join('|');
}
// Photos on lines (turned on per business from the console): a small "Photo" button under the item's name; the photo
// is made smaller in the browser (phone photos are several MB), uploaded at once, and the line keeps its id
const PHOTOS = !!CATALOG.itemImages;
const itemPhotos = {};                       // ik → image id
function photoUrl(id) { return (CATALOG.imageUrl || '/item-images/0').replace(/0$/, String(id)); }
function addPhotoControl(rk, ik) {
  if (!PHOTOS && !itemPhotos[ik]) return;
  // on the line under the description (full width) when the item has one, else under the name
  const td = document.getElementById('item_tools_' + ik) || document.querySelector(`#item_row_${ik} > td`);
  if (!td || document.getElementById('item_photo_' + ik)) return;
  const d = document.createElement('div');
  d.className = 'ki-photo';
  d.id = 'item_photo_' + ik;
  td.appendChild(d);
  renderPhoto(rk, ik);
}
function setPhoto(rk, ik, id) {
  if (!id) return;
  itemPhotos[ik] = id;
  addPhotoControl(rk, ik);
  renderPhoto(rk, ik);
}
function renderPhoto(rk, ik) {
  const d = document.getElementById('item_photo_' + ik);
  if (!d) return;
  const id = itemPhotos[ik];
  d.innerHTML = id
    ? `<a href="${photoUrl(id)}" target="_blank" rel="noopener" title="Open the photo"><img src="${photoUrl(id)}" alt="Photo of the item"></a>
       <button type="button" class="btn btn-link btn-sm p-0 text-danger small" onclick="removePhoto('${rk}','${ik}')">Remove photo</button>`
    : (PHOTOS ? `<label class="btn btn-link btn-sm p-0 small ki-photo-add me-2 text-nowrap" title="Upload a new photo for this item (optional)">
           <i class="bi bi-camera"></i> New photo<input type="file" accept="image/*" class="d-none" onchange="uploadPhoto('${rk}','${ik}', this)"></label>
         <button type="button" class="btn btn-link btn-sm p-0 small ki-photo-add text-nowrap" onclick="openPhotoLibrary('${rk}','${ik}')"
                 title="Use a photo you've added before"><i class="bi bi-images"></i> My photos</button>` : '');
}
// Workshop (app/workshop.py): a carpentry line's inside design: doors, shelves, drawers, hanging rod, drawn to scale
// (static/js/cabdesign.js). Kept per line (ik → design, sizes in mm) and saved with it; the quotation's Cut list works
// out every part from it. The cabinet is the line's Width × Height (swap: "Height is the width"); No's is how many.
// (Designs saved before Height had hw unset: their swap meant the other way round, and they are turned on opening.)
const WS = CATALOG.workshop || null;
const itemDesigns = {};                      // ik → design
// Lines the Design link shows on: carpentry by its name (a line with a design keeps it whatever its name)
const CARPENTRY = /wardrobe|almirah|closet|cupboard|kitchen|cabinet|\bunit\b|loft|\btv\b|vanity|shoe|crockery|shel(f|ves)|bookcase|storage|study|dress|console|chest|drawer|pantry|\bbar\b|mandir|pooja|puja|\bbed\b|bedside|side table|rack|showcase|cabinetry|carpentry|modular/i;
let _dsg = null;                             // the open design: {rk, ik, cd}
function _lineSize(rk, ik) {                 // [length, width] of a line in mm (0 when not typed)
  const item = rooms[rk] && rooms[rk].items[ik];
  if (!item) return [0, 0];
  const ft = item.type === 'boq' ? [item.length || 0, item.width || 0]
    : [ftInToDecimal(item.lengthFt || 0, item.lengthIn || 0), ftInToDecimal(item.widthFt || 0, item.widthIn || 0)];
  return ft.map((v) => (v || 0) * 304.8);
}
function _designSummary(d) {
  const secs = (d && d.layout && d.layout.sections) || [];
  const bits = secs.length > 1 ? [secs.length + ' sections'] : [];
  [['doors', 'door', 'doors'], ['drawers', 'drawer', 'drawers'], ['shelves', 'shelf', 'shelves']].forEach(([k, a, b]) => {
    const n = secs.reduce((t, x) => t + (x[k] || 0), 0); if (n) bits.push(n + ' ' + (n === 1 ? a : b)); });
  const rods = secs.filter((x) => x.rod).length;
  if (rods) bits.push(rods + ' hanging rod' + (rods > 1 ? 's' : ''));
  return (d && d.type ? d.type + ': ' : '') + (bits.join(' · ') || 'nothing inside yet');
}
function addDesignControl(rk, ik) {
  if (!WS && !itemDesigns[ik]) return;
  const td = document.getElementById('item_tools_' + ik) || document.querySelector(`#item_row_${ik} > td`);
  if (!td || document.getElementById('item_design_' + ik)) return;
  const d = document.createElement('div');
  d.className = 'ki-design small';
  d.id = 'item_design_' + ik;
  td.appendChild(d);
  renderDesign(rk, ik);
  const nm = document.getElementById('item_name_' + ik), un = document.getElementById('item_unit_' + ik);
  [nm, un].forEach((x) => x && x.addEventListener('change', () => renderDesign(rk, ik)));
  if (nm) nm.addEventListener('input', () => renderDesign(rk, ik));
}
function setDesign(rk, ik, design) {
  if (!design) return;
  itemDesigns[ik] = design;
  addDesignControl(rk, ik);
  renderDesign(rk, ik);
}
function renderDesign(rk, ik) {
  const el = document.getElementById('item_design_' + ik);
  if (!el) return;
  const d = itemDesigns[ik];
  const item = rooms[rk] && rooms[rk].items[ik];
  const name = (document.getElementById('item_name_' + ik) || {}).value || (item && item.name) || '';
  const area = !item || item.type !== 'boq' || /sq|ft2|m2|area/i.test(item.unit || '');   // BOQ: area lines only
  el.innerHTML = d
    ? `<button type="button" class="btn btn-link btn-sm p-0 small text-nowrap" onclick="openDesign('${rk}','${ik}')" title="Change the inside design">
         <i class="bi bi-bounding-box"></i> ${escHtml(_designSummary(d))}</button>`
    : (WS && area && CARPENTRY.test(name) ? `<button type="button" class="btn btn-link btn-sm p-0 small ki-photo-add text-nowrap" onclick="openDesign('${rk}','${ik}')"
         title="Doors, shelves, drawers and hanging space, drawn to scale: the workshop's cut list is worked out from it"><i class="bi bi-bounding-box"></i> Design</button>` : '');
}
function _guessType(name) {
  const n = (name || '').toLowerCase(), t = WS.types;
  const pick = (re) => t.find((x) => re.test(x.toLowerCase()));
  return (/wardrobe|almirah|closet/.test(n) && pick(/wardrobe/)) || (/loft/.test(n) && pick(/loft/))
    || (/tv|entertainment|open/.test(n) && pick(/tv|open/)) || (/vanity/.test(n) && pick(/vanity/))
    || (/kitchen|base|bottom|sink/.test(n) && pick(/base/)) || (/wall|top|upper|overhead/.test(n) && pick(/wall/))
    || (/tall|pantry/.test(n) && pick(/tall/)) || t[0] || '';
}
function _dsgCfg() {
  const type = document.getElementById('dsg_type').value, swap = document.getElementById('dsg_swap').checked;
  let [a, b] = _lineSize(_dsg.rk, _dsg.ik);   // [height, width] as typed
  if (!swap) [a, b] = [b, a];                  // the cabinet: W = the line's Width, H = its Height
  return {W: a, H: b, type, style: WS.styles[type] || {top: 'Full', drawers: 'Internal'}, cut: WS.cut, u: 1,
          snap: WSU.metric ? 5 : 12.7, back: document.getElementById('dsg_back').value === '1',
          fmt: WSU.fmt, parseW: WSU.parse};
}
function openDesign(rk, ik) {
  if (!WS) return;
  const item = rooms[rk] && rooms[rk].items[ik];
  const d = itemDesigns[ik] || null;
  const typeSel = document.getElementById('dsg_type');
  const type = d && WS.types.includes(d.type) ? d.type : _guessType(item && item.name);
  typeSel.innerHTML = WS.types.map((t) => `<option ${t === type ? 'selected' : ''}>${escHtml(t)}</option>`).join('');
  document.getElementById('dsg_title').textContent = 'Design the inside' + (item && item.name ? ': ' + item.name : '');
  _dsgDepth(d && d.depth ? d.depth : (WS.depths[type] || 600));
  document.getElementById('dsg_back').value = d && d.back === false ? '0' : '1';
  document.getElementById('dsg_exposed').value = String((d && d.exposed) || 0);
  document.getElementById('dsg_swap').checked = !!(d && (d.hw ? d.swap : !d.swap));   // older designs: the other way
  document.getElementById('dsg_remove').classList.toggle('d-none', !d);
  // a fresh element each time: the last designer's listeners stay on the old one (they would redraw its old state)
  const old = document.getElementById('dsg_cd'), root = old.cloneNode(false);
  root.className = '';
  old.replaceWith(root);
  _dsg = {rk, ik, cd: CabDesign(root, {editable: true, onChange: _dsgCheck})};
  _dsgSize();
  const cfg = _dsgCfg();
  _dsg.cd.set(cfg, d ? {layout: d.layout} : {shutters: 0, drawers: 0, shelves: 0});
  if (!d && cfg.W > 0 && cfg.H > 0) _dsg.cd.idea(0);       // a new design starts from the kind's first idea
  _dsgCheck();
  bootstrap.Modal.getOrCreateInstance(document.getElementById('designModal')).show();
}
function _dsgDepth(mm) {            // shown in the business's unit; kept exact (600 mm stays 600) unless retyped
  const el = document.getElementById('dsg_depth');
  el.value = WSU.fmt(mm); el.dataset.mm = mm; el.dataset.shown = el.value;
}
function _dsgDepthMm() {
  const el = document.getElementById('dsg_depth');
  return el.value === el.dataset.shown ? +el.dataset.mm : WSU.parse(el.value);
}
function _dsgSize() {
  const [a, b] = _lineSize(_dsg.rk, _dsg.ik), swap = document.getElementById('dsg_swap').checked;
  const w = swap ? a : b, h = swap ? b : a;
  document.getElementById('dsg_size').textContent = w > 0 && h > 0
    ? `${WSU.fmt(w)} wide × ${WSU.fmt(h)} high${swap ? ' (the line\'s Height is the width)' : ''}`
    : 'Type the line\'s size first (its Height and Width).';
}
function _dsgValue() {
  const v = _dsg.cd.value();
  const layout = v.layout || {sections: [{w: null, doors: v.shutters, shelves: v.shelves, drawers: v.drawers, rod: false,
                                          drawer_heights: v.drawer_heights || ''}]};
  return {type: document.getElementById('dsg_type').value, depth: _dsgDepthMm() || null,
          back: document.getElementById('dsg_back').value === '1', exposed: +document.getElementById('dsg_exposed').value || 0,
          swap: document.getElementById('dsg_swap').checked, hw: true, layout};
}
let _dsgTimer = null;
function _dsgCheck() {               // parts and hardware for what is drawn, and anything that doesn't fit (the server's rules)
  clearTimeout(_dsgTimer);
  _dsgTimer = setTimeout(async () => {
    if (!_dsg) return;
    const cfg = _dsgCfg(), info = document.getElementById('dsg_info');
    try {
      const csrf = (document.querySelector('input[name="csrf_token"]') || {}).value || '';
      const r = await fetch(WS.checkUrl, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                                          body: JSON.stringify({width: cfg.W, height: cfg.H, design: _dsgValue()})});
      const j = await r.json();
      const lines = [j.summary, ...(j.notes || [])].filter(Boolean);
      info.innerHTML = lines.map((l, i) => i === 0 && j.summary ? `<div class="text-muted">${escHtml(l)}</div>` : `<div class="text-warning-emphasis">${escHtml(l)}</div>`).join('');
    } catch (e) { info.textContent = ''; }
  }, 300);
}
function saveDesign() {
  if (!_dsg) return;
  const v = _dsgValue();
  if (!v.depth) { document.getElementById('dsg_depth').classList.add('is-invalid'); return; }
  document.getElementById('dsg_depth').classList.remove('is-invalid');
  setDesign(_dsg.rk, _dsg.ik, v);
  bootstrap.Modal.getInstance(document.getElementById('designModal'))?.hide();
  if (typeof scheduleDraftSave === 'function') scheduleDraftSave();
}
function removeDesign() {
  if (!_dsg || !confirm('Remove the inside design of this line? The price stays as it is.')) return;
  delete itemDesigns[_dsg.ik];
  renderDesign(_dsg.rk, _dsg.ik);
  bootstrap.Modal.getInstance(document.getElementById('designModal'))?.hide();
}
document.addEventListener('DOMContentLoaded', () => {
  if (!WS) return;
  ['dsg_type', 'dsg_back', 'dsg_swap'].forEach((id) => document.getElementById(id).addEventListener('change', () => {
    if (id === 'dsg_type') _dsgDepth(WS.depths[document.getElementById('dsg_type').value] || _dsgDepthMm() || 600);
    _dsgSize(); _dsg.cd.set(_dsgCfg()); _dsgCheck();
  }));
  ['dsg_depth', 'dsg_exposed'].forEach((id) => document.getElementById(id).addEventListener('change', _dsgCheck));
});
// Your cost on each line (console: per business; admins, and staff the admin allows; never printed): per area unit for
// a measured item, per unit for the others. Empty = the cost from Admin → Costs & profit (shown as the placeholder).
const COSTS = CATALOG.itemCosts || null;
const itemCosts = {};                        // ik → typed cost ('' = use Costs & profit)
let _costTotal = 0, _costMissing = 0;
function _lineAmount(item) {
  if (item.type === 'fixed' || item.type === 'boq') return item.tbc ? 0 : (item.quantity || 0) * (item.unit_price || 0);
  return (item.area || 0) * (itemRates[priceKey(item.wood_type, item.work_type, item.plywood)] || 0);
}
function _defaultCost(item) {                // per unit / per area unit, or null
  if (!COSTS) return null;
  const name = (item.name || '').toLowerCase();
  if (item.type === 'boq' && COSTS.lines && COSTS.lines[name] !== undefined) return _optCost(COSTS.lines[name], item.finish);
  const v = (item.type === 'fixed' || item.type === 'boq')
    ? COSTS.fittings[name]
    : COSTS.materials[priceKey(item.wood_type, item.work_type, item.plywood)];
  return v === undefined ? null : v;
}
// Your item's cost in its item options: each option's extra cost (Costs & profit), else its price extra
function _optCost(base, finish) {
  let pct = 0, amt = 0;
  _optParts(finish).forEach(p => {
    const f = _optFind(p);
    if (!f || f.base) return;
    const c = f.opt.cost;
    if (f.opt.amount) amt += (c === null || c === undefined) ? f.opt.amount : c;
    else pct += (c === null || c === undefined) ? (f.opt.extra || 0) : c;
  });
  return Math.max(Math.round((base * (1 + pct / 100) + amt) * 100) / 100, 0);
}
function _lineCost(item, ik) {               // ₹ for the whole line, or null (no cost known)
  const typed = itemCosts[ik];
  const c = (typed !== undefined && typed !== '') ? parseFloat(typed) : _defaultCost(item);
  if (c === null || isNaN(c)) return null;
  if (item.type === 'fixed' || item.type === 'boq') return (item.quantity || 0) * c;
  return (item.area || 0) * UNITS.areaFactor * c;
}
// Depth on lines (console: per business): printed on the quotation beside the size, never part of the area
const DEPTH_ON = !!CATALOG.depthOn;
const itemDepths = {};                       // ik → depth in feet
function addDepthControl(rk, ik) {
  if (!DEPTH_ON && !itemDepths[ik]) return;  // (a depth already typed stays editable if it's turned off later)
  const td = document.getElementById('item_tools_' + ik) || document.querySelector(`#item_row_${ik} > td`);
  if (!td || document.getElementById('item_depthbox_' + ik)) return;
  const has = !!itemDepths[ik], v = decimalToFtIn(itemDepths[ik] || 0);
  const d = document.createElement('div');
  d.className = 'ki-depth d-flex flex-wrap align-items-center gap-1 small mt-1';
  d.id = 'item_depthbox_' + ik;
  d.innerHTML = `<label class="text-muted text-nowrap mb-0" for="item_dft_${ik}"
        title="Printed on the quotation beside the size; not used in the ${escHtml(UNITS.areaLabel)}">Depth</label>
    <div class="input-group input-group-sm" style="width:auto">
      <input type="number" class="form-control text-center px-1" id="item_dft_${ik}" placeholder="0" min="0" max="999" step="1"
             value="${has ? v.ft : ''}" oninput="onDepthField('${ik}')" style="max-width:52px" title="Feet">
      <span class="input-group-text px-1 small text-muted">ft</span>
      <input type="number" class="form-control text-center px-1" id="item_din_${ik}" placeholder="0" min="0" max="11" step="1"
             value="${has ? v.inch : ''}" oninput="onDepthField('${ik}')" style="max-width:52px" title="Inches (0–11)">
      <span class="input-group-text px-1 small text-muted">in</span>
    </div><span class="text-muted">optional</span>`;
  td.appendChild(d);
  applyUnitInputs(d);
}
function setDepth(rk, ik, ft) {
  if (!(ft > 0)) return;
  itemDepths[ik] = ft;
  addDepthControl(rk, ik);
}
function onDepthField(ik) {
  const inEl = document.getElementById('item_din_' + ik);
  if (inEl && parseInt(inEl.value) > 11) inEl.value = 11;
  const ft = ftInToDecimal(parseFloat(document.getElementById('item_dft_' + ik)?.value) || 0, parseFloat(inEl?.value) || 0);
  if (ft > 0) itemDepths[ik] = Math.round(ft * 10000) / 10000; else delete itemDepths[ik];
  if (typeof scheduleDraftSave === 'function') scheduleDraftSave();
}
function addCostControl(rk, ik) {
  if (!COSTS) return;
  const td = document.getElementById('item_tools_' + ik) || document.querySelector(`#item_row_${ik} > td`);
  if (!td || document.getElementById('item_costbox_' + ik)) return;
  const item = (rooms[rk] || { items: {} }).items[ik] || {};
  const per = (item.type === 'fixed' || item.type === 'boq') ? 'per unit' : UNITS.rateLabel;
  const d = document.createElement('div');
  d.className = 'ki-cost d-flex flex-wrap align-items-center gap-1 small';
  d.id = 'item_costbox_' + ik;
  d.innerHTML = `<span class="text-muted text-nowrap" title="What this costs you. Only you see it, never your customer.">
      <i class="bi bi-eye-slash"></i> Your cost</span>
    <div class="input-group input-group-sm" style="width:118px">
      <span class="input-group-text px-1 small text-muted">₹</span>
      <input type="number" class="form-control text-end px-1" id="item_cost_${ik}" min="0" step="any"
             value="${escHtml(itemCosts[ik] !== undefined ? String(itemCosts[ik]) : '')}"
             oninput="onCostField('${ik}')" title="Your cost ${escHtml(per)} (empty: from Costs &amp; profit)">
    </div>
    <span class="text-muted text-nowrap" id="item_costper_${ik}">${escHtml(per)}</span>
    <span class="text-nowrap ms-1" id="item_profit_${ik}"></span>`;
  td.appendChild(d);
  _renderLineCost(rk, ik, item);
}
function setCost(ik, value) {
  if (value === undefined || value === null) return;
  itemCosts[ik] = value;
  const el = document.getElementById('item_cost_' + ik);
  if (el) el.value = value;
}
function onCostField(ik) {
  const el = document.getElementById('item_cost_' + ik);
  itemCosts[ik] = el ? el.value.trim() : '';
  recalcAll();
}
function _renderLineCost(rk, ik, item) {
  const el = document.getElementById('item_profit_' + ik);
  if (!el) return;
  const per = document.getElementById('item_costper_' + ik);
  if (per) per.textContent = (item.type === 'fixed' || item.type === 'boq') ? 'per unit' : UNITS.rateLabel;
  const input = document.getElementById('item_cost_' + ik);
  const def = _defaultCost(item);
  if (input) input.placeholder = def === null ? '' : String(def);
  const cost = _lineCost(item, ik);
  if (cost === null) { el.innerHTML = '<span class="text-muted">no cost yet</span>'; return; }
  const p = _lineAmount(item) - cost;
  const r = v => '₹' + Math.round(v).toLocaleString('en-IN');
  el.innerHTML = `<span class="text-muted">cost ${r(cost)} ·</span> <span class="fw-semibold ${p >= 0 ? 'text-success' : 'text-danger'}">profit ${r(p)}</span>`;
}
function renderProfit(finalTotal) {
  const box = document.getElementById('profit-estimate');
  if (!box || !COSTS) return;
  const selling = finalTotal / (COSTS.gstDivisor || 1);
  if (!_costTotal && !selling) { box.innerHTML = ''; return; }
  const p = selling - _costTotal;
  const r = v => '₹' + Math.round(v).toLocaleString('en-IN');
  box.innerHTML = `<div class="d-flex justify-content-between small"><span class="text-muted"><i class="bi bi-eye-slash me-1"></i>Your cost</span><span>${r(_costTotal)}</span></div>
    <div class="d-flex justify-content-between"><span class="fw-semibold">Profit${COSTS.gstDivisor > 1 ? ' (before GST)' : ''}</span>
      <span class="fw-bold ${p >= 0 ? 'text-success' : 'text-danger'}">${r(p)}${selling ? ` <span class="small">(${(p / selling * 100).toFixed(1)}%)</span>` : ''}</span></div>
    ${_costMissing ? `<div class="small text-warning-emphasis">${_costMissing} item${_costMissing === 1 ? '' : 's'} without a cost (counted as zero)</div>` : ''}`;
}

// "My photos": pick a photo added before (any quotation of this business), searched by the item it was used on
let _photoLib = null, _photoFor = null;
async function openPhotoLibrary(rk, ik) {
  _photoFor = [rk, ik];
  let modal = document.getElementById('photoLibModal');
  if (!modal) {
    modal = document.createElement('div');
    modal.className = 'modal fade'; modal.id = 'photoLibModal'; modal.tabIndex = -1;
    modal.innerHTML = `<div class="modal-dialog modal-dialog-centered modal-dialog-scrollable modal-lg"><div class="modal-content">
        <div class="modal-header ki-card-header py-2"><h6 class="modal-title fw-bold mb-0"><i class="bi bi-images me-2"></i>My photos</h6>
          <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal" aria-label="Close"></button></div>
        <div class="modal-body">
          <input type="search" class="form-control form-control-sm mb-3" id="photoLibSearch" placeholder="Search by item, e.g. ${escHtml(BIZ.item)}"
                 oninput="renderPhotoLibrary()" autocomplete="off">
          <div class="ki-photo-lib" id="photoLibGrid"><div class="small text-muted">Loading your photos…</div></div>
        </div></div></div>`;
    document.body.appendChild(modal);
  }
  const search = document.getElementById('photoLibSearch');
  const nameNow = document.getElementById('item_name_' + ik)?.value.trim() || '';
  if (search) search.value = '';
  bootstrap.Modal.getOrCreateInstance(modal).show();
  if (_photoLib === null) {
    try { _photoLib = (await (await fetch(CATALOG.imageLibrary, { headers: { 'Accept': 'application/json' } })).json()).photos || []; }
    catch (e) { _photoLib = []; }
  }
  // Photos already used on an item with this name come first
  const n = nameNow.toLowerCase();
  if (n) _photoLib.sort((a, b) => (b.names.some(x => x.toLowerCase() === n) ? 1 : 0) - (a.names.some(x => x.toLowerCase() === n) ? 1 : 0));
  renderPhotoLibrary();
}
function renderPhotoLibrary() {
  const grid = document.getElementById('photoLibGrid');
  if (!grid) return;
  const q = (document.getElementById('photoLibSearch')?.value || '').trim().toLowerCase();
  const list = (_photoLib || []).filter(p => !q || p.names.some(x => x.toLowerCase().includes(q)));
  if (!(_photoLib || []).length) { grid.innerHTML = '<div class="small text-muted">No photos yet. Use <strong>New</strong> to add the first one.</div>'; return; }
  if (!list.length) { grid.innerHTML = '<div class="small text-muted">No photo used on an item like that yet.</div>'; return; }
  grid.innerHTML = list.map(p => `<button type="button" class="ki-photo-pick" onclick="pickLibraryPhoto(${p.id})"
        title="${escHtml(p.names.join(', ') || 'Not on a quotation yet')}">
      <img src="${p.url}" alt="" loading="lazy"><span>${escHtml(p.names[0] || 'Not used yet')}</span></button>`).join('');
}
function pickLibraryPhoto(id) {
  if (!_photoFor) return;
  const [rk, ik] = _photoFor;
  setPhoto(rk, ik, id);
  bootstrap.Modal.getInstance(document.getElementById('photoLibModal'))?.hide();
}
function removePhoto(rk, ik) { delete itemPhotos[ik]; renderPhoto(rk, ik); }
// Phone photos: made at most 1600 px and JPEG before upload (the server makes its own smaller copy)
async function _shrinkPhoto(file) {
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const c = document.createElement('canvas');
    c.width = Math.round(bmp.width * scale); c.height = Math.round(bmp.height * scale);
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(bmp, 0, 0, c.width, c.height);
    const blob = await new Promise(res => c.toBlob(res, 'image/jpeg', 0.88));
    return blob || file;
  } catch (e) { return file; }                // the browser can't read it: the server says why
}
async function uploadPhoto(rk, ik, input) {
  const file = input.files && input.files[0];
  const d = document.getElementById('item_photo_' + ik);
  if (!file || !d) return;
  d.innerHTML = '<span class="small text-muted">Adding photo…</span>';
  const fd = new FormData();
  fd.append('photo', await _shrinkPhoto(file), 'photo.jpg');
  let msg = "Couldn't add the photo. Please try again.";
  try {
    const csrf = (document.querySelector('input[name="csrf_token"]') || {}).value || '';
    const r = await fetch(CATALOG.imageUpload, { method: 'POST', headers: { 'X-CSRFToken': csrf }, body: fd });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.id) {
      setPhoto(rk, ik, j.id);
      if (_photoLib) _photoLib.unshift({ id: j.id, url: j.url, names: [document.getElementById('item_name_' + ik)?.value.trim() || ''].filter(Boolean) });
      return;
    }
    if (j.error) msg = j.error;
  } catch (e) {}
  renderPhoto(rk, ik);
  alert(msg);
}
let modalBoqTouched = false;      // the user typed a description/unit/rate: picking a saved line doesn't overwrite them
const BOQ_UNITS = (CATALOG.boqUnits && CATALOG.boqUnits.length) ? CATALOG.boqUnits
  : ['sqft', 'rft', 'nos', 'point', 'sq m', 'rmt', 'set', 'lump sum'];
function unitOptions(selected) {
  const list = BOQ_UNITS.slice();
  if (selected && !list.includes(selected)) list.push(selected);       // a unit typed before (or saved) stays
  return list.map(u => `<option value="${escHtml(u)}" ${u === (selected || 'nos') ? 'selected' : ''}>${escHtml(u)}</option>`).join('');
}
// Sizes on BOQ lines: an area unit takes length × width (× No's), a running unit takes length (× No's); typed in the
// business's size unit (Settings → Units), kept in feet like every size
const AREA_U = { 'sqft': 1, 'sq m': 0.09290304 }, LEN_U = { 'rft': 1, 'rmt': 0.3048 };
function sizeMode(unit) { return unit in AREA_U ? 'area' : unit in LEN_U ? 'length' : null; }
function cleanCount(raw, unit) {
  if (NOS_ON_RATE && unit in AREA_U) { const f = parseFloat(raw); return f > 0 ? Math.min(Math.round(f * 1000) / 1000, 999) : 1; }
  return Math.min(Math.max(parseInt(raw, 10) || 1, 1), 999);
}
function qtyFromSize(unit, l, w, n) {
  n = cleanCount(n, unit);
  if (unit in AREA_U) return Math.round(l * w * n * AREA_U[unit] * 100) / 100;
  if (unit in LEN_U) return Math.round(l * n * LEN_U[unit] * 100) / 100;
  return null;
}
function sizeInputs(prefix, which, ftIn, handler) {
  return `<div class="input-group input-group-sm" style="width:auto">
      <input type="number" class="form-control text-center px-1" id="${prefix}_${which}ft" min="0" max="999" step="1"
             value="${ftIn && (ftIn.ft || ftIn.inch) ? ftIn.ft : ''}" oninput="${handler}" style="max-width:56px" title="Feet">
      <span class="input-group-text px-1 small text-muted">ft</span>
      <input type="number" class="form-control text-center px-1" id="${prefix}_${which}in" min="0" max="11" step="1"
             value="${ftIn && (ftIn.ft || ftIn.inch) ? ftIn.inch : ''}" oninput="${handler}" style="max-width:52px" title="Inches (0–11)">
      <span class="input-group-text px-1 small text-muted">in</span>
    </div>`;
}
// The Size strip: "Size  L [ ] × W [ ] × No's [ ]  = 168 sqft" (prefix: 'boq_<ik>' in a row, 'modal_boq' in the window)
function sizeStrip(prefix, l, w, n, handler) {
  const L = l ? decimalToFtIn(l) : null, W = w ? decimalToFtIn(w) : null;
  return `<div class="ki-boq-size d-flex flex-wrap align-items-center gap-2 mb-1 d-none" id="${prefix}_size">
      <span class="small fw-semibold text-muted">Size</span>
      <span class="small text-muted">Height</span>${sizeInputs(prefix, 'l', L, handler)}
      <span class="ki-size-w d-flex align-items-center gap-2"><span class="small text-muted">× Width</span>${sizeInputs(prefix, 'w', W, handler)}</span>
      <span class="small text-muted">× No's</span>
      <input type="number" class="form-control form-control-sm text-center px-1" id="${prefix}_cnt" min="${NOS_ON_RATE ? '0.01' : '1'}" max="999" step="${NOS_ON_RATE ? 'any' : '1'}"
             value="${n && n !== 1 ? n : 1}" oninput="${handler}" style="width:64px"
             title="${NOS_ON_RATE ? 'Identical pieces (a factor on the rate on area lines, e.g. 1.25)' : 'Identical pieces'}">
      <span class="small fw-semibold text-primary" id="${prefix}_sizeqty"></span>
      <span class="small text-muted" id="${prefix}_sizehint">or leave empty and type the quantity</span>
    </div>`;
}
// Reads a Size strip and sets the quantity: {mode, length, width, count, qty} (qty null = typed by hand)
function applySize(prefix, unit, qtyEl) {
  const strip = document.getElementById(prefix + '_size');
  const mode = sizeMode(unit);
  if (strip) {
    strip.classList.toggle('d-none', !mode);
    strip.querySelector('.ki-size-w')?.classList.toggle('d-none', mode !== 'area');
  }
  const val = id => parseFloat(document.getElementById(prefix + id)?.value) || 0;
  const length = ftInToDecimal(val('_lft'), val('_lin')), width = ftInToDecimal(val('_wft'), val('_win'));
  const count = cleanCount(document.getElementById(prefix + '_cnt')?.value, unit);
  const sized = !!mode && length > 0 && (mode === 'length' || width > 0);
  const qty = sized ? qtyFromSize(unit, length, width, count) : null;
  // No's on the rate (area lines): here the calculated area (measured × No's, what the amount is on); the PDF, page,
  // link and WhatsApp show the measured area at the rate × No's
  const onRate = NOS_ON_RATE && mode === 'area' && count !== 1;
  const measured = sized && onRate ? qtyFromSize(unit, length, width, 1) : qty;
  const out = document.getElementById(prefix + '_sizeqty'), hint = document.getElementById(prefix + '_sizehint');
  if (out) out.textContent = sized ? `= ${qty.toLocaleString('en-IN')} ${unit}`
    + (onRate ? ` (${measured.toLocaleString('en-IN')} × ${count}; the PDF shows ${measured.toLocaleString('en-IN')} ${unit})` : '') : '';
  if (hint) hint.classList.toggle('d-none', sized);
  if (qtyEl && unit !== 'lump sum') {
    if (sized) qtyEl.value = qty;
    qtyEl.readOnly = sized;
    qtyEl.classList.toggle('bg-light', sized);
  }
  return { mode, length: sized ? length : 0, width: sized && mode === 'area' ? width : 0, count: sized ? count : 1, qty };
}
// The quantity a BOQ line is priced on: its size's (with No's on the rate, area × No's), else as typed
function boqQty(size, qtyEl) {
  return size && size.qty != null ? size.qty : (parseFloat(qtyEl?.value) || 0);
}

// Lump sum: one amount, so the quantity is 1 and locked
function syncLumpSum(unitEl, qtyEl) {
  if (!unitEl || !qtyEl) return;
  const lump = unitEl.value === 'lump sum';
  if (lump) qtyEl.value = 1;
  qtyEl.readOnly = lump;
  qtyEl.classList.toggle('bg-light', lump);
}
// Column headers follow what the room holds: sizes for measured items, Qty / Unit / Rate for priced lines
function updateRoomHeader(rk, hasMeasured, hasPriced) {
  const card = document.getElementById('room_card_' + rk);
  if (!card) return;
  const th = c => card.querySelector('thead .h-' + c);
  if (!th('c1')) return;
  if (!th('c1').dataset.measured) ['c1', 'c2', 'c3', 'c4', 'c5'].forEach(c => { th(c).dataset.measured = th(c).textContent; });
  const m = c => th(c).dataset.measured;
  const RATE = '<span class="ki-unit-rate">Rate (₹)</span>';      // (hidden with Hide rates while making quotations)
  const priced = { c1: 'Qty', c2: 'Unit', c3: NO_RATES ? '' : RATE, c4: 'Type', c5: NO_RATES ? '' : 'Amount' };
  if (!hasMeasured && !hasPriced && CATALOG.byItem) hasPriced = true;   // empty, priced by item: its lines' columns
  ['c1', 'c2', 'c3', 'c4', 'c5'].forEach(c => {
    const label = priced[c] === RATE ? priced[c] : escHtml(priced[c]);
    th(c).innerHTML = hasPriced && !hasMeasured ? label
      : hasPriced ? `${escHtml(m(c))} <span class="${priced[c] === RATE ? 'ki-unit-rate' : ''}">/ ${label}</span>` : escHtml(m(c));
  });
  const was = card.classList.contains('ki-priced-only');
  card.classList.toggle('ki-priced-only', hasPriced && !hasMeasured);   // no Type column, more room for name and rate
  card.classList.toggle('ki-mixed', hasPriced && hasMeasured);           // two-part headers wrap
  if (was !== card.classList.contains('ki-priced-only')) updateRoomDescriptionLabel(rk);
}
function autoGrow(el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 240) + 'px'; }
function descOf(ik) { const el = document.getElementById('item_desc_' + ik); return el ? el.value.trim() : ''; }

// ─── Plywood pricing ──────────────────────────────────────────────────────────
// Rates are for the business's default plywood. A plywood material on another plywood has its own rate under the key
// 'Material|Work|Plywood' (sent by the server in itemRates). The quotation picks a plywood; an item can use its own.
const PLY = window.KI_PLYWOOD || { enabled: false, default: null, materials: [], options: [] };
function quotationPly() {
  const r = document.querySelector('input[name="plywood"]:checked');
  return r ? r.value : PLY.default;
}
function usesPly(wood) { return PLY.enabled && PLY.materials.includes(wood); }
function priceKey(wood, work, itemPly) {
  const base = `${wood}|${work || ''}`;
  const eff = itemPly || quotationPly();
  if (!usesPly(wood) || !eff || eff === PLY.default || !PLY.options.some(o => o.name === eff)) return base;
  return `${base}|${eff}`;
}
function parseKey(key) {                      // 'Material|Work|Plywood' → [wood, work, plywood|null]
  const p = (key || '').split('|');
  return [p[0], p[1] || '', p[2] || null];
}
function keyLabel(key) {
  const [wood, work, ply] = parseKey(key);
  let label = comboLabel(wood, work);
  if (ply) label += ' · ' + ply;
  else if (usesPly(wood) && PLY.default) label += ' · ' + PLY.default;    // same naming as the PDFs
  return label;
}
function plyOptions(selected, wood) {
  // '' = follow the quotation's plywood
  const q = quotationPly();
  let html = `<option value="">Quotation's plywood${q ? ' (' + escHtml(q) + ')' : ''}</option>`;
  PLY.options.forEach(o => {
    if (!o.active && o.name !== selected) return;
    const d = Math.round(o.delta / UNITS.areaFactor * 100) / 100;          // per the business's area unit
    const diff = o.name === PLY.default ? '' : (d ? ` (${d > 0 ? '+' : ''}${d} ₹${UNITS.rateLabel})` : '');
    html += `<option value="${escHtml(o.name)}" ${o.name === selected ? 'selected' : ''}>${escHtml(o.name)}${diff}</option>`;
  });
  return html;
}
function onQuotationPlywood() {
  // Refresh the "Quotation's plywood (…)" wording in every item picker, then re-price
  document.querySelectorAll('select[id^="item_ply_"]').forEach(sel => {
    const v = sel.value; sel.innerHTML = plyOptions(v); sel.value = v;
  });
  recalcAll();
}
function syncPlyVisibility(ik, wood) {
  const wrap = document.getElementById('item_ply_wrap_' + ik);
  if (wrap) wrap.style.display = usesPly(wood) ? '' : 'none';
}
function syncModalPly() {
  const wrap = document.getElementById('modal_ply_wrap');
  if (!wrap) return;
  const [wood] = splitCombo(document.getElementById('modal_item_combo')?.value || DEFAULT_COMBO);
  wrap.style.display = usesPly(wood) && modalItemType !== 'fixed' ? '' : 'none';
}

// ─── Draft Auto-Save ──────────────────────────────────────────────────────────
// Only active on the New Quotation form (IS_DRAFT_FORM = true, set by template).
// Saves customer name/mobile/email to the server 3 s after the last keystroke.
// The returned draft_id is stored in a hidden field so the final submit can
// promote the draft to complete instead of creating a duplicate record.
let _draftSaveTimer = null;

function scheduleDraftSave() {
  if (typeof IS_DRAFT_FORM === 'undefined' || !IS_DRAFT_FORM) return;
  clearTimeout(_draftSaveTimer);
  _draftSaveTimer = setTimeout(_doSaveDraft, 3000);
}

async function _doSaveDraft() {
  const customerName = (document.getElementById('customer_name') || {}).value || '';
  if (!customerName.trim()) return;   // don't create a draft with no name

  const mobile   = (document.getElementById('mobile') || {}).value || '';
  const email    = (document.getElementById('email')  || {}).value || '';
  const draftField = document.getElementById('draft_id_field');
  const draftId    = draftField ? draftField.value : '';
  const csrf = (document.querySelector('input[name="csrf_token"]') || {}).value || '';

  // Build current rooms payload (partial data is fine — skip incomplete items)
  const roomsPayload = [];
  Object.entries(rooms).forEach(([rk, room]) => {
    const nameInput = document.getElementById('room_name_' + rk);
    const roomName  = nameInput ? nameInput.value.trim() : (room.name || '');
    if (!roomName) return;
    const itemsPayload = [];
    Object.entries(room.items).forEach(([ik, item]) => {
      const p = _itemPayload(item);
      if (p) { if (itemPhotos[ik]) p.image_id = itemPhotos[ik]; if (itemDesigns[ik]) p.design = itemDesigns[ik]; if (itemDepths[ik]) p.depth = itemDepths[ik]; if (COSTS) p.cost = itemCosts[ik] ?? ''; itemsPayload.push(p); }
    });
    const desc = roomDescriptionValues(rk).join('\n');
    roomsPayload.push({ name: roomName, items: itemsPayload, description: desc });
  });

  try {
    const resp = await fetch('/api/draft', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify({
        draft_id: draftId || null,
        customer_name: customerName, mobile, email,
        ...(PLY.enabled ? { plywood: quotationPly() } : {}),
        rooms_data: roomsPayload
      })
    });
    if (resp.ok) {
      const data = await resp.json();
      if (draftField && data.draft_id) draftField.value = data.draft_id;
      _showDraftIndicator();
    }
  } catch (_) { /* silent — auto-save is best-effort */ }
}

function _showDraftIndicator() {
  let el = document.getElementById('draft-saved-indicator');
  if (!el) {
    el = document.createElement('span');
    el.id = 'draft-saved-indicator';
    el.className = 'text-muted small ms-2';
    const header = document.querySelector('.ki-page-title');
    if (header) header.appendChild(el);
  }
  el.innerHTML = '<i class="bi bi-clock me-1"></i>Draft saved';
  clearTimeout(el._hideTimer);
  el._hideTimer = setTimeout(() => { el.innerHTML = ''; }, 4000);
}


// ─── Conversion helpers ───────────────────────────────────────────────────────
// Units (Settings → Units). Sizes are always sent to the server in decimal feet. In mm / cm / inches the "ft" box
// holds the size in that unit and the inches box is hidden. Areas are worked out in sqft (as rates are stored) and
// only SHOWN in sq m when the business uses square metres.
const UNITS = window.KI_UNITS || { size: 'ftin', perFoot: null, sizeLabel: 'ft & in', area: 'sqft', areaLabel: 'sqft', areaFactor: 1 };
const METRIC_SIZE = UNITS.size !== 'ftin';

function ftInToDecimal(ft, inch) {
  if (METRIC_SIZE) return parseFloat(ft || 0) / UNITS.perFoot;
  return parseFloat(ft || 0) + parseFloat(inch || 0) / 12;
}

function decimalToFtIn(decimal) {
  if (!decimal || isNaN(decimal)) return { ft: 0, inch: 0 };
  if (METRIC_SIZE) {
    const v = decimal * UNITS.perFoot;
    return { ft: UNITS.size === 'mm' ? Math.round(v) : Math.round(v * 10) / 10, inch: 0 };
  }
  let ft = Math.floor(decimal);
  let inch = Math.round((decimal - ft) * 12);
  if (inch === 12) { ft++; inch = 0; }
  return { ft, inch };
}

function showArea(sqft) { return (sqft * UNITS.areaFactor).toFixed(2); }     // a sqft area in the business's unit

function applyUnitInputs(root) {
  // One box per size in mm / cm / inches: relabel the feet box, hide the inches box
  if (!METRIC_SIZE || !root) return;
  root.querySelectorAll('input[id$="_lft"], input[id$="_wft"], input[id^="item_lft_"], input[id^="item_wft_"], input[id$="_dft"]').forEach(el => {
    el.max = '999999'; el.step = 'any'; el.title = UNITS.sizeLabel;
    if (el.style.maxWidth) el.style.maxWidth = '84px';
    const label = el.nextElementSibling;
    if (label && label.classList.contains('input-group-text')) label.textContent = UNITS.sizeLabel;
  });
  root.querySelectorAll('input[id$="_lin"], input[id$="_win"], input[id^="item_lin_"], input[id^="item_win_"], input[id$="_din"]').forEach(el => {
    el.style.display = 'none';
    const label = el.nextElementSibling;
    if (label && label.classList.contains('input-group-text')) label.style.display = 'none';
  });
}

// ─── Custom Autocomplete ──────────────────────────────────────────────────────
// Strategy: dropdown appended to <body> with position:absolute so no ancestor
// overflow:hidden/auto can clip it. Positioned ONCE when opened; closed on
// scroll/touchmove (no continuous repositioning → no jitter on mobile).
function initAutocomplete(input, suggestions) {
  // suggestions: an array, or a function returning the current array
  const getList = typeof suggestions === 'function' ? suggestions : () => suggestions;
  if (!input || !suggestions || (typeof suggestions !== 'function' && !suggestions.length)) return;

  const ul = document.createElement('ul');
  ul.className = 'ki-ac-dropdown';
  ul.style.cssText = 'position:absolute;z-index:9999;display:none;';
  document.body.appendChild(ul);
  input._kiAcUl = ul;

  const close = () => { ul.style.display = 'none'; };

  function position() {
    const r = input.getBoundingClientRect();
    ul.style.top   = (r.bottom + window.scrollY) + 'px';
    // at least 280px wide (a narrow name box on a phone), never past the screen's right edge
    const w = Math.min(Math.max(r.width, 280), document.documentElement.clientWidth - 16);
    ul.style.width = w + 'px';
    ul.style.left  = (Math.max(8, Math.min(r.left, document.documentElement.clientWidth - w - 8)) + window.scrollX) + 'px';
  }

  function render() {
    const q = input.value.trim().toLowerCase();
    const all = getList() || [];
    const list = q ? all.filter(s => s.toLowerCase().includes(q)) : all;
    if (!list.length) { close(); return; }
    ul.innerHTML = list.map(s => `<li>${escHtml(s)}</li>`).join('');
    position();
    ul.style.display = 'block';
  }

  // Prevent iOS long-press context menu (Paste / Autofill / Look Up)
  ul.addEventListener('contextmenu', e => e.preventDefault());

  // Track touch movement so we can tell a tap apart from a scroll.
  // We call preventDefault() on touchstart (non-passive) to kill the iOS
  // long-press callout, then manually scroll the list in touchmove.
  let _touchStartY = 0;
  let _touchMoved  = false;
  let _ulScrollTop = 0;
  ul.addEventListener('touchstart', e => {
    _touchStartY = e.touches[0].clientY;
    _touchMoved  = false;
    _ulScrollTop = ul.scrollTop;
    e.preventDefault(); // blocks iOS long-press callout (Paste/Autofill)
  }, { passive: false });
  ul.addEventListener('touchmove', e => {
    const dy = _touchStartY - e.touches[0].clientY;
    if (Math.abs(dy) > 8) {
      _touchMoved  = true;
      ul.scrollTop = _ulScrollTop + dy; // manual scroll since native is blocked
    }
  }, { passive: true });

  // Event delegation on the ul — works for both mouse and touch
  ul.addEventListener('mousedown', e => {
    const li = e.target.closest('li');
    if (!li) return;
    e.preventDefault();
    input.value = li.textContent;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    close();
  });
  ul.addEventListener('touchend', e => {
    if (_touchMoved) return;          // finger scrolled — don't select
    const li = e.target.closest('li');
    if (!li) return;
    e.preventDefault();
    input.value = li.textContent;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    close();
    // Don't call input.focus() here — it would reopen the dropdown via the focus listener
  });

  input.addEventListener('focus',  render);
  input.addEventListener('click',  render);
  input.addEventListener('input',  render);
  input.addEventListener('blur',   () => setTimeout(close, 200));

  // Close when page scrolls, but NOT when the user is scrolling inside the dropdown
  window.addEventListener('scroll', close, { passive: true });
  document.addEventListener('touchmove', e => {
    if (!ul.contains(e.target)) close();
  }, { passive: true });
}

// Tear down autocomplete when a room/item row is removed (prevent memory leaks)
function _destroyAc(containerEl) {
  if (!containerEl) return;
  containerEl.querySelectorAll('input').forEach(inp => {
    if (inp._kiAcUl) { inp._kiAcUl.remove(); inp._kiAcUl = null; }
  });
}

// A firm whose materials are its items (TV Unit Ledge box (Laminate Finish), Sliding Wardrobe (Acrylic Finish)…):
// the item name suggests them too, and picking one also picks it as the material.
function materialNames() {
  return [...new Set((CATALOG.combos || []).map(c => splitCombo(c.value)[0]).filter(Boolean))];
}
function measuredNameSuggestions() {
  const mats = materialNames();
  const seen = new Set(mats.map(m => m.toLowerCase()));
  return mats.concat(masterItems.filter(n => !seen.has(n.toLowerCase())));
}
// The first material choice (e.g. its Box Work rate) for a name that is exactly a material, or ''
function comboForName(name) {
  const key = (name || '').trim().toLowerCase();
  if (!key) return '';
  const c = (CATALOG.combos || []).find(c => splitCombo(c.value)[0].toLowerCase() === key);
  return c ? c.value : '';
}
// A material's own description (Admin → Rates) fills in the line's description when it's picked: only into an
// empty box, or over the previous material's own text (never over what was typed)
const MATERIAL_DESCS = CATALOG.materialDescs || {};
function fillMaterialDesc(comboEl, descEl) {
  if (!comboEl || !descEl) return;
  const text = MATERIAL_DESCS[splitCombo(comboEl.value)[0]] || '';
  const prev = descEl.dataset.matDesc;
  const cur = descEl.value.trim();
  if (cur && cur !== (prev || '').trim()) return;
  if (!text && !cur) return;
  descEl.value = text;
  descEl.dataset.matDesc = text;
  if (typeof autoGrow === 'function') autoGrow(descEl);
  // a line on the page saves it; not the add-item window (its "typed" flag would stop a lump sum's own text later)
  if (descEl.id !== 'modal_item_desc') descEl.dispatchEvent(new Event('input', { bubbles: true }));
}
function pickMaterialFromName(nameEl, comboEl, descEl) {
  const value = comboForName(nameEl?.value);
  if (!value || !comboEl) return;
  if (splitCombo(comboEl.value)[0] === splitCombo(value)[0]) { fillMaterialDesc(comboEl, descEl); return; }  // already it
  comboEl.value = value;
  comboEl.dispatchEvent(new Event('change', { bubbles: true }));      // (fills the description too)
}
// The add-item window: a filled-in material description goes when it becomes a fitting or a lump sum
function clearMaterialDesc(descEl) {
  if (descEl && descEl.dataset.matDesc && descEl.value.trim() === descEl.dataset.matDesc.trim()) {
    descEl.value = '';
    descEl.dataset.matDesc = '';
  }
}

function _readDatalist(id) {
  const dl = document.getElementById(id);
  if (!dl) return [];
  return Array.from(dl.options).map(o => o.value).filter(Boolean);
}

// ─── Init ─────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  try { itemRates = JSON.parse(document.getElementById('item-rates-data').textContent || '{}'); } catch (e) { itemRates = {}; }

  // Populate suggestion lists from datalist elements in HTML
  masterRooms = _readDatalist('master-rooms-list');
  masterItems = _readDatalist('master-items-list');

  try { priceList = JSON.parse(document.getElementById('price-list-data').textContent || '[]'); } catch (e) { priceList = []; }

  document.getElementById('modal_item_combo')?.addEventListener('change', syncModalPly);
  document.getElementById('modal_item_combo')?.addEventListener('change',
    e => fillMaterialDesc(e.target, document.getElementById('modal_item_desc')));
  const sizeSlot = document.getElementById('modal_boq_size_slot');
  if (sizeSlot) sizeSlot.innerHTML = sizeStrip('modal_boq', 0, 0, 1, 'modalCalcBoq()');
  applyUnitInputs(document.getElementById('itemModal'));

  // Modal item name: suggests room items for measured, the price list for fixed-price items
  const modalNameInput = document.getElementById('modal_item_name');
  if (modalNameInput) {
    initAutocomplete(modalNameInput, () => modalItemType === 'fixed' ? priceList.map(p => p.name)
                                          : (modalItemType === 'boq' || modalItemType === 'lump') ? BOQ_SAVED.map(b => b.name) : measuredNameSuggestions());
    modalNameInput.addEventListener('input', () => {
      if (modalItemType === 'measured') pickMaterialFromName(modalNameInput, document.getElementById('modal_item_combo'),
                                                             document.getElementById('modal_item_desc'));
      if (modalItemType === 'fixed') _applyPriceListPrice();
      if (modalItemType === 'boq' || modalItemType === 'lump') _applySavedBoq();
    });
    ['modal_item_desc', 'modal_boq_unit', 'modal_boq_rate'].forEach(id =>
      document.getElementById(id)?.addEventListener('input', () => { modalBoqTouched = true; _syncBoqDefault(); }));
  }

  // Restore the saved discount (edit mode) BEFORE the first recalculation: recalcAll()
  // copies the discount controls into the hidden fields, so restoring afterwards would
  // read back "none" and saving the quotation would silently drop its discount.
  const savedType  = (document.getElementById('discount_type_field')  || {}).value || 'none';
  const savedValue = (document.getElementById('discount_value_field') || {}).value || '0';
  const dtypeEl = document.getElementById('discount_type_select');
  const dvalEl  = document.getElementById('discount_value_input');
  if (dtypeEl && savedType !== 'none') {
    dtypeEl.value = savedType;
    if (dvalEl) { dvalEl.value = savedValue; dvalEl.style.display = 'block'; }
  }

  initExtraCharges();

  let existingRooms = [];
  try { existingRooms = JSON.parse(document.getElementById('existing-rooms-data').textContent || '[]'); }
  catch (e) { existingRooms = []; }

  if (existingRooms && existingRooms.length > 0) {
    existingRooms.forEach(rd => {
      const rk = addRoom(rd.name);
      if (rd.description) renderRoomDescriptions(rk, rd.description.split('\n'));
      (rd.items || []).forEach(id => {
        loadLine(rk, id);
        if (id.pending || id.check) aiSteps.note(rk, 'item_' + itemCounter, id.pending ? 'size' : id.check, id.name);
      });
    });
  }

  updateNoRoomsHint();
  recalcAll();
  document.querySelectorAll('.ki-item-desc').forEach(autoGrow);
  aiSteps.start();

  // Attach auto-save listeners to customer fields (new form only)
  ['customer_name', 'mobile', 'email'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', scheduleDraftSave);
  });


  // Allow pressing Enter in modal fields to save
  const itemModalEl = document.getElementById('itemModal');
  if (itemModalEl) {
    itemModalEl.addEventListener('keydown', function(e) {
      if (e.key === 'Enter' && e.target.tagName !== 'BUTTON' && e.target.tagName !== 'TEXTAREA') {
        e.preventDefault();
        saveItemFromModal();
      }
    });
  }
});

// A saved, drafted or changed line put into a room as its last row, with its photo, design, depth and cost
function loadLine(rk, id) {
  _loadItem(rk, id);
  const ik = 'item_' + itemCounter;                          // the row just added
  if (id.image_id) setPhoto(rk, ik, id.image_id);
  if (id.design) setDesign(rk, ik, id.design);
  if (id.depth) setDepth(rk, ik, id.depth);
  if (id.cost !== undefined && id.cost !== null) setCost(ik, id.cost);
}
function _loadItem(rk, id) {
        if (id.type === 'boq') { _insertBoqRow(rk, id.name, id.quantity, id.unit, id.tbc ? '' : id.unit_price, id.description,
                                               !!id.save_default, id.length, id.width, id.count, !!id.pending, !!id.tbc, id.finish || ''); return; }
        if (id.type === 'fixed') {
          const fk = _insertFixedRow(rk, id.name, id.quantity, id.unit_price, id.description);
          if (id.pending) markPending(rk, fk, true);
          return;
        }
        if (id.pending && !id.length) {        // from a starting quotation: no size yet
          const mk = _insertItemRow(rk, id.name, ...(id.half || ['', '', '', '']), id.wood_type, id.work_type, id.plywood || '', 1, id.description || '');
          markPending(rk, mk, true);
          return;
        }
        if (!id.length && id.area > 0) {      // an area typed directly, no size
          const ak = _insertItemRow(rk, id.name, '', '', '', '', id.wood_type, id.work_type, id.plywood || '', 1, id.description || '');
          setTypedArea(rk, ak, id.area);
          return;
        }
        const lFtIn = decimalToFtIn(id.length);
        const wFtIn = decimalToFtIn(id.width);
        addItem(rk, id.name, lFtIn.ft, lFtIn.inch, wFtIn.ft, wFtIn.inch, id.wood_type, id.work_type, id.plywood || '', id.count || 1, id.description || '');
}

// ─── The assistant's chat: what's on this form now, and the changes it was asked for put in ─────────────────────────
// (app/assistant_make.py change_form). Rooms and lines carry their key (k), so only what changed is touched.
const FORM_CUSTOMER = ['customer_name', 'mobile', 'email', 'address'];
window.quoteForm = {
  state() {
    const val = id => document.getElementById(id)?.value || '';
    return {
      action: document.getElementById('projectForm')?.getAttribute('action') || '',
      customer: Object.fromEntries(FORM_CUSTOMER.filter(id => document.getElementById(id)).map(id => [id, val(id)])),
      discount: { type: val('discount_type_select') || 'none', value: parseFloat(val('discount_value_input')) || 0 },
      rooms: Object.entries(rooms).map(([rk, room]) => ({
        k: rk, name: document.getElementById('room_name_' + rk)?.value.trim() || room.name || '',
        items: Object.entries(room.items).filter(([, i]) => i.name).map(([ik, i]) => {
          const full = _itemPayload(i), half = [i.lengthFt || '', i.lengthIn || '', i.widthFt || '', i.widthIn || ''];
          return { type: 'measured', ...(full || _pendingPayload(i)), k: ik,
                   ...(!full && (i.type || 'measured') === 'measured' && half.some(Boolean) ? { half } : {}) };
        }),
      })),
    };
  },
  apply(change) {
    const now = this.state();
    if (change.rooms) {
      const kept = new Set(change.rooms.map(r => r.k).filter(Boolean));
      now.rooms.filter(r => r.items.length && !kept.has(r.k)).forEach(r => removeRoom(r.k));
      change.rooms.forEach(r => {
        const was = now.rooms.find(x => x.k === r.k), rk = was ? r.k : addRoom(r.name);
        if (was && r.name !== was.name) {
          document.getElementById('room_name_' + rk).value = r.name;
          onRoomNameChange(rk, r.name);
        }
        const old = Object.fromEntries((was ? was.items : []).map(i => [i.k, i]));
        const same = r.items.every(i => !i.k || JSON.stringify(i) === JSON.stringify(old[i.k]));
        const stay = new Set(same ? r.items.map(i => i.k).filter(Boolean) : []);
        const extra = {};                                      // what the chat isn't sent stays with its line
        Object.keys(old).forEach(ik => {
          extra[ik] = { image_id: itemPhotos[ik], design: itemDesigns[ik], depth: itemDepths[ik], cost: itemCosts[ik] };
          if (!stay.has(ik)) removeItem(rk, ik);
        });
        r.items.filter(i => !stay.has(i.k)).forEach(i => loadLine(rk, { ...i, ...(extra[i.k] || {}) }));
      });
      updateNoRoomsHint();
      document.querySelectorAll('.ki-item-desc').forEach(autoGrow);
    }
    Object.entries(change.customer || {}).forEach(([id, v]) => {
      const el = document.getElementById(id);
      if (el) { el.value = v; el.classList.remove('is-invalid'); }
    });
    if (change.discount) {
      document.getElementById('discount_type_select').value = change.discount[0];
      document.getElementById('discount_value_input').value = change.discount[1] || '';
    }
    recalcAll();
    onDiscountChange();
    scheduleDraftSave();
  },
};

// ─── Room Management ──────────────────────────────────────────────────────────
function addRoom(presetName) {
  roomCounter++;
  const rk = 'room_' + roomCounter;
  rooms[rk] = { name: presetName || '', items: {} };

  const container = document.getElementById('rooms-container');
  const div = document.createElement('div');
  div.className = 'card shadow-sm mb-3 room-card';
  div.id = 'room_card_' + rk;
  div.innerHTML = `
    <div class="card-header d-flex align-items-center gap-2 py-2">
      <i class="bi bi-door-open text-primary"></i>
      <div class="ki-ac-wrap" style="flex:1 1 auto; max-width:460px; min-width:0">
        <input type="text"
               class="form-control form-control-sm fw-semibold"
               id="room_name_${rk}"
               placeholder="${escHtml(BIZ.section)} name (e.g. ${escHtml(BIZ.example)})"
               value="${escHtml(presetName || '')}"
               oninput="onRoomNameChange('${rk}', this.value)"
               autocomplete="off">
      </div>
      <span class="badge bg-primary ms-auto me-1" id="room_total_badge_${rk}">${CATALOG.byItem ? '₹0' : '0.00 ' + escHtml(UNITS.areaLabel)}</span>
      <button type="button" class="btn btn-sm btn-outline-danger" onclick="removeRoom('${rk}')" title="Remove ${escHtml(BIZ.section)}">
        <i class="bi bi-trash"></i>
      </button>
    </div>
    <div class="card-body p-2 p-md-3">
      <div class="d-flex align-items-center gap-2 mb-2">
        <div class="dropdown flex-grow-1" style="min-width:0">
          <button type="button" class="btn btn-sm btn-outline-secondary dropdown-toggle w-100 text-start text-truncate"
                  id="room_desc_btn_${rk}" data-bs-toggle="dropdown" data-bs-auto-close="outside" aria-expanded="false"
                  title="What this room is made of, on the Initial Quotation">Material description: materials used (automatic)</button>
          <div class="dropdown-menu p-2 shadow-sm" id="room_desc_${rk}" style="max-width:min(560px, 92vw)"></div>
        </div>
        ${CATALOG.descriptionsUrl ? `<a class="small text-nowrap" href="${escHtml(CATALOG.descriptionsUrl)}" target="_blank" rel="noopener">Edit list</a>` : ''}
      </div>
      <div class="item-table-wrap">
        <table class="table table-sm table-bordered item-table mb-2">
          <thead>
            <tr>
              <th style="min-width:130px">Item Name</th>
              <th style="min-width:122px" class="h-c1">Height${METRIC_SIZE ? ' (' + escHtml(UNITS.sizeLabel) + ')' : ''}</th>
              <th style="min-width:122px" class="h-c2">Width${METRIC_SIZE ? ' (' + escHtml(UNITS.sizeLabel) + ')' : ''}</th>
              <th style="min-width:56px" class="h-c3" title="How many identical pieces">No's</th>
              <th style="min-width:192px" class="h-c4">Material &amp; Work</th>
              <th style="min-width:72px" class="h-c5">Area (${escHtml(UNITS.areaLabel)})</th>
              <th style="width:36px"></th>
            </tr>
          </thead>
          <tbody id="items_tbody_${rk}"></tbody>
        </table>
      </div>
      ${BOQ ? `<div class="d-flex flex-wrap align-items-center gap-1">
        <button type="button" class="btn btn-sm btn-primary" onclick="addBoqLine('${rk}')" title="A new line in this table: pick the item, type the size or quantity">
          <i class="bi bi-plus-lg me-1"></i>Add line</button>
        ${BOQ_SAVED.length ? `<button type="button" class="btn btn-sm btn-outline-primary" onclick="openBoqPicker('${rk}')">
          <i class="bi bi-list-check me-1"></i>Add from my lines</button>` : ''}
        ${CATALOG.byItem ? '' : `<button type="button" class="btn btn-sm btn-link text-muted" onclick="addItem('${rk}')"
                title="An item measured by material (Admin → Rates), or a fitting from your price list">Other item…</button>`}
      </div>` : `<div class="d-flex flex-wrap align-items-center gap-1">
        <button type="button" class="btn btn-sm btn-outline-primary" onclick="addItem('${rk}')">
          <i class="bi bi-plus me-1"></i>Add Item</button>
        ${pickerItemNames().length || priceList.length || materialsAreItems() || pickerLumpSums().length ? `<button type="button" class="btn btn-sm btn-outline-primary" onclick="openItemPicker('${rk}')"
                title="Tick several items (and fittings) and add them at once; then type each size">
          <i class="bi bi-list-check me-1"></i>Tick several</button>` : ''}
      </div>`}
    </div>
  `;
  container.appendChild(div);
  updateRoomHeader(rk, false, false);          // priced by item: Qty / Unit / Rate from the start
  renderRoomDescriptions(rk, []);
  // Wire up autocomplete for room name input
  const roomNameInput = document.getElementById('room_name_' + rk);
  if (roomNameInput && masterRooms.length) initAutocomplete(roomNameInput, masterRooms);
  updateNoRoomsHint();
  return rk;
}

// Room material description: tick any of the admin's descriptions (Settings → Quotation PDFs); none ticked = list
// the materials used. Saved one per line. Ticked descriptions no longer on the list stay for their room.
function renderRoomDescriptions(rk, selected) {
  const box = document.getElementById('room_desc_' + rk);
  if (!box) return;
  const chosen = (selected || []).filter(Boolean);
  const list = (CATALOG.roomDescriptions || []).slice();
  chosen.forEach(d => { if (!list.includes(d)) list.push(d); });
  if (!list.length) {
    box.innerHTML = `<div class="small text-muted px-1">No descriptions yet.${CATALOG.descriptionsUrl ? ' Add them with "Edit list".' : ''}</div>`;
  } else {
    box.innerHTML = list.map((d, i) => `
      <label class="dropdown-item d-flex gap-2 align-items-start small text-wrap" for="rd_${rk}_${i}">
        <input class="form-check-input mt-0 flex-shrink-0" type="checkbox" id="rd_${rk}_${i}" value="${escHtml(d)}"
               ${chosen.includes(d) ? 'checked' : ''} onchange="onRoomDescription('${rk}')">
        <span>${escHtml(d)}</span>
      </label>`).join('');
  }
  updateRoomDescriptionLabel(rk);
}
function roomDescriptionValues(rk) {
  return Array.from(document.querySelectorAll(`#room_desc_${rk} input[type=checkbox]:checked`)).map(c => c.value);
}
function updateRoomDescriptionLabel(rk) {
  const btn = document.getElementById('room_desc_btn_' + rk);
  if (!btn) return;
  const vals = roomDescriptionValues(rk);
  const priced = document.getElementById('room_card_' + rk)?.classList.contains('ki-priced-only');
  btn.textContent = vals.length ? vals.join(' · ')
    : priced ? 'Notes for this section (optional)' : 'Material description: materials used (automatic)';
}
function onRoomDescription(rk) { updateRoomDescriptionLabel(rk); scheduleDraftSave(); }

function removeRoom(rk) {
  const card = document.getElementById('room_card_' + rk);
  _destroyAc(card);
  if (card) card.remove();
  delete rooms[rk];
  updateNoRoomsHint();
  recalcAll();
}

function onRoomNameChange(rk, val) {
  if (rooms[rk]) rooms[rk].name = val.trim();
}

// ─── Item Management ──────────────────────────────────────────────────────────
let itemCounter = 0;
let _modalRoomKey = null;

// Public: called by "Add Item" button — opens modal for user entry.
// Also called internally with preset values when loading existing data.
function addItem(rk, presetName, presetLFt, presetLIn, presetWFt, presetWIn, presetWood, presetWork, presetPly, presetCount, presetDesc) {
  if (presetName === undefined && presetLFt === undefined) {
    // User clicked "Add Item" — open modal
    openItemModal(rk);
    return;
  }
  _insertItemRow(rk, presetName, presetLFt, presetLIn, presetWFt, presetWIn, presetWood, presetWork, presetPly, presetCount, presetDesc);
}

function openItemModal(rk) {
  _modalRoomKey = rk;
  const nameEl = document.getElementById('modal_item_name');
  if (nameEl) { nameEl.value = ''; nameEl.classList.remove('is-invalid'); }
  ['modal_item_lft','modal_item_lin','modal_item_wft','modal_item_win','modal_item_dft','modal_item_din'].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = '';
  });
  const cntEl = document.getElementById('modal_item_count'); if (cntEl) cntEl.value = 1;
  const comboEl = document.getElementById('modal_item_combo');
  if (comboEl) comboEl.value = DEFAULT_COMBO;
  const plyEl = document.getElementById('modal_item_ply');
  if (plyEl) { plyEl.innerHTML = plyOptions(''); plyEl.value = ''; }
  const areaEl = document.getElementById('modal_item_area');
  if (areaEl) { areaEl.value = ''; areaEl.dataset.typed = ''; }
  const qtyEl = document.getElementById('modal_item_qty');     if (qtyEl) qtyEl.value = 1;
  const descEl = document.getElementById('modal_item_desc');   if (descEl) { descEl.value = ''; descEl.dataset.matDesc = ''; }
  const bq = document.getElementById('modal_boq_qty');   if (bq) bq.value = 1;
  const bu = document.getElementById('modal_boq_unit');
  if (bu) { bu.innerHTML = unitOptions('sqft'); syncLumpSum(bu, document.getElementById('modal_boq_qty')); }
  const br = document.getElementById('modal_boq_rate');  if (br) br.value = '';
  const bd = document.getElementById('modal_boq_default'); if (bd) bd.checked = false;
  ['modal_boq_lft', 'modal_boq_lin', 'modal_boq_wft', 'modal_boq_win'].forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
  const bc = document.getElementById('modal_boq_cnt'); if (bc) bc.value = 1;
  modalBoqTouched = false;
  const priceEl = document.getElementById('modal_item_price'); if (priceEl) priceEl.value = '';
  modalPriceTouched = false;
  const measuredRadio = document.getElementById('modal_type_measured');
  if (measuredRadio) measuredRadio.checked = true;
  setModalItemType('measured');
  syncModalPly();
  const modal = new bootstrap.Modal(document.getElementById('itemModal'));
  modal.show();
  setTimeout(() => { if (nameEl) nameEl.focus(); }, 350);
}

function modalCalcArea() {
  const lFt  = parseFloat(document.getElementById('modal_item_lft')?.value) || 0;
  const lIn  = parseFloat(document.getElementById('modal_item_lin')?.value) || 0;
  const wFt  = parseFloat(document.getElementById('modal_item_wft')?.value) || 0;
  const wIn  = parseFloat(document.getElementById('modal_item_win')?.value) || 0;
  // clamp inches
  if (lIn > 11) document.getElementById('modal_item_lin').value = 11;
  if (wIn > 11) document.getElementById('modal_item_win').value = 11;
  const cnt = Math.max(parseInt(document.getElementById('modal_item_count')?.value, 10) || 1, 1);
  const area = ftInToDecimal(lFt, lIn) * ftInToDecimal(wFt, wIn) * cnt;
  const el = document.getElementById('modal_item_area');
  if (!el) return;
  if (area > 0) { el.value = showArea(area); el.dataset.typed = ''; }          // a size wins over a typed area
  else if (!el.dataset.typed) el.value = '';
}
// The area typed in the add-item window (no size): its length and width are cleared, No's 1
function modalAreaTyped() {
  const el = document.getElementById('modal_item_area');
  ['modal_item_lft', 'modal_item_lin', 'modal_item_wft', 'modal_item_win'].forEach(id => {
    const f = document.getElementById(id); if (f) f.value = '';
  });
  const cnt = document.getElementById('modal_item_count'); if (cnt) cnt.value = 1;
  el.dataset.typed = parseFloat(el.value) > 0 ? '1' : '';
}

// ─── Fixed-price items (fittings & accessories) ──────────────────────────────
function setModalItemType(type) {
  modalItemType = type;
  const lump = type === 'lump';
  document.getElementById('modal_fixed_fields')?.classList.toggle('d-none', type !== 'fixed');
  document.getElementById('modal_boq_fields')?.classList.toggle('d-none', type !== 'boq' && !lump);
  document.getElementById('modal_measured_fields')?.classList.toggle('d-none', type !== 'measured');
  // A lump sum is a BOQ line with unit "lump sum": just a description and one amount
  document.getElementById('modal_desc_wrap')?.classList.toggle('d-none', !BOQ && !lump && type !== 'measured');
  ['modal_boq_qty_col', 'modal_boq_unit_col', 'modal_boq_size_slot', 'modal_boq_hint'].forEach(id =>
    document.getElementById(id)?.classList.toggle('d-none', lump));
  document.getElementById('modal_lump_hint')?.classList.toggle('d-none', !lump);
  document.getElementById('modal_boq_rate_col')?.classList.toggle('col-5', !lump);
  document.getElementById('modal_boq_rate_col')?.classList.toggle('col-12', lump);
  const rateLabel = document.getElementById('modal_boq_rate_label'); if (rateLabel) rateLabel.textContent = lump ? 'Amount' : 'Rate';
  if (lump) {
    const u = document.getElementById('modal_boq_unit');
    if (u) { u.innerHTML = unitOptions('lump sum'); syncLumpSum(u, document.getElementById('modal_boq_qty')); }
  }
  const nameEl = document.getElementById('modal_item_name');
  if (nameEl) nameEl.placeholder = !BIZ.interiors ? (lump ? 'e.g. Transport & unloading' : `e.g. ${BIZ.item}`)
                                 : type === 'fixed' ? 'e.g. Magic Corner' : type === 'boq' ? 'e.g. False Ceiling'
                                 : lump ? 'e.g. Pooja Civil Works' : 'e.g. Wardrobe';
  const descIn = document.getElementById('modal_item_desc');
  if (descIn) descIn.placeholder = lump ? 'e.g. Extension of wall with block work, plastering and painting'
                                        : `e.g. ${BIZ.description}`;
  if (type === 'measured') fillMaterialDesc(document.getElementById('modal_item_combo'), descIn);   // its material's own
  else clearMaterialDesc(descIn);
  if (type === 'fixed') { _applyPriceListPrice(); modalCalcFixed(); }
  if (type === 'boq' || lump) _applySavedBoq();
  syncModalPly();
}

function _findPrice(name) {
  const n = (name || '').trim().toLowerCase();
  return priceList.find(p => p.name.toLowerCase() === n);
}

// Fill the unit price from the price list when the name matches (unless the user typed a price)
function _applyPriceListPrice() {
  const match = _findPrice(document.getElementById('modal_item_name')?.value);
  const priceEl = document.getElementById('modal_item_price');
  const hint = document.getElementById('modal_price_hint');
  if (match && priceEl && !modalPriceTouched) priceEl.value = match.price;
  if (hint) hint.textContent = match
    ? `From your price list: ₹${match.price.toLocaleString('en-IN')}${match.unit ? ' per ' + match.unit : ''}. You can change it for this quotation.`
    : 'Pick an item from your price list to fill in the price, or type your own.';
  modalCalcFixed();
}

function modalCalcFixed() {
  const qty   = parseFloat(document.getElementById('modal_item_qty')?.value) || 0;
  const price = parseFloat(document.getElementById('modal_item_price')?.value) || 0;
  const el = document.getElementById('modal_item_amount');
  if (el) el.textContent = '₹' + (qty * price).toLocaleString('en-IN', { maximumFractionDigits: 2 });
}

// A saved BOQ line picked by name: fill its description, unit and rate (they can still be changed for this quotation)
function _applySavedBoq() {
  const b = _findBoq(document.getElementById('modal_item_name')?.value);
  if (b && !modalBoqTouched) {
    const d = document.getElementById('modal_item_desc'); if (d) d.value = b.description || '';
    const u = document.getElementById('modal_boq_unit');
    if (u) { u.innerHTML = unitOptions(b.unit || 'nos'); syncLumpSum(u, document.getElementById('modal_boq_qty')); }
    const r = document.getElementById('modal_boq_rate');  if (r) r.value = b.rate || 0;
  }
  _syncBoqDefault();
  modalCalcBoq();
}

// "Save as my default" is offered when a saved line was changed for this quotation
function _syncBoqDefault() {
  const b = _findBoq(document.getElementById('modal_item_name')?.value);
  const wrap = document.getElementById('modal_boq_default_wrap');
  if (!wrap) return;
  const changed = b && ((document.getElementById('modal_item_desc')?.value.trim() || '') !== (b.description || '').trim()
    || (document.getElementById('modal_boq_unit')?.value.trim() || 'nos') !== (b.unit || 'nos')
    || (parseFloat(document.getElementById('modal_boq_rate')?.value) || 0) !== (b.rate || 0));
  wrap.classList.toggle('d-none', !changed);
  if (!changed) { const cb = document.getElementById('modal_boq_default'); if (cb) cb.checked = false; }
  const hint = document.getElementById('modal_boq_hint');
  if (hint) hint.textContent = b
    ? (changed ? 'Changed for this quotation only, unless you tick "Save as my default".'
               : `Your saved line: ₹${(b.rate || 0).toLocaleString('en-IN')}${b.unit ? ' per ' + b.unit : ''}. Change anything for this quotation.`)
    : 'Amount = quantity × rate. Lump sum: unit "lump sum", quantity 1, the amount as the rate. No quantity: a rate-only line (a rate card, not added to the total). New lines are saved for next time.';
}

function modalCalcBoq() {
  applySize('modal_boq', document.getElementById('modal_boq_unit')?.value || 'nos', document.getElementById('modal_boq_qty'));
  const qty  = parseFloat(document.getElementById('modal_boq_qty')?.value) || 0;
  const rate = parseFloat(document.getElementById('modal_boq_rate')?.value) || 0;
  const el = document.getElementById('modal_boq_amount');
  if (el) el.textContent = !qty && rate ? 'Rate only (not added to the total)'
                                        : '₹' + (qty * rate).toLocaleString('en-IN', { maximumFractionDigits: 2 });
}

// ─── Add from my lines: tick several saved BOQ lines, add them to a room at once ──
let _pickRoom = null;
const _picked = new Set();                 // what's ticked in this window (kept while searching, cleared on opening)
function openBoqPicker(rk) {
  _pickRoom = rk;
  _picked.clear();                         // a fresh start for each room: nothing ticked from last time
  const search = document.getElementById('boqPickSearch');
  if (search) search.value = '';
  renderBoqPicker();
  new bootstrap.Modal(document.getElementById('boqPickModal')).show();
  setTimeout(() => search?.focus(), 350);
}
function renderBoqPicker() {
  const list = document.getElementById('boqPickList');
  if (!list) return;
  const q = (document.getElementById('boqPickSearch')?.value || '').trim().toLowerCase();
  const inRoom = new Set(Object.values(rooms[_pickRoom]?.items || {}).map(i => (i.name || '').toLowerCase()));
  const groups = {};
  BOQ_SAVED.forEach((b, i) => {
    if (q && !(`${b.name} ${b.description} ${b.category}`.toLowerCase().includes(q))) return;
    (groups[b.category || 'Other'] = groups[b.category || 'Other'] || []).push([b, i]);
  });
  // the group named like this room first (adding to "Electrical Fitting" shows those lines on top)
  const roomName = (document.getElementById('room_name_' + _pickRoom)?.value || '').trim().toLowerCase();
  const names = Object.keys(groups).sort((a, b) => (b.toLowerCase() === roomName) - (a.toLowerCase() === roomName));
  list.innerHTML = names.length ? names.map(g => `
    <div class="ki-pick-group">
      <div class="d-flex align-items-center justify-content-between mt-2 mb-1">
        <span class="small fw-bold text-uppercase text-muted">${escHtml(g)}</span>
        <button type="button" class="btn btn-link btn-sm p-0" onclick="pickGroup(this)">Tick all</button>
      </div>
      ${groups[g].map(([b, i]) => `
        <label class="ki-pick-row d-flex gap-2 align-items-start py-1 border-bottom" for="bp_${i}">
          <input class="form-check-input mt-1 flex-shrink-0" type="checkbox" id="bp_${i}" value="${i}"
                 ${_picked.has(String(i)) ? 'checked' : ''} onchange="countBoqPicks(this)">
          <span class="flex-grow-1" style="min-width:0">
            <span class="fw-semibold small">${escHtml(b.name)}</span>
            ${inRoom.has(b.name.toLowerCase()) ? '<span class="badge bg-light text-muted border ms-1">in this room</span>' : ''}
            ${b.description ? `<span class="d-block small text-muted text-truncate">${escHtml(b.description.split('\n')[0])}</span>` : ''}
          </span>
          <span class="small text-nowrap text-muted"><span class="ki-unit-rate">${b.rate ? '₹' + Number(b.rate).toLocaleString('en-IN') : '—'} / </span>${escHtml(b.unit)}</span>
        </label>`).join('')}
    </div>`).join('') : '<p class="text-muted small my-3">No saved lines match.</p>';
  countBoqPicks();
}
function pickGroup(btn) {
  const boxes = btn.closest('.ki-pick-group').querySelectorAll('input[type=checkbox]');
  const all = Array.from(boxes).every(b => b.checked);
  boxes.forEach(b => { b.checked = !all; all ? _picked.delete(b.value) : _picked.add(b.value); });
  countBoqPicks();
}
function countBoqPicks(box) {
  if (box) box.checked ? _picked.add(box.value) : _picked.delete(box.value);
  const n = _picked.size;
  const btn = document.getElementById('boqPickAdd');
  if (btn) { btn.disabled = !n; btn.textContent = n ? `Add ${n} line${n > 1 ? 's' : ''}` : 'Add lines'; }
}
function addBoqPicks() {
  const picks = Array.from(_picked).sort((a, b) => a - b).map(i => BOQ_SAVED[+i]).filter(Boolean);   // (hidden by a search too)
  picks.forEach(b => {
    const lump = b.unit === 'lump sum';
    _insertBoqRow(_pickRoom, b.name, lump ? 1 : 0, b.unit, b.rate || '', b.description, false, 0, 0, 1, !lump);
  });
  bootstrap.Modal.getInstance(document.getElementById('boqPickModal'))?.hide();
  const first = document.querySelector(`#room_card_${_pickRoom} tr.ki-needs-qty input[id^="item_qty_"]`);
  if (first) { first.scrollIntoView({ block: 'center' }); setTimeout(() => first.focus(), 300); }
}

// ─── Tick several (priced by material): items and fittings added to a room at once ──
// Items come in with the material picked at the top and no size yet (highlighted until it's typed; removed on saving
// if left empty, after asking); fittings with quantity 1 and their price.
// A firm whose materials are its items (SP: "Kitchen Laminate Finish - Base Unit"): most material names hold an item
// word. Then Tick several lists those first and leaves out the built-in item names (Wardrobe, TV Unit…) it doesn't use;
// a firm with plain materials (Laminate, Acrylic…) gets the item names and no materials group.
const ITEM_WORDS = /\b(unit|units|cabinet|cabinets|wardrobe|loft|panel+ing|shutters?|table|bed|ceiling|kitchen|door|rack|counter|storage|vanity|crockery|pooja|partition|headboard|dresser|dressing|cot|sofa|tv|console|shelf|shelves|box|drawer|drawers|island)\b/i;
function materialsAreItems() {
  const mats = materialNames();
  return mats.length >= 3 && mats.filter(n => ITEM_WORDS.test(n)).length * 2 >= mats.length;
}
// Saved lump sums (3D design, debris removal…): [line, index in BOQ_SAVED]; priced by item they're in Add from my lines
function pickerLumpSums() {
  return CATALOG.boq ? [] : BOQ_SAVED.map((b, i) => [b, i]).filter(([b]) => b.unit === 'lump sum')
    .sort(([a], [b]) => byName(a.name, b.name));
}
// Tick several lists everything in A–Z order (and adds the ticked ones in that order)
const byName = (a, b) => String(a || '').localeCompare(String(b || ''), undefined, { sensitivity: 'base', numeric: true });
function pickerFittings() {          // [fitting, index in priceList], A–Z
  return priceList.map((p, i) => [p, i]).sort(([a], [b]) => byName(a.name, b.name));
}
function pickerItemNames() {
  if (!materialsAreItems()) return masterItems;
  const skip = new Set((CATALOG.defaultItems || []).concat(materialNames()).map(n => n.toLowerCase()));
  return masterItems.filter(n => !skip.has(n.toLowerCase()));   // only names the firm typed itself (not its materials)
}
let _itemPickRoom = null;
const _itemPicked = new Set();             // 'i:<name>' (an item) or 'f:<index>' (a fitting), kept while searching
function openItemPicker(rk) {
  _itemPickRoom = rk;
  _itemPicked.clear();
  const search = document.getElementById('itemPickSearch'); if (search) search.value = '';
  const combo = document.getElementById('itemPickCombo');
  if (combo) { const [w, k] = splitCombo(DEFAULT_COMBO); combo.innerHTML = buildComboOptions(w, k); combo.value = DEFAULT_COMBO; }
  // (the material box is for the plain item names: hidden when there are none to pick)
  document.getElementById('itemPickComboWrap')?.classList.toggle('d-none', !pickerItemNames().length);
  renderItemPicker();
  new bootstrap.Modal(document.getElementById('itemPickModal')).show();
  setTimeout(() => search?.focus(), 350);
}
function renderItemPicker() {
  const list = document.getElementById('itemPickList');
  if (!list) return;
  const q = (document.getElementById('itemPickSearch')?.value || '').trim().toLowerCase();
  const inRoom = new Set(Object.values(rooms[_itemPickRoom]?.items || {}).map(i => (i.name || '').toLowerCase()));
  const tag = n => inRoom.has(n.toLowerCase()) ? '<span class="badge bg-light text-muted border ms-1">in this room</span>' : '';
  const row = (key, label, right) => `
        <label class="ki-pick-row d-flex gap-2 align-items-start py-1 border-bottom" for="ip_${escHtml(key)}">
          <input class="form-check-input mt-1 flex-shrink-0" type="checkbox" id="ip_${escHtml(key)}" value="${escHtml(key)}"
                 ${_itemPicked.has(key) ? 'checked' : ''} onchange="countItemPicks(this)">
          <span class="flex-grow-1 small fw-semibold" style="min-width:0">${label}</span>${right || ''}
        </label>`;
  const asItems = materialsAreItems();
  const items = pickerItemNames().filter(n => !q || n.toLowerCase().includes(q)).sort(byName);
  const mats = asItems ? materialNames().filter(n => !q || n.toLowerCase().includes(q)).sort(byName) : [];
  const fits = pickerFittings().filter(([p]) => !q || p.name.toLowerCase().includes(q));
  const lumps = pickerLumpSums().filter(([b]) => !q || `${b.name} ${b.description || ''}`.toLowerCase().includes(q));
  const group = (title, hint, rows) => rows.length ? `
    <div class="ki-pick-group">
      <div class="d-flex align-items-center justify-content-between mt-2 mb-1">
        <span class="small fw-bold text-uppercase text-muted">${title} <span class="fw-normal text-lowercase">${hint}</span></span>
        <button type="button" class="btn btn-link btn-sm p-0" onclick="pickItemGroup(this)">Tick all</button>
      </div>${rows.join('')}
    </div>` : '';
  list.innerHTML = (group('Your items', '(each at its own rate; you type the size)', mats.map(n => row('m:' + n, escHtml(n) + tag(n))))
    + group(asItems ? 'Other items' : 'Items', '(in the material above; you type the size)', items.map(n => row('i:' + n, escHtml(n) + tag(n))))
    + group('Fittings &amp; accessories', '(quantity 1, at your price)', fits.map(([p, i]) => row('f:' + i, escHtml(p.name) + tag(p.name),
        `<span class="small text-nowrap text-muted ki-unit-rate">₹${Number(p.price || 0).toLocaleString('en-IN')}${p.unit ? ' / ' + escHtml(p.unit) : ''}</span>`)))
    + group('Lump sums', '(one amount each)', lumps.map(([b, i]) => row('l:' + i, escHtml(b.name) + tag(b.name)
        + (b.description ? `<span class="d-block small text-muted fw-normal text-truncate">${escHtml(b.description.split('\n')[0])}</span>` : ''),
        `<span class="small text-nowrap text-muted">₹${Number(b.rate || 0).toLocaleString('en-IN')}</span>`))))
    || '<p class="text-muted small my-3">Nothing matches.</p>';
  countItemPicks();
}
function pickItemGroup(btn) {
  const boxes = btn.closest('.ki-pick-group').querySelectorAll('input[type=checkbox]');
  const all = Array.from(boxes).every(b => b.checked);
  boxes.forEach(b => { b.checked = !all; all ? _itemPicked.delete(b.value) : _itemPicked.add(b.value); });
  countItemPicks();
}
function countItemPicks(box) {
  if (box) box.checked ? _itemPicked.add(box.value) : _itemPicked.delete(box.value);
  const n = _itemPicked.size;
  const btn = document.getElementById('itemPickAdd');
  if (btn) { btn.disabled = !n; btn.textContent = n ? `Add ${n} item${n > 1 ? 's' : ''}` : 'Add items'; }
}
function addItemPicks() {
  const rk = _itemPickRoom;
  const [wood, work] = splitCombo(document.getElementById('itemPickCombo')?.value || DEFAULT_COMBO);
  const keys = Array.from(_itemPicked);
  pickerItemNames().sort(byName).filter(n => keys.includes('i:' + n)).forEach(n => {    // in the list's order (A–Z)
    const ik = _insertItemRow(rk, n, '', '', '', '', wood, work, '', 1, '');
    if (ik) markPending(rk, ik, true);
  });
  materialNames().sort(byName).filter(n => keys.includes('m:' + n)).forEach(n => {    // named after the material, at its rate
    const [w, k] = splitCombo(comboForName(n) || `${n}|`);
    const ik = _insertItemRow(rk, n, '', '', '', '', w, k, '', 1, MATERIAL_DESCS[n] || '');
    if (ik) markPending(rk, ik, true);
  });
  pickerFittings().forEach(([p, i]) => {
    if (keys.includes('f:' + i)) _insertFixedRow(rk, p.name, 1, p.price || 0, p.description || '');
  });
  pickerLumpSums().forEach(([b, i]) => {
    if (keys.includes('l:' + i)) _insertBoqRow(rk, b.name, 1, 'lump sum', b.rate || 0, b.description || '', false, 0, 0, 1, false);
  });
  bootstrap.Modal.getInstance(document.getElementById('itemPickModal'))?.hide();
  if (typeof recalcAll === 'function') recalcAll();
  const first = document.querySelector(`#room_card_${rk} tr.ki-needs-qty input`);
  if (first) { first.scrollIntoView({ block: 'center' }); setTimeout(() => first.focus(), 300); }
}

// ─── BOQ lines ───────────────────────────────────────────────────────────────
// A new, empty line in the room's table (no window): the item name box opens the saved lines; picking one fills its
// unit, rate and description, then the size or quantity box is next
function addBoqLine(rk) {
  const ik = _insertBoqRow(rk, '', '', 'nos', '', '', false, 0, 0, 1, true);
  const nm = document.getElementById('item_name_' + ik);
  if (nm) { nm.scrollIntoView({ block: 'center' }); setTimeout(() => nm.focus(), 50); }
}
function _insertBoqRow(rk, name, quantity, unit, rate, desc, saveDefault, length, width, count, pending, tbc, finish) {
  itemCounter++;
  const ik = 'item_' + itemCounter;
  if (!rooms[rk]) return;
  const qty = quantity !== undefined && quantity !== null ? quantity : 1;     // 0: a rate-only line
  const r = rate !== undefined && rate !== null ? rate : '';
  rooms[rk].items[ik] = { type: 'boq', name: name || '', quantity: parseFloat(qty) || 0, unit: unit || 'nos',
                          unit_price: parseFloat(r) || 0, description: desc || '', save_default: !!saveDefault,
                          pending: !!pending, tbc: !!tbc, finish: finish || '' };
  const tbody = document.getElementById('items_tbody_' + rk);
  if (!tbody) return;
  const tr = document.createElement('tr');
  tr.className = 'item-row item-row-boq';
  tr.id = 'item_row_' + ik;
  tr.innerHTML = `
    <td>
      <textarea class="form-control form-control-sm ki-name" rows="1" id="item_name_${ik}" placeholder="e.g. ${escHtml(BIZ.interiors ? 'False Ceiling' : BIZ.item)}"
                  oninput="autoGrow(this); onBoqField('${rk}','${ik}')" onkeydown="if (event.key === 'Enter') event.preventDefault()"
                  autocomplete="off">${escHtml(name || '')}</textarea>
    </td>
    <td data-label="Qty">
      <input type="number" class="form-control form-control-sm text-center px-1" id="item_qty_${ik}" min="0" step="any"
             value="${qty || ''}" placeholder="—" oninput="onBoqField('${rk}','${ik}')"
             title="Quantity (leave empty for a rate-only line)">
    </td>
    <td data-label="Unit">
      <select class="form-select form-select-sm" id="item_unit_${ik}" title="Unit" ${BOQ ? '' : 'disabled'}
              onchange="syncLumpSum(this, document.getElementById('item_qty_${ik}')); onBoqField('${rk}','${ik}')">${unitOptions(unit || 'nos')}</select>
    </td>
    <td data-label="Rate" class="ki-rate-cell ki-unit-rate-cell">
      <div class="input-group input-group-sm">
        <span class="input-group-text px-1 small text-muted">₹</span>
        <input type="number" class="form-control text-end px-1" id="item_price_${ik}" min="0" step="any"
               value="${r}" oninput="onBoqField('${rk}','${ik}')" title="Rate">
      </div>
    </td>
    <td class="text-center"><span class="badge ki-badge-boq">${BOQ ? 'BOQ' : 'Lump sum'}</span></td>
    <td class="text-center ki-rate-cell ki-line-amount-cell" data-label="Amount"><span class="area-display fw-bold text-primary" id="item_amount_${ik}"></span></td>
    <td class="text-center">
      <div class="ki-line-actions">
        <button type="button" class="btn btn-link ki-move" onclick="moveItem('${rk}','${ik}',-1)" title="Move up" aria-label="Move up"><i class="bi bi-chevron-up"></i></button>
        <button type="button" class="btn btn-outline-danger btn-remove-item" onclick="removeItem('${rk}','${ik}')" title="Remove">
          <i class="bi bi-x-lg"></i>
        </button>
        <button type="button" class="btn btn-link ki-move" onclick="moveItem('${rk}','${ik}',1)" title="Move down" aria-label="Move down"><i class="bi bi-chevron-down"></i></button>
      </div>
    </td>`;
  tbody.appendChild(tr);
  const _nm = document.getElementById('item_name_' + ik); if (_nm) autoGrow(_nm);
  const picked = {}, kept = [];
  _optParts(finish).forEach(p => { const f = _optFind(p); if (f) picked[f.si] = f.opt.name; else kept.push(p); });
  const finishPick = (FINISHES || finish) ? `<div class="ki-finish mb-1 d-none" id="item_finishwrap_${ik}"
        data-prev="${escHtml(finish || '')}" data-kept="${escHtml(kept.join('|'))}">
        ${OPT_SECS.map((sec, si) => `<div class="align-items-center gap-1 mb-1 d-none" id="item_optrow_${ik}_${si}">
          <span class="small text-muted">${escHtml(sec.name)}</span>
          <select class="form-select form-select-sm w-auto" id="item_opt_${ik}_${si}" onchange="onBoqFinish('${rk}','${ik}')"
                  title="Another ${escHtml(sec.name.toLowerCase())} changes the rate by its extra">${sectionOptions(si, picked[si])}</select></div>`).join('')}
        ${kept.length ? `<div class="small text-muted">${escHtml(kept.join(', '))}</div>` : ''}
      </div>` : '';
  addDescRow(tr, ik, desc, `onBoqField('${rk}','${ik}')`,
             finishPick + sizeStrip('boq_' + ik, length, width, count, `onBoqField('${rk}','${ik}')`),
             `<label class="form-check form-check-inline small text-muted mb-0 ki-tbc" for="item_tbc_${ik}"
                     title="The price isn't fixed yet: printed as &quot;Price to follow&quot; and not added to the total">
               <input class="form-check-input" type="checkbox" id="item_tbc_${ik}" ${tbc ? 'checked' : ''}
                      onchange="onBoqField('${rk}','${ik}')"> Price to follow</label>`);
  applyUnitInputs(document.getElementById('item_descrow_' + ik));
  syncLumpSum(document.getElementById('item_unit_' + ik), document.getElementById('item_qty_' + ik));
  const nameInput = document.getElementById('item_name_' + ik);
  if (nameInput && BOQ_SAVED.length) initAutocomplete(nameInput, () => BOQ_SAVED.map(b => b.name));
  onBoqField(rk, ik);
  if (finish === undefined) applyQuoteDefaults(rk, ik);    // a new line (not one loaded from the quotation)
  addPhotoControl(rk, ik);
  addDesignControl(rk, ik);
  addDepthControl(rk, ik);
  addCostControl(rk, ik);
  return ik;
}

function onBoqField(rk, ik) {
  if (!rooms[rk] || !rooms[rk].items[ik]) return;
  // Picking a saved line's name in a row with no rate or description yet fills them in
  const saved = _findBoq(document.getElementById('item_name_' + ik)?.value);
  const priceEl = document.getElementById('item_price_' + ik), descEl = document.getElementById('item_desc_' + ik);
  if (saved && priceEl && priceEl.value === '' && (!descEl || descEl.value === '')) {
    priceEl.value = saved.rate || '';
    const unitEl = document.getElementById('item_unit_' + ik);
    if (unitEl) { unitEl.innerHTML = unitOptions(saved.unit || 'nos'); syncLumpSum(unitEl, document.getElementById('item_qty_' + ik)); }
    if (descEl) { descEl.value = saved.description || ''; autoGrow(descEl); }
    const finWrapNew = document.getElementById('item_finishwrap_' + ik);   // a newly picked line starts on the base options
    if (finWrapNew) {
      OPT_SECS.forEach((sec, si) => { const el = document.getElementById(`item_opt_${ik}_${si}`); if (el) el.innerHTML = sectionOptions(si, ''); });
      finWrapNew.dataset.prev = ''; finWrapNew.dataset.kept = '';
      setTimeout(() => applyQuoteDefaults(rk, ik), 0);       // then the quotation's defaults (after this update)
    }
    // next: the length for a line measured by size, else the quantity (a lump sum: nothing more to type)
    const next = sizeMode(saved.unit) ? document.getElementById(`boq_${ik}_lft`)
               : saved.unit !== 'lump sum' ? document.getElementById('item_qty_' + ik) : null;
    if (next) setTimeout(() => { if (document.activeElement?.id === 'item_name_' + ik || !document.activeElement || document.activeElement === document.body) next.focus(); }, 0);
  }
  const tbc = !!document.getElementById('item_tbc_' + ik)?.checked;
  if (priceEl) {
    priceEl.disabled = tbc;
    priceEl.placeholder = tbc ? 'to follow' : '';
  }
  const keepDefault = rooms[rk].items[ik].save_default;
  const finish = _lineChoices(ik, saved);
  let pending = rooms[rk].items[ik].pending;          // added from "Add from my lines", quantity still to type
  const unitNow = document.getElementById('item_unit_' + ik)?.value || 'nos';
  const size = applySize('boq_' + ik, unitNow, document.getElementById('item_qty_' + ik));
  const quantity   = boqQty(size, document.getElementById('item_qty_' + ik));
  const unit_price = tbc ? 0 : parseFloat(document.getElementById('item_price_' + ik)?.value) || 0;
  rooms[rk].items[ik] = { type: 'boq', name: document.getElementById('item_name_' + ik)?.value.trim() || '',
                          quantity, unit: document.getElementById('item_unit_' + ik)?.value.trim() || 'nos',
                          unit_price, description: descOf(ik), save_default: keepDefault,
                          length: size.length, width: size.width, count: size.count,
                          pending: pending && !(quantity > 0), tbc, finish };
  const rowEl = document.getElementById('item_row_' + ik);
  rowEl?.classList.toggle('ki-needs-qty', rooms[rk].items[ik].pending);
  document.getElementById('item_descrow_' + ik)?.classList.toggle('ki-needs-qty', rooms[rk].items[ik].pending);
  const amtEl = document.getElementById('item_amount_' + ik);
  const needs = sizeMode(unitNow) ? 'type the size' : 'type the qty';
  if (amtEl) amtEl.innerHTML = tbc ? '<span class="small text-warning-emphasis text-nowrap">price to follow</span>'
                              : rooms[rk].items[ik].pending ? `<span class="small text-warning-emphasis text-nowrap">${needs}</span>`
                              : unit_price && quantity ? '₹' + (quantity * unit_price).toLocaleString('en-IN', { maximumFractionDigits: 2 })
                              : (unit_price ? '<span class="small text-muted text-nowrap">rate only</span>' : '—');
  recalcAll();
}

// Another option picked: the rate moves from the old choices' extras to the new ones' (a rate typed by hand moves too)
function onBoqFinish(rk, ik) {
  const wrap = document.getElementById('item_finishwrap_' + ik), priceEl = document.getElementById('item_price_' + ik);
  if (!wrap) return;
  const saved = _findBoq(document.getElementById('item_name_' + ik)?.value);
  const prev = _optExtras(wrap.dataset.prev), now = _lineChoices(ik, saved), next = _optExtras(now);
  const rate = parseFloat(priceEl?.value);
  if (priceEl && rate > 0 && prev.pct > -100) {
    const base = (rate - prev.amt) / (1 + prev.pct / 100);
    priceEl.value = Math.max(Math.round((base * (1 + next.pct / 100) + next.amt) * 100) / 100, 0);
  }
  wrap.dataset.prev = now;
  onBoqField(rk, ik);
}

function _insertFixedRow(rk, name, quantity, unitPrice, desc) {
  itemCounter++;
  const ik = 'item_' + itemCounter;
  if (!rooms[rk]) return;
  const qty = quantity !== undefined && quantity !== null ? quantity : 1;
  const price = unitPrice !== undefined && unitPrice !== null ? unitPrice : '';
  rooms[rk].items[ik] = { type: 'fixed', name: name || '', quantity: parseFloat(qty) || 0, unit_price: parseFloat(price) || 0,
                          description: desc || '' };

  const tbody = document.getElementById('items_tbody_' + rk);
  if (!tbody) return;
  const tr = document.createElement('tr');
  tr.className = 'item-row item-row-fixed';
  tr.id = 'item_row_' + ik;
  tr.innerHTML = `
    <td>
      <div class="ki-ac-wrap">
        <textarea class="form-control form-control-sm ki-name" rows="1" id="item_name_${ik}" placeholder="e.g. ${escHtml(BIZ.interiors ? 'Magic Corner' : BIZ.item)}"
                  oninput="autoGrow(this); onFixedField('${rk}','${ik}')" onkeydown="if (event.key === 'Enter') event.preventDefault()"
                  autocomplete="off">${escHtml(name || '')}</textarea>
      </div>
    </td>
    <td data-label="Qty">
      <input type="number" class="form-control form-control-sm text-center px-1" id="item_qty_${ik}" min="0" step="any"
             value="${qty}" oninput="onFixedField('${rk}','${ik}')" title="Quantity">
    </td>
    <td class="small text-muted text-center" data-label="Unit" id="item_unit_${ik}">${escHtml((_findPrice(name) || {}).unit || 'nos')}</td>
    <td data-label="Rate" class="ki-rate-cell ki-unit-rate-cell">
      <div class="input-group input-group-sm">
        <span class="input-group-text px-1 small text-muted">₹</span>
        <input type="number" class="form-control text-end px-1" id="item_price_${ik}" min="0" step="any"
               value="${price}" oninput="onFixedField('${rk}','${ik}')" title="Price per unit">
      </div>
    </td>
    <td class="text-center"><span class="badge ki-badge-fitting">Fitting</span></td>
    <td class="text-center ki-rate-cell ki-line-amount-cell" data-label="Amount">
      <span class="area-display fw-bold text-primary" id="item_amount_${ik}"></span>
    </td>
    <td class="text-center">
      <div class="ki-line-actions">
        <button type="button" class="btn btn-link ki-move" onclick="moveItem('${rk}','${ik}',-1)" title="Move up" aria-label="Move up"><i class="bi bi-chevron-up"></i></button>
        <button type="button" class="btn btn-outline-danger btn-remove-item" onclick="removeItem('${rk}','${ik}')" title="Remove">
          <i class="bi bi-x-lg"></i>
        </button>
        <button type="button" class="btn btn-link ki-move" onclick="moveItem('${rk}','${ik}',1)" title="Move down" aria-label="Move down"><i class="bi bi-chevron-down"></i></button>
      </div>
    </td>`;
  tbody.appendChild(tr);
  const _nm = document.getElementById('item_name_' + ik); if (_nm) autoGrow(_nm);
  addDescRow(tr, ik, desc, `onFixedField('${rk}','${ik}')`);
  const nameInput = document.getElementById('item_name_' + ik);
  if (nameInput && priceList.length) initAutocomplete(nameInput, () => priceList.map(p => p.name));
  onFixedField(rk, ik);
  addPhotoControl(rk, ik);
  addCostControl(rk, ik);
  return ik;
}

function onFixedField(rk, ik) {
  if (!rooms[rk] || !rooms[rk].items[ik]) return;
  const nameEl  = document.getElementById('item_name_'  + ik);
  const qtyEl   = document.getElementById('item_qty_'   + ik);
  const priceEl = document.getElementById('item_price_' + ik);
  // Picking a price-list name in an empty-price row fills the price
  const match = _findPrice(nameEl?.value);
  if (match && priceEl && priceEl.value === '') priceEl.value = match.price;
  const unitCell = document.getElementById('item_unit_' + ik);
  if (unitCell) unitCell.textContent = (match && match.unit) || 'nos';
  const quantity   = parseFloat(qtyEl?.value) || 0;
  const unit_price = parseFloat(priceEl?.value) || 0;
  const wasPending = rooms[rk].items[ik].pending;
  rooms[rk].items[ik] = { type: 'fixed', name: nameEl?.value.trim() || '', quantity, unit_price, description: descOf(ik) };
  if (wasPending) markPending(rk, ik, !(quantity > 0));
  const amtEl = document.getElementById('item_amount_' + ik);
  if (amtEl) amtEl.textContent = '₹' + (quantity * unit_price).toLocaleString('en-IN', { maximumFractionDigits: 0 });
  recalcAll();
}

// Serialise one item for the server; returns null if incomplete
// Editing a template (no customer): a line without its size or quantity yet is kept as it is, filled in on each
// quotation made from the template
const TEMPLATE_EDIT = !!CATALOG.templateEdit;
function _pendingPayload(item) {
  const desc = item.description ? { description: item.description } : {};
  if (item.type === 'boq') return { type: 'boq', name: item.name, unit: item.unit || 'nos', quantity: 0,
                                    unit_price: item.unit_price || 0, pending: true,
                                    ...(item.finish ? { finish: item.finish } : {}), ...desc };
  if (item.type === 'fixed') return { type: 'fixed', name: item.name, quantity: 1, unit_price: item.unit_price || 0,
                                      pending: true, ...desc };
  return { name: item.name, wood_type: item.wood_type, work_type: item.work_type, count: 1, pending: true,
           plywood: usesPly(item.wood_type) ? (item.plywood || '') : '', ...desc };
}
function _itemPayload(item) {
  if (item.type === 'fixed' || item.type === 'boq') {
    // a BOQ line with no quantity is a rate-only line (printed with its rate, not added to the total)
    if (!item.name || !(item.type === 'boq' ? item.quantity >= 0 : item.quantity > 0) || !(item.unit_price >= 0)) return null;
    return { type: item.type, name: item.name, quantity: item.quantity, unit_price: item.unit_price,
             ...(item.type === 'boq' ? { unit: item.unit || 'nos', ...(item.save_default ? { save_default: true } : {}),
                                         ...(item.tbc ? { tbc: true } : {}),
                                         ...(item.finish ? { finish: item.finish } : {}),
                                         ...(item.length ? { length: item.length, width: item.width || 0, count: item.count || 1 } : {}) } : {}),
             ...(item.description ? { description: item.description } : {}) };
  }
  const lDec = ftInToDecimal(item.lengthFt || 0, item.lengthIn || 0);
  const wDec = ftInToDecimal(item.widthFt  || 0, item.widthIn  || 0);
  if (item.name && !(lDec > 0 && wDec > 0) && item.areaTyped > 0) {      // the area typed directly, no size
    return { name: item.name, length: 0, width: 0, count: 1, area: item.areaTyped, size_mode: 'area',
             wood_type: item.wood_type, work_type: item.work_type,
             plywood: usesPly(item.wood_type) ? (item.plywood || '') : '',
             ...(item.description ? { description: item.description } : {}) };
  }
  if (!item.name || lDec <= 0 || wDec <= 0) return null;
  const count = Math.max(parseInt(item.count || 1, 10) || 1, 1);
  return {
    name: item.name, length: lDec, width: wDec, count,
    wood_type: item.wood_type, work_type: item.work_type,
    plywood: usesPly(item.wood_type) ? (item.plywood || '') : '',
    area: parseFloat((lDec * wDec * count).toFixed(4)),
    ...(item.description ? { description: item.description } : {})
  };
}

function saveItemFromModal() {
  const nameEl = document.getElementById('modal_item_name');
  const name   = nameEl?.value.trim() || '';
  if (!name) { if (nameEl) nameEl.classList.add('is-invalid'); return; }
  if (nameEl) nameEl.classList.remove('is-invalid');

  const desc = document.getElementById('modal_item_desc')?.value.trim() || '';
  if (modalItemType === 'boq' || modalItemType === 'lump') {
    const qtyEl = document.getElementById('modal_boq_qty'), rateEl = document.getElementById('modal_boq_rate');
    const qty = qtyEl?.value === '' ? 0 : parseFloat(qtyEl?.value);      // empty: a rate-only line
    const rate = rateEl?.value === '' ? 0 : parseFloat(rateEl?.value);
    qtyEl?.classList.toggle('is-invalid', isNaN(qty) || qty < 0);
    rateEl?.classList.toggle('is-invalid', isNaN(rate) || rate < 0);
    if (isNaN(qty) || qty < 0 || isNaN(rate) || rate < 0) return;
    const mUnit = document.getElementById('modal_boq_unit')?.value.trim() || 'nos';
    const mSize = applySize('modal_boq', mUnit, qtyEl);
    _insertBoqRow(_modalRoomKey, name, mSize.qty !== null ? mSize.qty : qty, mUnit, rate, desc,
                  !!document.getElementById('modal_boq_default')?.checked, mSize.length, mSize.width, mSize.count);
    const inst = bootstrap.Modal.getInstance(document.getElementById('itemModal'));
    if (inst) inst.hide();
    return;
  }
  if (modalItemType === 'fixed') {
    const qty   = parseFloat(document.getElementById('modal_item_qty')?.value) || 0;
    const price = parseFloat(document.getElementById('modal_item_price')?.value);
    const qtyEl = document.getElementById('modal_item_qty');
    const priceEl = document.getElementById('modal_item_price');
    qtyEl?.classList.toggle('is-invalid', !(qty > 0));
    priceEl?.classList.toggle('is-invalid', isNaN(price) || price < 0);
    if (!(qty > 0) || isNaN(price) || price < 0) return;
    _insertFixedRow(_modalRoomKey, name, qty, price, desc);
    const inst = bootstrap.Modal.getInstance(document.getElementById('itemModal'));
    if (inst) inst.hide();
    return;
  }

  const lFt  = parseFloat(document.getElementById('modal_item_lft')?.value) || 0;
  const lIn  = parseFloat(document.getElementById('modal_item_lin')?.value) || 0;
  const wFt  = parseFloat(document.getElementById('modal_item_wft')?.value) || 0;
  const wIn  = parseFloat(document.getElementById('modal_item_win')?.value) || 0;
  const [wood, work] = splitCombo(document.getElementById('modal_item_combo')?.value || DEFAULT_COMBO);
  const ply = document.getElementById('modal_item_ply')?.value || '';
  const cnt = Math.min(Math.max(parseInt(document.getElementById('modal_item_count')?.value, 10) || 1, 1), 999);

  const areaIn = document.getElementById('modal_item_area');
  const typedArea = areaIn && areaIn.dataset.typed ? parseFloat(areaIn.value) / UNITS.areaFactor : 0;   // kept in sqft
  const mk = _insertItemRow(_modalRoomKey, name, lFt, lIn, wFt, wIn, wood, work, ply, cnt, desc);
  const dep = ftInToDecimal(parseFloat(document.getElementById('modal_item_dft')?.value) || 0,
                            Math.min(parseFloat(document.getElementById('modal_item_din')?.value) || 0, 11));
  if (dep > 0) {                                    // the Depth typed in the window: onto the line's own box
    setDepth(_modalRoomKey, mk, Math.round(dep * 10000) / 10000);
    const v = decimalToFtIn(dep), f = document.getElementById('item_dft_' + mk), i = document.getElementById('item_din_' + mk);
    if (f) f.value = v.ft; if (i) i.value = v.inch;
  }
  if (typedArea > 0 && !(ftInToDecimal(lFt, lIn) > 0 && ftInToDecimal(wFt, wIn) > 0)) setTypedArea(_modalRoomKey, mk, typedArea);

  const modalEl = document.getElementById('itemModal');
  const instance = bootstrap.Modal.getInstance(modalEl);
  if (instance) instance.hide();
}

// Internal: inserts an item row directly into the table (used when loading
// existing data and after modal save).
function _insertItemRow(rk, presetName, presetLFt, presetLIn, presetWFt, presetWIn, presetWood, presetWork, presetPly, presetCount, presetDesc) {
  itemCounter++;
  const ik = 'item_' + itemCounter;
  if (!rooms[rk]) return;

  const lFt  = presetLFt  !== undefined ? presetLFt  : '';
  const lIn  = presetLIn  !== undefined ? presetLIn  : '';
  const wFt  = presetWFt  !== undefined ? presetWFt  : '';
  const wIn  = presetWIn  !== undefined ? presetWIn  : '';
  const wood = presetWood || CATALOG.defaultWood;
  const work = presetWood ? (presetWork || '') : CATALOG.defaultWork;   // '' is a real value (single-rate material)
  const name = presetName || '';

  const count = Math.max(parseInt(presetCount || 1, 10) || 1, 1);
  const lDec = ftInToDecimal(lFt, lIn);
  const wDec = ftInToDecimal(wFt, wIn);
  const area  = parseFloat((lDec * wDec * count).toFixed(4));

  const ply = presetPly || '';
  rooms[rk].items[ik] = {
    name, lengthFt: lFt, lengthIn: lIn, widthFt: wFt, widthIn: wIn,
    wood_type: wood, work_type: work, plywood: ply, count, area, description: presetDesc || ''
  };

  const tbody = document.getElementById('items_tbody_' + rk);
  if (!tbody) return;

  const tr = document.createElement('tr');
  tr.className = 'item-row';
  tr.id = 'item_row_' + ik;
  tr.innerHTML = `
    <td>
      <div class="ki-ac-wrap">
        <textarea class="form-control form-control-sm ki-name" rows="1" id="item_name_${ik}" placeholder="e.g. ${escHtml(BIZ.item)}"
                  oninput="autoGrow(this); onItemField('${rk}','${ik}')" onkeydown="if (event.key === 'Enter') event.preventDefault()"
                  autocomplete="off">${escHtml(name)}</textarea>
      </div>
    </td>
    <td>
      <div class="input-group input-group-sm">
        <input type="number" class="form-control text-center px-1"
               id="item_lft_${ik}" placeholder="0" min="0" max="999" step="1"
               value="${lFt}" oninput="onItemField('${rk}','${ik}')"
               style="max-width:52px" title="Feet">
        <span class="input-group-text px-1 small text-muted">ft</span>
        <input type="number" class="form-control text-center px-1"
               id="item_lin_${ik}" placeholder="0" min="0" max="11" step="1"
               value="${lIn}" oninput="onItemField('${rk}','${ik}')"
               style="max-width:52px" title="Inches (0–11)">
        <span class="input-group-text px-1 small text-muted">in</span>
      </div>
    </td>
    <td>
      <div class="input-group input-group-sm">
        <input type="number" class="form-control text-center px-1"
               id="item_wft_${ik}" placeholder="0" min="0" max="999" step="1"
               value="${wFt}" oninput="onItemField('${rk}','${ik}')"
               style="max-width:52px" title="Feet">
        <span class="input-group-text px-1 small text-muted">ft</span>
        <input type="number" class="form-control text-center px-1"
               id="item_win_${ik}" placeholder="0" min="0" max="11" step="1"
               value="${wIn}" oninput="onItemField('${rk}','${ik}')"
               style="max-width:52px" title="Inches (0–11)">
        <span class="input-group-text px-1 small text-muted">in</span>
      </div>
    </td>
    <td>
      <input type="number" class="form-control form-control-sm text-center px-1" id="item_cnt_${ik}"
             min="1" max="999" step="1" value="${count}" oninput="onItemField('${rk}','${ik}')"
             style="max-width:60px" title="How many identical pieces (No's)">
    </td>
    <td>
      <select class="form-select form-select-sm"
              id="item_combo_${ik}"
              onchange="onItemField('${rk}','${ik}')">
        ${buildComboOptions(wood, work)}
      </select>
      ${PLY.enabled ? `<div id="item_ply_wrap_${ik}" class="mt-1" style="${usesPly(wood) ? '' : 'display:none'}">
        <select class="form-select form-select-sm" id="item_ply_${ik}" title="Plywood for this item"
                onchange="onItemField('${rk}','${ik}')">${plyOptions(ply)}</select></div>` : ''}
    </td>
    <td class="text-center">
      <input type="number" class="form-control form-control-sm text-center fw-bold text-primary px-1 ki-area-input"
             id="item_area_${ik}" min="0" step="any" inputmode="decimal" placeholder="0"
             value="${area > 0 ? showArea(area) : ''}" oninput="onAreaTyped('${rk}','${ik}')"
             title="Type the height and width, or the ${UNITS.areaLabel} directly" aria-label="Area in ${UNITS.areaLabel}">
    </td>
    <td class="text-center">
      <div class="ki-line-actions">
        <button type="button" class="btn btn-link ki-move" onclick="moveItem('${rk}','${ik}',-1)" title="Move up" aria-label="Move up"><i class="bi bi-chevron-up"></i></button>
        <button type="button" class="btn btn-outline-danger btn-remove-item" onclick="removeItem('${rk}','${ik}')" title="Remove">
          <i class="bi bi-x-lg"></i>
        </button>
        <button type="button" class="btn btn-link ki-move" onclick="moveItem('${rk}','${ik}',1)" title="Move down" aria-label="Move down"><i class="bi bi-chevron-down"></i></button>
      </div>
    </td>
  `;
  tbody.appendChild(tr);
  const _nm = document.getElementById('item_name_' + ik); if (_nm) autoGrow(_nm);
  addDescRow(tr, ik, presetDesc, `onItemField('${rk}','${ik}')`);
  applyUnitInputs(tr);
  // Wire up autocomplete for item name input
  const itemNameInput = document.getElementById('item_name_' + ik);
  const comboSel = document.getElementById('item_combo_' + ik), descBox = document.getElementById('item_desc_' + ik);
  if (descBox && presetDesc && MATERIAL_DESCS[presetWood] === presetDesc) descBox.dataset.matDesc = presetDesc;
  comboSel?.addEventListener('change', () => fillMaterialDesc(comboSel, descBox));
  if (itemNameInput) {
    initAutocomplete(itemNameInput, measuredNameSuggestions);
    itemNameInput.addEventListener('input', () => pickMaterialFromName(itemNameInput, document.getElementById('item_combo_' + ik),
                                                                       document.getElementById('item_desc_' + ik)));
  }
  if (area > 0) recalcAll();
  addPhotoControl(rk, ik);
  addDesignControl(rk, ik);
  addDepthControl(rk, ik);
  addCostControl(rk, ik);
  return ik;
}

// A line from a starting quotation still waiting for its size (or quantity): highlighted until typed, and removed on
// saving if left empty (after asking)
function markPending(rk, ik, on) {
  if (!rooms[rk] || !rooms[rk].items[ik]) return;
  rooms[rk].items[ik].pending = !!on;
  document.getElementById('item_row_' + ik)?.classList.toggle('ki-needs-qty', !!on);
  document.getElementById('item_descrow_' + ik)?.classList.toggle('ki-needs-qty', !!on);
}

// Up / down beside each line: the room's lines in the order you want (saved, PDF and link in that order)
function moveItem(rk, ik, dir) {
  const items = rooms[rk]?.items;
  if (!items) return;
  const keys = Object.keys(items), i = keys.indexOf(ik), j = i + dir;
  if (i < 0 || j < 0 || j >= keys.length) return;
  const other = keys[j];
  [keys[i], keys[j]] = [keys[j], keys[i]];
  keys.forEach(k => { const v = items[k]; delete items[k]; items[k] = v; });   // the order the lines are saved in
  const rowsOf = k => [document.getElementById('item_row_' + k), document.getElementById('item_descrow_' + k)].filter(Boolean);
  const mine = rowsOf(ik), theirs = rowsOf(other);
  if (!mine.length || !theirs.length) return;
  if (dir < 0) theirs[0].before(...mine); else theirs[theirs.length - 1].after(...mine);
  mine[0].querySelector(`.ki-move[title="${dir < 0 ? 'Move up' : 'Move down'}"]`)?.focus();
}

function removeItem(rk, ik) {
  const row = document.getElementById('item_row_' + ik);
  _destroyAc(row);
  if (row) row.remove();
  document.getElementById('item_descrow_' + ik)?.remove();
  if (rooms[rk] && rooms[rk].items) delete rooms[rk].items[ik];
  delete itemCosts[ik];
  delete itemDepths[ik];
  recalcAll();
}

function onItemField(rk, ik) {
  if (!rooms[rk] || !rooms[rk].items[ik]) return;

  const nameEl  = document.getElementById('item_name_'  + ik);
  const lFtEl   = document.getElementById('item_lft_'   + ik);
  const lInEl   = document.getElementById('item_lin_'   + ik);
  const wFtEl   = document.getElementById('item_wft_'   + ik);
  const wInEl   = document.getElementById('item_win_'   + ik);
  const comboEl = document.getElementById('item_combo_' + ik);
  const areaEl  = document.getElementById('item_area_'  + ik);

  // Clamp inches 0–11
  if (lInEl && parseInt(lInEl.value) > 11) lInEl.value = 11;
  if (wInEl && parseInt(wInEl.value) > 11) wInEl.value = 11;

  const lFt  = parseFloat(lFtEl?.value) || 0;
  const lIn  = parseFloat(lInEl?.value) || 0;
  const wFt  = parseFloat(wFtEl?.value) || 0;
  const wIn  = parseFloat(wInEl?.value) || 0;

  const cntEl = document.getElementById('item_cnt_' + ik);
  const count = Math.min(Math.max(parseInt(cntEl?.value, 10) || 1, 1), 999);
  const lDec = ftInToDecimal(lFt, lIn);
  const wDec = ftInToDecimal(wFt, wIn);
  const sized = lDec > 0 && wDec > 0;
  // An area typed directly (no size): kept until a length and width are typed
  const typed = sized ? null : (rooms[rk].items[ik].areaTyped || null);
  const area  = sized ? parseFloat((lDec * wDec * count).toFixed(4)) : (typed || 0);

  const comboParts = splitCombo(comboEl?.value || DEFAULT_COMBO);
  const plyEl = document.getElementById('item_ply_' + ik);
  const wasPending = rooms[rk].items[ik].pending;
  rooms[rk].items[ik] = {
    name:      nameEl?.value.trim() || '',
    lengthFt:  lFt, lengthIn: lIn,
    widthFt:   wFt, widthIn:  wIn,
    wood_type: comboParts[0],
    work_type: comboParts[1],
    plywood:   plyEl ? plyEl.value : '',
    count,
    area,
    areaTyped: typed,
    description: descOf(ik)
  };
  if (wasPending) markPending(rk, ik, !(area > 0));
  syncPlyVisibility(ik, comboParts[0]);

  if (areaEl && document.activeElement !== areaEl) areaEl.value = area > 0 ? showArea(area) : '';
  areaEl?.classList.toggle('ki-area-typed', !!typed);
  recalcAll();
}

// The area typed straight into a measured line (in the business's area unit): its length and width are cleared,
// No's goes back to 1, and the line is priced on that area
function onAreaTyped(rk, ik) {
  if (!rooms[rk] || !rooms[rk].items[ik]) return;
  const v = parseFloat(document.getElementById('item_area_' + ik)?.value);
  ['item_lft_', 'item_lin_', 'item_wft_', 'item_win_'].forEach(p => { const el = document.getElementById(p + ik); if (el) el.value = ''; });
  const cnt = document.getElementById('item_cnt_' + ik); if (cnt) cnt.value = 1;
  rooms[rk].items[ik].areaTyped = v > 0 ? parseFloat((v / UNITS.areaFactor).toFixed(4)) : null;   // kept in sqft
  onItemField(rk, ik);
}
function setTypedArea(rk, ik, sqft) {
  const el = document.getElementById('item_area_' + ik);
  if (!el || !(sqft > 0)) return;
  el.value = showArea(sqft);
  onAreaTyped(rk, ik);
}

// ─── Calculations ─────────────────────────────────────────────────────────────
function recalcAll() {
  const comboAreas = {};  // { 'wood|work': area }
  let totalArea = 0;

  let fixedTotal = 0, boqTotal = 0;
  _costTotal = 0; _costMissing = 0;
  Object.entries(rooms).forEach(([rk, room]) => {
    let roomArea = 0, roomPriced = 0, hasMeasured = false, hasPriced = false;
    if (COSTS) Object.entries(room.items).forEach(([ik, item]) => {      // your cost and profit, line by line
      const c = _lineCost(item, ik);
      if (c === null) { if (item.name) _costMissing++; } else _costTotal += c;
      _renderLineCost(rk, ik, item);
    });
    Object.values(room.items).forEach(item => {
      if (item.type === 'fixed' || item.type === 'boq') {
        const amt = (item.quantity || 0) * (item.unit_price || 0);
        if (item.type === 'fixed') fixedTotal += amt; else boqTotal += amt;
        roomPriced += amt; hasPriced = true;
        return;
      }
      hasMeasured = true;
      const a = item.area || 0;
      roomArea += a;
      totalArea += a;
      const key = priceKey(item.wood_type, item.work_type, item.plywood);
      comboAreas[key] = (comboAreas[key] || 0) + a;
    });
    const badge = document.getElementById('room_total_badge_' + rk);
    // a room priced line by line shows its amount; one with measured items, its area
    if (badge) badge.textContent = hasPriced && !hasMeasured
      ? '₹' + roomPriced.toLocaleString('en-IN', { maximumFractionDigits: 0 })
      : showArea(roomArea) + ' ' + UNITS.areaLabel;
    updateRoomHeader(rk, hasMeasured, hasPriced);
  });

  let grandTotal = fixedTotal + boqTotal;
  Object.entries(comboAreas).forEach(([key, area]) => { grandTotal += area * (itemRates[key] || 0); });

  renderSummary(comboAreas, grandTotal, fixedTotal, boqTotal);

  const fmt = '₹' + grandTotal.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const gtEl = document.getElementById('grand-total-display');
  if (gtEl) gtEl.textContent = fmt;

  _updateFinalTotal(grandTotal);

  // Update boards estimate (8×4 ft = 32 sqft per board)
  const boardsBox  = document.getElementById('boards-estimate');
  const boardsArea = document.getElementById('boards-total-area');
  const boardsCnt  = document.getElementById('boards-count');
  if (boardsBox) {
    if (totalArea > 0) {
      boardsBox.style.display = '';
      if (boardsArea) boardsArea.textContent = showArea(totalArea) + ' ' + UNITS.areaLabel;
      if (boardsCnt)  boardsCnt.textContent  = '~' + Math.ceil(totalArea / 32);
    } else {
      boardsBox.style.display = 'none';
    }
  }

  // Auto-save draft whenever the cost summary recalculates (room/item change)
  scheduleDraftSave();
}

function _updateFinalTotal(grandTotal) {
  const typeEl  = document.getElementById('discount_type_select');
  const valEl   = document.getElementById('discount_value_input');
  const rowEl   = document.getElementById('discount_row');
  const discEl  = document.getElementById('discount-amount-display');
  const finalEl = document.getElementById('final-total-display');
  const mobEl   = document.getElementById('final-total-mobile');
  const typeField = document.getElementById('discount_type_field');
  const valField  = document.getElementById('discount_value_field');

  const dtype = typeEl ? typeEl.value : 'none';
  const dval  = parseFloat(valEl ? valEl.value : 0) || 0;

  let discountAmount = 0;
  if (dtype === 'percentage') {
    discountAmount = grandTotal * dval / 100;
  } else if (dtype === 'fixed') {
    discountAmount = Math.min(dval, grandTotal);
  }
  discountAmount = Math.max(0, discountAmount);
  // Extra charges (delivery…): for the whole quotation, added after the discount (never discounted)
  const finalTotal = Math.max(0, grandTotal - discountAmount) + extraChargesTotal();

  // Show/hide discount row
  if (rowEl) rowEl.style.display = (dtype !== 'none' && dval > 0) ? 'flex' : 'none';
  if (discEl) discEl.textContent = '- ₹' + discountAmount.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // GST on quotations (turned on per business): Total, GST, then the grand total with GST
  const gstRate = CATALOG.gstRate || 0;
  const gst = Math.round(finalTotal * gstRate) / 100;
  const money = v => '₹' + v.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const preEl = document.getElementById('pre-gst-display'), gstEl = document.getElementById('gst-display');
  if (preEl) preEl.textContent = money(finalTotal);
  if (gstEl) gstEl.textContent = money(gst);
  const finalFmt = money(finalTotal + gst);
  if (finalEl) finalEl.textContent = finalFmt;
  if (mobEl)   mobEl.textContent   = finalFmt;
  renderProfit(finalTotal);

  // Sync hidden form fields
  if (typeField) typeField.value = dtype;
  if (valField)  valField.value  = dval;
}

// ── Extra charges: name + amount rows, kept as JSON in the hidden field extra_charges ──
function _extraChargeRow(c) {
  const wrap = document.getElementById('extra-charges-rows');
  if (!wrap) return;
  const row = document.createElement('div');
  row.className = 'd-flex gap-1 align-items-center mb-2 ki-extra-charge';
  row.innerHTML = '<input type="text" class="form-control form-control-sm" list="extra-charge-names" maxlength="60" placeholder="e.g. Delivery charges" data-x="name">'
    + '<input type="number" class="form-control form-control-sm" min="0" step="0.01" placeholder="₹" style="max-width:6.5rem" data-x="amount">'
    + '<button type="button" class="btn btn-sm btn-link text-danger px-1" title="Remove this charge" aria-label="Remove this charge"><i class="bi bi-x-lg"></i></button>';
  row.querySelector('[data-x="name"]').value = c.name || '';
  row.querySelector('[data-x="amount"]').value = c.amount || '';
  row.querySelectorAll('input').forEach(el => el.addEventListener('input', onExtraChargesChange));
  row.querySelector('button').addEventListener('click', () => { row.remove(); onExtraChargesChange(); });
  wrap.appendChild(row);
  return row;
}

function addExtraCharge() {
  const row = _extraChargeRow({});
  if (row) row.querySelector('[data-x="name"]').focus();
}

function extraCharges() {
  return [...document.querySelectorAll('#extra-charges-rows .ki-extra-charge')].map(row => ({
    name: row.querySelector('[data-x="name"]').value.trim(),
    amount: parseFloat(row.querySelector('[data-x="amount"]').value) || 0,
  })).filter(c => c.name && c.amount > 0);
}

function extraChargesTotal() {
  const field = document.getElementById('extra_charges_field');
  if (field) field.value = JSON.stringify(extraCharges());
  return extraCharges().reduce((t, c) => t + c.amount, 0);
}

function initExtraCharges() {
  const field = document.getElementById('extra_charges_field');
  if (!field) return;
  let saved = [];
  try { saved = JSON.parse(field.value || '[]'); } catch (e) { saved = []; }
  (Array.isArray(saved) ? saved : []).forEach(_extraChargeRow);
}

function onExtraChargesChange() { onDiscountChange(); }

function onDiscountChange() {
  const typeEl = document.getElementById('discount_type_select');
  const valEl  = document.getElementById('discount_value_input');
  const dtype  = typeEl ? typeEl.value : 'none';

  // Show input only when a discount type is selected
  if (valEl) valEl.style.display = dtype !== 'none' ? 'block' : 'none';

  // Recalc with current grand total
  const gtEl = document.getElementById('grand-total-display');
  let grandTotal = 0;
  if (gtEl) {
    grandTotal = parseFloat(gtEl.textContent.replace(/[₹,]/g, '')) || 0;
  }
  _updateFinalTotal(grandTotal);
}

const COMBO_COLORS = {
  'Acrylic|Box Work':    { bg:'#dbeafe', color:'#1e40af' },
  'Acrylic|Frame Work':  { bg:'#bfdbfe', color:'#1e3a8a' },
  'Laminates|Box Work':  { bg:'#dcfce7', color:'#166534' },
  'Laminates|Frame Work':{ bg:'#bbf7d0', color:'#14532d' },
  'Veneer|Box Work':     { bg:'#ffedd5', color:'#9a3412' },
  'Veneer|Frame Work':   { bg:'#fed7aa', color:'#7c2d12' },
};

function renderSummary(comboAreas, grandTotal, fixedTotal, boqTotal) {
  const panel = document.getElementById('summary-content');
  if (!panel) return;
  const hasData = Object.values(comboAreas).some(a => a > 0) || fixedTotal > 0 || boqTotal > 0;
  if (!hasData) {
    panel.innerHTML = `<p class="text-muted text-center small py-2">Add ${BIZ.sections.toLowerCase()} and items to see cost breakdown.</p>`;
    return;
  }
  let html = '<div class="small fw-semibold text-muted mb-1">Cost Breakdown</div>';
  Object.entries(comboAreas).forEach(([key, area]) => {
    if (area <= 0) return;
    const rate = itemRates[key] || 0;
    const parts = parseKey(key);
    const label = keyLabel(key);
    const base = `${parts[0]}|${parts[1]}`;
    const c = COMBO_COLORS[base] || colorFor(base);
    html += `
      <div class="summary-wood-row">
        <span class="summary-wood-label">
          <span class="badge me-1" style="background:${c.bg};color:${c.color}">${escHtml(label)}</span>
        </span>
        <span class="text-muted small">${showArea(area)} ${escHtml(UNITS.areaLabel)}</span>
        <span class="summary-wood-value ki-rate ki-line-amount">₹${(area*rate).toLocaleString('en-IN',{minimumFractionDigits:0,maximumFractionDigits:0})}</span>
      </div>`;
  });
  if (fixedTotal > 0) {
    html += `
      <div class="summary-wood-row">
        <span class="summary-wood-label"><span class="badge me-1 ki-badge-fitting">${escHtml(CATALOG.fixedLabel || 'Fittings & Accessories')}</span></span>
        <span class="text-muted small"></span>
        <span class="summary-wood-value">₹${fixedTotal.toLocaleString('en-IN',{minimumFractionDigits:0,maximumFractionDigits:0})}</span>
      </div>`;
  }
  if (boqTotal > 0) {
    html += `
      <div class="summary-wood-row">
        <span class="summary-wood-label"><span class="badge me-1 ki-badge-boq">${escHtml(CATALOG.boqLabel || 'Other work')}</span></span>
        <span class="text-muted small"></span>
        <span class="summary-wood-value">₹${boqTotal.toLocaleString('en-IN',{minimumFractionDigits:0,maximumFractionDigits:0})}</span>
      </div>`;
  }
  panel.innerHTML = html;
}

// ─── Form Submission ───────────────────────────────────────────────────────────
// Validates and builds rooms payload. Returns true if valid, false otherwise.
function _validateForm() {
  const nameEl   = document.getElementById('customer_name');
  const mobileEl = document.getElementById('mobile');
  let valid = true;

  [nameEl, mobileEl].forEach(el => {
    if (el && !el.value.trim()) { el.classList.add('is-invalid'); valid = false; }
    else if (el) el.classList.remove('is-invalid');
  });

  const roomsPayload = [];
  let hasItem = false;

  Object.entries(rooms).forEach(([rk, room]) => {
    const nameInput = document.getElementById('room_name_' + rk);
    const roomName  = nameInput ? nameInput.value.trim() : room.name;
    if (!roomName) return;

    const itemsPayload = [];
    Object.entries(room.items).forEach(([ik, item]) => {
      const p = _itemPayload(item) || (TEMPLATE_EDIT && item.pending && item.name ? _pendingPayload(item) : null);
      if (!p) return;
      if (itemPhotos[ik]) p.image_id = itemPhotos[ik];
      if (itemDesigns[ik]) p.design = itemDesigns[ik];
      if (itemDepths[ik]) p.depth = itemDepths[ik];
      if (COSTS) p.cost = itemCosts[ik] ?? '';
      itemsPayload.push(p);
      hasItem = true;
    });

    const desc = roomDescriptionValues(rk).join('\n');
    if (itemsPayload.length > 0) roomsPayload.push({ name: roomName, items: itemsPayload, description: desc });
  });

  // The numbers must be right: no BOQ line may print without its price by mistake
  const problems = _boqProblems();
  if (problems.length) {
    problems.forEach(p => p.el?.classList.add('is-invalid'));
    showFormAlert(problems.slice(0, 5).map(p => escHtml(p.text)).join('<br>')
                  + (problems.length > 5 ? `<br>…and ${problems.length - 5} more` : ''), 'danger');
    setTimeout(() => { problems[0].el?.scrollIntoView({ block: 'center' }); problems[0].el?.focus({ preventScroll: true }); }, 600);
    return false;
  }

  if (!hasItem) {
    showFormAlert(`Please add at least one ${BIZ.section.toLowerCase()} with one complete item (name and size, or name, quantity and price).`, 'warning');
    valid = false;
  }

  if (!valid) return false;
  // Lines still waiting for a size or quantity (from a starting quotation or "Add from my lines"): the ones this home
  // doesn't need are left like that, so they're removed on saving (after asking) — never printed without an amount
  const pending = TEMPLATE_EDIT ? [] : Object.entries(rooms).flatMap(([rk, r]) => Object.entries(r.items)
    .filter(([, i]) => i.pending).map(([ik, i]) => ({ rk, ik, name: i.name })));
  if (pending.length) {
    const names = pending.slice(0, 6).map(p => p.name).join(', ') + (pending.length > 6 ? '…' : '');
    if (!confirm(`${pending.length} line${pending.length > 1 ? 's have' : ' has'} no size or quantity (${names}).\n\n`
        + `OK: remove ${pending.length > 1 ? 'them' : 'it'} from this quotation and save.\n`
        + 'Cancel: go back and fill them in.')) {
      document.querySelector('tr.ki-needs-qty')?.scrollIntoView({ block: 'center' });
      return false;
    }
    pending.forEach(p => removeItem(p.rk, p.ik));
    return _validateForm();
  }
  document.getElementById('rooms_data_field').value = JSON.stringify(roomsPayload);
  return true;
}

// BOQ lines that would print wrong: [{text, el}] — a line with numbers but no item name (it would be left out), or a
// line with a quantity but no rate (it would add ₹0). "Price to follow" is the way to leave a price out on purpose.
function _boqProblems() {
  const out = [];
  Object.entries(rooms).forEach(([rk, room]) => {
    const roomName = document.getElementById('room_name_' + rk)?.value.trim() || 'A room';
    Object.entries(room.items).forEach(([ik, it]) => {
      if (it.type !== 'boq') return;
      const qtyEl = document.getElementById('item_qty_' + ik), rateEl = document.getElementById('item_price_' + ik);
      [qtyEl, rateEl, document.getElementById('item_name_' + ik)].forEach(e => e?.classList.remove('is-invalid'));
      const typedRate = (rateEl?.value || '') !== '' && parseFloat(rateEl.value) >= 0;   // a typed 0: free, on purpose
      if (!it.name) {
        if (it.quantity > 0 || typedRate)
          out.push({ text: `${roomName}: a line has a quantity or rate but no item name. Type the name, or remove the line.`,
                     el: document.getElementById('item_name_' + ik) });
        return;
      }
      if (it.tbc || it.pending) return;         // still waiting for a size: filled in, or removed on saving
      if (NO_RATES && !typedRate) {             // an employee who can't see rates: a new line is "price to follow"
        it.tbc = true;
        const t = document.getElementById('item_tbc_' + ik); if (t) t.checked = true;
        return;
      }
      if (it.quantity > 0 && !typedRate)
        out.push({ text: `${roomName} → ${it.name}: no rate. Type the rate, or tick "Price to follow".`, el: rateEl });
      else if (!(it.quantity > 0) && !typedRate)
        out.push({ text: `${roomName} → ${it.name}: no quantity and no rate. Type them, tick "Price to follow", or remove the line.`, el: qtyEl });
    });
  });
  return out;
}

function validateAndSubmit() {
  if (!_validateForm()) return false;
  return true;
}

// ─── Helpers ──────────────────────────────────────────────────────────────────
function buildComboOptions(wood, work) {
  const combos = (CATALOG.combos || []).slice();
  const current = `${wood}|${work || ''}`;
  if (wood && !combos.some(c => c.value === current)) {          // e.g. a material hidden since: keep it
    combos.push({ value: current, label: comboLabel(wood, work) + ' (hidden)' });
  }
  return combos.map(c => {
    const sel = c.value === current ? 'selected' : '';
    return `<option value="${escHtml(c.value)}" ${sel}>${escHtml(c.label)}</option>`;
  }).join('');
}

// Stable soft colour for materials without a preset colour (custom ones like Glass, PU…)
const SOFT_COLORS = [['#dbeafe', '#1e3a8a'], ['#dcfce7', '#14532d'], ['#fef3c7', '#78350f'], ['#fce7f3', '#831843'],
                     ['#e0e7ff', '#312e81'], ['#ccfbf1', '#134e4a'], ['#fee2e2', '#7f1d1d'], ['#f3e8ff', '#581c87']];
function colorFor(key) {
  let h = 0;
  for (const ch of key) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const [bg, color] = SOFT_COLORS[h % SOFT_COLORS.length];
  return { bg, color };
}

function escHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function updateNoRoomsHint() {
  const hasRooms = Object.keys(rooms).length > 0;
  const hint = document.getElementById('no-rooms-hint');
  const addBtn = document.getElementById('add-room-btn-wrap');
  if (hint)   hint.style.display   = hasRooms ? 'none'  : 'block';
  if (addBtn) addBtn.style.display = hasRooms ? 'block' : 'none';
}

function showFormAlert(message, type) {
  const existing = document.getElementById('form-alert-dynamic');
  if (existing) existing.remove();
  const alert = document.createElement('div');
  alert.id = 'form-alert-dynamic';
  alert.className = `alert alert-${type || 'warning'} alert-dismissible fade show py-2 mt-2`;
  alert.innerHTML = `<i class="bi bi-exclamation-triangle me-2"></i>${message}
    <button type="button" class="btn-close" data-bs-dismiss="alert"></button>`;
  const form = document.getElementById('projectForm');
  if (form) form.prepend(alert);
  window.scrollTo({ top: 0, behavior: 'smooth' });
}


// ─── After an AI draft: a checklist on top of the page, one thing at a time ─────────────────────────────────────────
// Lines waiting for a size, materials that weren't clear, items with no price in the rates, the customer's details,
// then the questions for the customer. Each step scrolls to its line, outlines it and puts the cursor where it needs
// typing; it ticks itself done when fixed. Back / Next / close; "Show the checklist" opens it again.
const aiSteps = (() => {
  const rowSteps = [];
  let steps = [], at = 0, data = null;
  const $ = id => document.getElementById(id);
  const HOW = {
    size: 'Type its size (or quantity) in the outlined line. Not needed? Remove the line with its ✕.',
    material: 'Choose its material in the outlined line: it wasn\'t clear from SOURCE.',
    price: 'It isn\'t in your rates: type its price in the outlined line.',
  };
  function note(rk, ik, kind, name) { rowSteps.push({ kind, rk, ik, name }); }
  function roomName(rk) { return ($('room_name_' + rk)?.value || '').trim() || 'Room'; }
  function done(st) {
    if (st.kind === 'customer') return !!($('customer_name')?.value.trim() && $('mobile')?.value.trim());
    if (st.kind === 'questions') return true;
    if (!$('item_row_' + st.ik)) return true;                     // the line was removed
    if (st.kind === 'size') return !(rooms[st.rk] && rooms[st.rk].items[st.ik] && rooms[st.rk].items[st.ik].pending);
    if (st.kind === 'price') return parseFloat($('item_price_' + st.ik)?.value) > 0;
    if (st.kind === 'material') return !!st.chosen;
    return true;
  }
  function target(st) {
    if (st.kind === 'customer') return $('customer_name')?.value.trim() ? $('mobile') : $('customer_name');
    const row = $('item_row_' + st.ik);
    if (!row) return null;
    if (st.kind === 'material') return $('item_combo_' + st.ik);
    if (st.kind === 'price') return $('item_price_' + st.ik);
    return [...row.querySelectorAll('input[type=number]')].find(i => i.offsetParent && !i.value) || $('item_qty_' + st.ik);
  }
  function clearMarks() { document.querySelectorAll('.ki-ai-target').forEach(el => el.classList.remove('ki-ai-target')); }
  function refresh() {
    const st = steps[at];
    if (!st) return;
    $('aiStepsDone').classList.toggle('d-none', !(done(st) && st.kind !== 'questions'));
  }
  function show() {
    const st = steps[at];
    clearMarks();
    $('aiStepsCount').textContent = `${at + 1} of ${steps.length}`;
    $('aiStepsBack').disabled = at === 0;
    $('aiStepsNext').innerHTML = at === steps.length - 1 ? 'Finish <i class="bi bi-check-lg"></i>' : 'Next <i class="bi bi-chevron-right"></i>';
    const extra = $('aiStepsExtra');
    extra.innerHTML = '';
    if (st.kind === 'customer') {
      $('aiStepsWhere').textContent = 'Customer';
      $('aiStepsWhat').textContent = 'The customer\'s name and mobile number';
      $('aiStepsHow').textContent = `Not in ${data.source}: type them (or check what was filled in).`;
    } else if (st.kind === 'questions') {
      $('aiStepsWhere').textContent = 'Last step';
      $('aiStepsWhat').textContent = 'Ask the customer';
      $('aiStepsHow').textContent = 'Things that weren\'t in ' + data.source + ':';
      extra.innerHTML = '<ol class="small ps-3 mb-2">' + data.questions.map(q => `<li>${escHtml(q)}</li>`).join('') + '</ol>'
        + '<button type="button" class="btn btn-sm btn-outline-primary" id="aiStepsCopy"><i class="bi bi-clipboard me-1"></i>Copy the questions</button>';
      $('aiStepsCopy').onclick = () => {
        const text = data.questions.map((q, i) => `${i + 1}. ${q}`).join('\n');
        (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(
          () => { $('aiStepsCopy').innerHTML = '<i class="bi bi-check-lg me-1"></i>Copied'; }, () => {});
      };
    } else {
      $('aiStepsWhere').textContent = roomName(st.rk);
      $('aiStepsWhat').textContent = $('item_name_' + st.ik)?.value || st.name;
      $('aiStepsHow').textContent = $('item_row_' + st.ik) ? HOW[st.kind].replace('SOURCE', data.source)
                                                            : 'This line was removed.';
    }
    const el = target(st);
    const row = st.ik ? $('item_row_' + st.ik) : el?.closest('.card');
    if (row) {
      if (st.ik) { row.classList.add('ki-ai-target'); $('item_descrow_' + st.ik)?.classList.add('ki-ai-target'); }
      // just below the checklist (which sits on top of the page), so it never covers the line
      const below = $('aiSteps').getBoundingClientRect().bottom + 12;
      window.scrollTo({ top: Math.max(0, row.getBoundingClientRect().top + window.scrollY - below), behavior: 'instant' });
      if (el) el.focus({ preventScroll: true });
    }
    refresh();
  }
  function go(step) {
    if (at + step >= steps.length) { close(); return; }
    at = Math.max(0, at + step);
    show();
  }
  function open() {
    if (!steps.length) return;
    $('aiSteps').classList.remove('d-none');
    $('aiStepsOpen')?.classList.add('d-none');
    show();
  }
  function close() {
    $('aiSteps').classList.add('d-none');
    clearMarks();
    $('aiStepsOpen')?.classList.remove('d-none');
  }
  function start() {
    const el = $('ai-draft-data');
    if (!el) return;
    try { data = JSON.parse(el.textContent || '{}'); } catch (e) { return; }
    const customer = { kind: 'customer' };
    steps = (done(customer) ? [] : [customer]).concat(rowSteps)
      .concat(data.questions && data.questions.length ? [{ kind: 'questions' }] : []);
    if (!steps.length) return;
    $('aiDraftList')?.classList.add('d-none');                     // the checklist replaces the list
    rowSteps.filter(s => s.kind === 'material').forEach(s =>
      $('item_combo_' + s.ik)?.addEventListener('change', () => { s.chosen = true; refresh(); }));
    document.addEventListener('input', refresh);
    document.addEventListener('change', refresh);
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('aiSteps').classList.contains('d-none')) close(); });
    open();
  }
  return { note, start, open, close, go };
})();


// Item options chosen per quotation: once the quotation's lines are on the form
document.addEventListener('DOMContentLoaded', () => setTimeout(initQuoteOptions, 0));
