// A stand-in page for a web adapter's tests in Node: elements given as {tag, id, cls, text, attrs, data, hidden, kids},
// and the few DOM calls an adapter makes on them. Selectors: tag, #id, .class, [attr], [attr="v"], [attr^="v"],
// :not(...), descendants (a ">" is read as one) and comma lists.
const compound = (el, sel) => {
  const nots = [...sel.matchAll(/:not\(([^)]*)\)/g)].map((m) => m[1]);
  const parts = sel.replace(/:not\([^)]*\)/g, '').match(/^[\w-]+|#[\w-]+|\.[\w-]+|\[[^\]]+\]/g) || [];
  return nots.every((n) => !compound(el, n)) && parts.every((p) => {
    if (p[0] === '#') return el.id === p.slice(1);
    if (p[0] === '.') return el.classList.contains(p.slice(1));
    if (p[0] !== '[') return el.tag === p;
    const [, name, op, want] = p.match(/^\[([\w-]+)(?:(\^?=)"([^"]*)")?\]$/);
    const have = el.getAttribute(name);
    return have !== null && (!op || (op === '=' ? have === want : have.startsWith(want)));
  });
};
const matches = (el, list) => list.split(',').some((one) => {
  const chain = one.trim().replace(/\s*>\s*/g, ' ').split(/\s+/);
  if (!compound(el, chain.pop())) return false;
  let up = el.parent;
  for (const sel of chain.reverse()) {
    while (up && !compound(up, sel)) up = up.parent;
    if (!up) return false;
    up = up.parent;
  }
  return true;
});

function build(spec, parent, all) {
  const cls = (spec.cls || '').split(' ').filter(Boolean);
  const attrs = { ...(spec.id ? { id: spec.id } : {}), ...(spec.attrs || {}) };
  const el = { tag: spec.tag || 'div', id: spec.id || '', parent, hidden: !!spec.hidden, dataset: spec.data || {},
    classList: { contains: (c) => cls.includes(c) }, options: [], value: spec.value,
    getAttribute: (n) => (n in attrs ? attrs[n] : null),
    getBoundingClientRect: () => ({ x: 10, y: spec.top || 0, width: 100, height: 20, top: spec.top || 0,
      bottom: (spec.top || 0) + 20 }),
    checkVisibility: () => !el.hidden && (!parent || parent.checkVisibility()),
    querySelectorAll: (sel) => all.filter((e) => e !== el && el.contains(e) && matches(e, sel)),
    querySelector: (sel) => el.querySelectorAll(sel)[0] || null,
    closest: (sel) => { for (let e = el; e; e = e.parent) if (matches(e, sel)) return e; return null; },
    contains: (e) => { for (; e; e = e.parent) if (e === el) return true; return false; } };
  all.push(el);
  const kids = (spec.kids || []).map((k) => build(k, el, all));
  el.options = kids.filter((k) => k.tag === 'option');
  el.innerText = el.textContent = [spec.text, ...kids.map((k) => k.innerText)].filter(Boolean).join(' ');
  return el;
}

// Puts `specs` up as the page. A point is on the element whose own box holds it (every box is 100 x 20 at x 10).
function show(specs) {
  const all = [];
  for (const s of specs) build(s, null, all);
  const find = (sel) => all.filter((e) => matches(e, sel));
  global.window = global;
  global.innerHeight = 720;
  global.document = { querySelector: (sel) => find(sel)[0] || null, querySelectorAll: find, body: null,
    getElementById: (id) => all.find((e) => e.id === id) || null,
    elementFromPoint: (x, y) => all.filter((e) => { const r = e.getBoundingClientRect();
      return y >= r.top && y <= r.bottom; }).pop() || null,
    documentElement: { classList: { contains: () => false } } };
  global.localStorage = { getItem: () => null };
  global.location = { href: 'http://localhost/' };
}
module.exports = { show };
