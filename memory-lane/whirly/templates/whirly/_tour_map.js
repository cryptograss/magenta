// The tour's map and its strip of days (whirly/tours.py says what each thing is). Land on a canvas, the tour over it
// in SVG. Nothing is fetched from anywhere but Whirly: where we mean to go is ours.
(function () {
  const pic = JSON.parse(document.getElementById('picture').textContent);
  const box = document.getElementById('map'), canvas = box.querySelector('canvas'), svg = box.querySelector('svg');
  const tip = document.getElementById('tip'), pop = document.getElementById('pop');
  const NS = 'http://www.w3.org/2000/svg';
  const STATUS = {wanted: 'var(--muted)', pitched: '#3b7dd8', held: 'var(--warn)', confirmed: 'var(--ok)', played: 'var(--ok)'};
  const el = (name, attrs, parent, text) => {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  };
  const days = n => `${n} day${n === 1 ? '' : 's'}`;
  // How little we know of when, 0 (settled) to 1 (a month or more).
  const haze = s => s.settled ? 0 : Math.min(1, Math.sqrt(Math.max(1, s.loose - 1) / 30));

  // --- where things are: Web Mercator, the world 1 wide ---
  const X = lon => (lon + 180) / 360;
  const Y = lat => (1 - Math.asinh(Math.tan(Math.max(-84, Math.min(84, lat)) * Math.PI / 180)) / Math.PI) / 2;
  const LAT = y => Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI;
  let W = 0, H = 0, k = 1, cx = X(-88), cy = Y(38.5);
  const px = at => [(X(at[1]) - cx) * k + W / 2, (Y(at[0]) - cy) * k + H / 2];

  function fit() {
    const at = [...pic.stops, ...pic.undated].map(s => [X(s.at[1]), Y(s.at[0])]);
    if (!at.length) { cx = X(-96); cy = Y(38.5); k = Math.min(W / .175, H / .1); return; }
    const xs = at.map(p => p[0]), ys = at.map(p => p[1]);
    const w = Math.max(...xs) - Math.min(...xs), h = Math.max(...ys) - Math.min(...ys);
    cx = (Math.max(...xs) + Math.min(...xs)) / 2; cy = (Math.max(...ys) + Math.min(...ys)) / 2;
    k = Math.min((W - Math.min(260, W * .45)) / Math.max(w, 1e-6), (H - 130) / Math.max(h, 1e-6), 12000);
  }

  // --- the land ---
  let land = null;
  fetch('{% url "whirly:tour_land" %}', {credentials: 'same-origin'}).then(r => r.ok ? r.json() : null).then(d => {
    if (!d) return;
    const ring = steps => {
      let x = 0, y = 0;
      const pts = steps.map(s => { x += s[0]; y += s[1]; return [X(x / 100), Y(y / 100)]; });
      const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
      return {pts, x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys)};
    };
    land = {rings: [...d.countries, ...d.states].map(ring), towns: d.towns};
    draw();
  }).catch(() => {});

  function drawLand(taken) {
    const css = getComputedStyle(box), g = canvas.getContext('2d'), dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    }
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    if (!land) return;
    // A canvas can't read light-dark(): ask an element wearing the colour what it came to.
    const colour = v => { tip.style.color = `var(${v})`; const c = getComputedStyle(tip).color; tip.style.color = ''; return c; };
    const x0 = cx - W / 2 / k, x1 = cx + W / 2 / k, y0 = cy - H / 2 / k, y1 = cy + H / 2 / k;
    g.beginPath();
    for (const r of land.rings) {
      if (r.x1 < x0 || r.x0 > x1 || r.y1 < y0 || r.y0 > y1 || (r.x1 - r.x0) * k < 1.5) continue;
      r.pts.forEach((p, i) => {
        const x = (p[0] - cx) * k + W / 2, y = (p[1] - cy) * k + H / 2;
        if (i) g.lineTo(x, y); else g.moveTo(x, y);
      });
      g.closePath();
    }
    g.fillStyle = colour('--panel'); g.fill('evenodd');
    g.strokeStyle = colour('--line'); g.lineWidth = 1; g.lineJoin = 'round'; g.stroke();
    // The names of towns, the biggest first, wherever there's room for one.
    g.font = `11px ${css.fontFamily}`; g.fillStyle = colour('--muted'); g.globalAlpha = .8; g.textBaseline = 'middle';
    let named = 0;
    const least = 4e9 / k / (k / 900);
    for (const [name, lat, lon, people] of land.towns) {
      if (people < least || named > 45) break;
      const [x, y] = px([lat, lon]);
      if (x < 4 || y < 8 || x > W - 40 || y > H - 20) continue;
      const w = g.measureText(name).width;
      if (!place(taken, [x - 4, y - 8, x + 8 + w, y + 8])) continue;
      g.beginPath(); g.arc(x, y, 1.7, 0, 7); g.fill();
      g.fillText(name, x + 5, y);
      named++;
    }
    g.globalAlpha = 1;
  }

  const hits = (a, b) => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];
  function place(taken, r) {                       // keep this rectangle if nothing else is there
    if (taken.some(t => hits(t, r))) return false;
    taken.push(r);
    return true;
  }

  // --- the tour over it ---
  let on = pic.legs.reduce((best, l, i) => l.fill.length && (best < 0 || l.fill.length > pic.legs[best].fill.length) ? i : best, -1);
  const pen = document.createElement('canvas').getContext('2d');
  const wide = (text, font) => { pen.font = `${font} ${getComputedStyle(box).fontFamily}`; return pen.measureText(text).width; };

  function draw() {
    svg.replaceChildren();
    const defs = el('defs', {}, svg);
    const blur = el('filter', {id: 'soft', x: '-30%', y: '-30%', width: '160%', height: '160%', filterUnits: 'objectBoundingBox'}, defs);
    el('feGaussianBlur', {stdDeviation: 2.5}, blur);
    const at = pic.stops.map(s => px(s.at));
    at.forEach((p, i) => {                         // the same place twice (home, say): side by side
      const before = at.slice(0, i).filter(q => Math.hypot(q[0] - p[0], q[1] - p[1]) < 14).length;
      p[0] += before * 24;
    });
    const loose = pic.undated.map(s => px(s.at));
    const taken = [...at, ...loose].map(p => [p[0] - 13, p[1] - 13, p[0] + 13, p[1] + 13]);
    const hazes = el('g', {}, svg), legs = el('g', {}, svg), fills = el('g', {}, svg), stars = el('g', {}, svg);

    // Haze: how many days it might be on.
    pic.stops.forEach((s, i) => {
      const f = haze(s);
      if (!f) return;
      const g = el('radialGradient', {id: `haze${i}`}, defs);
      el('stop', {offset: 0, 'stop-color': 'var(--accent)', 'stop-opacity': .55}, g);
      el('stop', {offset: .45, 'stop-color': 'var(--accent)', 'stop-opacity': .28}, g);
      el('stop', {offset: 1, 'stop-color': 'var(--accent)', 'stop-opacity': 0}, g);
      el('circle', {cx: at[i][0], cy: at[i][1], r: 14 + 46 * f, fill: `url(#haze${i})`}, hazes);
    });

    // The path: thin and strong where the days are settled, wide and faint where they aren't.
    const curves = pic.legs.map((l, i) => {
      const a = at[i], b = at[i + 1], dx = b[0] - a[0], dy = b[1] - a[1];
      const c = [(a[0] + b[0]) / 2 - dy * .1, (a[1] + b[1]) / 2 + dx * .1];
      const pt = t => [0, 1].map(j => (1 - t) ** 2 * a[j] + 2 * t * (1 - t) * c[j] + t * t * b[j]);
      return {a, b, c, pt, long: Math.hypot(dx, dy)};
    });
    pic.legs.forEach((l, i) => {
      if (l.apart) { el('g', {}, legs); return; }  // weeks clear between them: one run ends, another starts
      const {a, b, c, pt, long} = curves[i], fa = haze(pic.stops[i]), fb = haze(pic.stops[i + 1]);
      const g = el('g', {class: `leg${i === on ? ' on' : ''}`, tabindex: 0, role: 'button',
        'aria-label': `${pic.stops[i].name} to ${pic.stops[i + 1].name}: ${l.open}, ${l.miles} miles`}, legs);
      const grad = (id, oa, ob) => {
        const e = el('linearGradient', {id, gradientUnits: 'userSpaceOnUse', x1: a[0], y1: a[1], x2: b[0] + .01, y2: b[1] + .01}, defs);
        el('stop', {offset: 0, 'stop-color': 'var(--accent)', 'stop-opacity': oa}, e);
        el('stop', {offset: 1, 'stop-color': 'var(--accent)', 'stop-opacity': ob}, e);
        return `url(#${id})`;
      };
      const left = [], right = [], N = 20;
      for (let j = 0; j <= N; j++) {
        const t = j / N, p = pt(t), q = pt(Math.min(1, t + .01)), r = pt(Math.max(0, t - .01));
        const d = Math.hypot(q[0] - r[0], q[1] - r[1]) || 1, w = 1 + 13 * (fa + (fb - fa) * t);
        const nx = -(q[1] - r[1]) / d * w, ny = (q[0] - r[0]) / d * w;
        left.push([p[0] + nx, p[1] + ny]); right.unshift([p[0] - nx, p[1] - ny]);
      }
      const xy = pts => pts.map(p => p.map(v => v.toFixed(1)).join(' ')).join('L');
      if (fa || fb) el('path', {d: `M${xy([...left, ...right])}Z`, fill: grad(`rib${i}`, .32 - .14 * fa, .32 - .14 * fb), filter: 'url(#soft)'}, g);
      const line = `M${a.join(' ')}Q${c.join(' ')} ${b.join(' ')}`;
      el('path', {d: line, fill: 'none', stroke: grad(`leg${i}`, 1 - .6 * fa, 1 - .6 * fb), 'stroke-width': i === on ? 3.5 : 2.5,
        'stroke-linecap': 'round', ...(l.order ? {} : {'stroke-dasharray': '1 7'})}, g);
      el('path', {d: line, fill: 'none', stroke: 'transparent', 'stroke-width': 22}, g);
      if (long > 60) {                             // which way it goes
        const p = pt(.62), q = pt(.64), turn = Math.atan2(q[1] - p[1], q[0] - p[0]) * 180 / Math.PI;
        if (l.order) el('path', {d: 'M-4 -5L4 0L-4 5', fill: 'none', stroke: 'var(--accent)', 'stroke-width': 2.2, 'stroke-linecap': 'round',
          'stroke-linejoin': 'round', transform: `translate(${p[0]} ${p[1]}) rotate(${turn})`}, g);
      }
      said(g, () => `${pic.stops[i].name} → ${pic.stops[i + 1].name}\n${l.open}${l.when ? ` (${l.when})` : ''}\n${l.miles} miles, straight`
        + (l.order ? '' : '\nEither could come first') + (l.far ? '\n⚠ a long way for the days there are' : ''));
      press(g, () => { on = i; draw(); });
    });

    // What's open along a leg, where there's room to say so.
    const sayOpen = i => {
      const l = pic.legs[i], text = l.open + (l.far ? ' ⚠' : ''), w = wide(text, '11.5px') + 6;
      if (l.apart || curves[i].long < 90) return;
      for (const t of [.5, .4, .6, .3, .7]) {
        const [x, y] = curves[i].pt(t);
        const r = [x - w / 2, y - 9, x + w / 2, y + 8];
        if (r[0] < 0 || r[2] > W || r[1] < 0 || r[3] > H || !place(taken, r)) continue;
        el('text', {x, y: y + 4, class: 'gap', 'text-anchor': 'middle'}, legs.children[i], text);
        break;
      }
    };
    if (on >= 0) sayOpen(on);

    // Room for the marks of what could fill the leg that's picked; their names wait till the stars have theirs.
    const picked = on >= 0 ? pic.legs[on].fill : [];
    for (const f of picked) { const [x, y] = px(f.at); taken.push([x - 9, y - 9, x + 9, y + 9]); }

    // The stars.
    pic.stops.forEach((s, i) => {
      const [x, y] = at[i], c = STATUS[s.status] || 'var(--muted)';
      const g = el('g', {class: 'star', tabindex: 0, role: 'button', 'aria-label': `${s.n}. ${s.name}, ${s.when}, ${s.status}`}, stars);
      el('circle', {cx: x, cy: y, r: 12.5, fill: 'var(--panel)'}, g);
      el('circle', {cx: x, cy: y, r: 10, fill: s.settled ? c : 'var(--panel)', stroke: c, 'stroke-width': 2.2}, g);
      el('text', {x, y: y + 4, class: 'num', fill: s.settled ? 'var(--panel)' : 'var(--ink)'}, g, s.n);
      label(g, x, y, s.shows > 1 ? `${s.name} ×${s.shows}` : s.name, s.settled || s.shows > 1 ? s.when : `${s.when}?`);
      said(g, () => `${s.name}, ${s.status}\n${s.when}${s.settled ? '' : `: some day in ${days(s.loose)}`}`);
      press(g, () => show(`stop-${s.n}`));
    });
    // Somewhere we mean to play, and no idea when: not on the path yet.
    pic.undated.forEach((s, i) => {
      const [x, y] = loose[i];
      const g = el('g', {class: 'star', tabindex: 0, role: 'button', 'aria-label': `${s.name}, ${s.when}, ${s.status}`}, stars);
      el('circle', {cx: x, cy: y, r: 10, fill: 'var(--panel)', stroke: STATUS[s.status] || 'var(--muted)', 'stroke-width': 2, 'stroke-dasharray': '3.5 3.5'}, g);
      el('text', {x, y: y + 4, class: 'num', fill: 'var(--ink)'}, g, '?');
      label(g, x, y, s.name, s.when);
      said(g, () => `${s.name}, ${s.status}\n${s.when}`);
      press(g, () => show(`off-${s.pk}`));
    });
    // What could fill the leg that's picked.
    picked.forEach(f => {
      const [x, y] = px(f.at), town = f.name.split(',')[0], w = wide(town, '11.5px');
      const g = el('g', {class: 'fill', tabindex: 0, role: 'button', 'aria-label': `Add ${f.name}: ${f.why}`}, fills);
      el('circle', {cx: x, cy: y, r: 13, fill: 'transparent'}, g);
      el('circle', {cx: x, cy: y, r: 7, fill: 'var(--panel)', stroke: 'var(--accent)', 'stroke-width': 1.5}, g);
      el('path', {d: `M${x - 3.5} ${y}H${x + 3.5}M${x} ${y - 3.5}V${y + 3.5}`, stroke: 'var(--accent)', 'stroke-width': 1.7}, g);
      const spot = [[x + 11, y - 8, x + 13 + w, y + 8, x + 11], [x - 13 - w, y - 8, x - 11, y + 8, x - 11 - w]].find(r => place(taken, r.slice(0, 4)));
      if (spot) el('text', {x: spot[4], y: y + 4}, g, town);
      said(g, () => `${f.name}\n${f.why}\n${f.extra ? `${f.extra} miles out of the way` : 'right on the way'}`);
      press(g, () => ask([x, y], f.name, pic.legs[on].days));
    });

    function label(g, x, y, name, when) {
      const w = Math.max(wide(name, 'bold 13px'), wide(when, '12px')) + 4;
      const spots = [[x + 16, y - 16, 'start'], [x - 16 - w, y - 16, 'end'], [x - w / 2, y + 15, 'middle'], [x - w / 2, y - 48, 'middle'],
                     [x + 12, y + 8, 'start'], [x + 12, y - 40, 'start'], [x - 12 - w, y + 8, 'end'], [x - 12 - w, y - 40, 'end']];
      const inside = r => r[0] > 2 && r[1] > 2 && r[2] < W - 2 && r[3] < H - 2;
      const spot = spots.find(p => { const r = [p[0], p[1], p[0] + w, p[1] + 33]; return inside(r) && place(taken, r); });
      if (!spot) return;                           // crowded: its number says which row it is; closer in, its name shows
      const tx = spot[2] === 'start' ? spot[0] : spot[2] === 'end' ? spot[0] + w : spot[0] + w / 2;
      el('text', {x: tx, y: spot[1] + 13, class: 'name', 'text-anchor': spot[2]}, g, name);
      el('text', {x: tx, y: spot[1] + 28, class: 'when', 'text-anchor': spot[2]}, g, when);
    }

    pic.legs.forEach((l, i) => { if (i !== on) sayOpen(i); });
    drawLand(taken);
  }

  // --- saying, pressing, asking ---
  function show(id) {                              // its row in the list
    const row = document.getElementById(id);
    document.querySelectorAll('.stop.lit').forEach(r => r.classList.remove('lit'));
    row.classList.add('lit');
    row.scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
  }
  function said(node, words) {
    node.addEventListener('pointermove', e => {
      if (drag || e.pointerType === 'touch') return;
      tip.textContent = words(); tip.hidden = false;
      const r = tip.getBoundingClientRect();
      tip.style.left = Math.min(e.clientX + 14, innerWidth - r.width - 8) + 'px';
      tip.style.top = Math.min(e.clientY + 14, innerHeight - r.height - 8) + 'px';
    });
    node.addEventListener('pointerleave', () => { tip.hidden = true; });
  }
  function press(node, then) {
    node.pressed = then;                           // a click is told from a drag on the way up
    node.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); then(); } });
  }
  function ask([x, y], name, when) {
    tip.hidden = true;
    pop.hidden = false;
    pop.place.value = name; pop.when.value = when || '';
    pop.style.left = Math.max(8, Math.min(x + 12, W - 258)) + 'px';
    pop.style.top = Math.max(8, Math.min(y + 12, H - pop.offsetHeight - 8)) + 'px';
    (name ? pop.when : pop.place).focus({preventScroll: true});
  }
  pop.querySelector('[data-close]').addEventListener('click', () => { pop.hidden = true; });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') pop.hidden = true; });

  async function clicked(x, y) {                   // on the bare map: the town meant there
    const lon = ((x - W / 2) / k + cx) * 360 - 180, lat = LAT((y - H / 2) / k + cy);
    const within = Math.round(Math.max(8, Math.min(120, 30 / k * 24900 * Math.cos(lat * Math.PI / 180))));
    const r = await fetch(`{% url "whirly:tour_towns" %}?lat=${lat}&lon=${lon}&within=${within}`, {credentials: 'same-origin'}).catch(() => null);
    const towns = r && r.ok ? (await r.json()).towns : [];
    if (towns.length) ask([x, y], towns[0], ''); else pop.hidden = true;
  }

  // --- moving the map ---
  const fingers = new Map();
  let drag = null, moved = false, spread = 0, queued = false;
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; draw(); }); } };
  const here = e => { const r = svg.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  function zoom(by, [x, y] = [W / 2, H / 2]) {
    const to = Math.max(W, Math.min(60000, k * by));
    cx += (x - W / 2) * (1 / k - 1 / to); cy += (y - H / 2) * (1 / k - 1 / to); k = to;
    pop.hidden = true; later();
  }
  svg.addEventListener('pointerdown', e => {
    if (e.button) return;
    fingers.set(e.pointerId, here(e));
    if (fingers.size === 1) { drag = {at: here(e), on: e.target.closest('.star, .fill, .leg')}; moved = false; }
    else { moved = true; spread = 0; }
  });
  window.addEventListener('pointermove', e => {
    if (!fingers.has(e.pointerId)) return;
    const was = fingers.get(e.pointerId), now = here(e);
    if (fingers.size === 1 && !moved && Math.hypot(now[0] - drag.at[0], now[1] - drag.at[1]) < 5) return;
    fingers.set(e.pointerId, now);
    moved = true; tip.hidden = true;
    if (fingers.size === 1) {
      svg.classList.add('dragging');
      cx -= (now[0] - was[0]) / k; cy -= (now[1] - was[1]) / k; pop.hidden = true; later();
    } else {
      const [a, b] = [...fingers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      if (spread) zoom(d / spread, [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]);
      spread = d;
    }
  });
  const up = e => {
    if (!fingers.delete(e.pointerId)) return;
    spread = 0;
    if (fingers.size) return;
    svg.classList.remove('dragging');
    const d = drag; drag = null;
    if (moved || e.type === 'pointercancel' || !d) return;
    if (d.on) d.on.pressed(); else clicked(...d.at);
  };
  window.addEventListener('pointerup', up);
  window.addEventListener('pointercancel', up);
  let busy = false;                                // the wheel is the page's, until the map has been touched
  svg.addEventListener('pointerdown', () => { busy = true; });
  box.addEventListener('pointerleave', () => { busy = false; });
  svg.addEventListener('wheel', e => {
    if (!busy && !e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : .0022)), here(e));
  }, {passive: false});
  box.querySelectorAll('[data-zoom]').forEach(b => b.addEventListener('click', () => {
    if (b.dataset.zoom === 'fit') { fit(); later(); } else zoom(b.dataset.zoom === 'in' ? 1.6 : 1 / 1.6);
  }));

  // --- the strip: a row a show, a column a day ---
  const strip = document.getElementById('strip');
  const DAY = 86400000, num = iso => Date.parse(iso + 'T00:00Z') / DAY;
  function drawStrip() {
    if (!strip) return;
    strip.replaceChildren();
    const first = num(pic.first) - 2, last = num(pic.last) + 2, n = last - first + 1;
    const left = Math.min(150, strip.clientWidth * .3), wideAll = Math.min(left + n * 46, Math.max(strip.clientWidth - 20, left + n * {% if tour %}9{% else %}3{% endif %}));
    const w = (wideAll - left) / n, x = d => left + (d - first) * w, row = 24;
    const maybe = new Set(pic.bars.flatMap(b => b.days.map(num)));
    const open = [];
    for (let d = num(pic.first); d <= num(pic.last); d++) {
      if (maybe.has(d)) continue;
      const run = open[open.length - 1];
      if (run && run[1] === d - 1) run[1] = d; else open.push([d, d]);
    }
    const height = 34 + row * (pic.bars.length + 1) + (pic.also.length ? row * pic.also.length + 6 : 0);
    const s = el('svg', {width: wideAll, height, role: 'img', 'aria-label': 'The days each show might be on. The list below says the same in words.'}, strip);
    const cut = (text, room) => {
      if (wide(text, '12px') <= room) return text;
      while (text.length > 1 && wide(text + '…', '12px') > room) text = text.slice(0, -1);
      return text + '…';
    };
    let labelled = -99;
    for (let d = first; d <= last; d++) {
      const when = new Date(d * DAY), dow = when.getUTCDay();
      if (dow === 0 || dow === 6) el('rect', {x: x(d), y: 22, width: w, height: height - 22, fill: 'var(--hover)'}, s);
      if ((dow === 5 || d === first) && x(d) - labelled > 46 && x(d) + 40 < wideAll) {
        el('text', {x: x(d) + 1, y: 14, class: 'quiet'}, s, when.toLocaleDateString('en-GB', {day: 'numeric', month: 'short', timeZone: 'UTC'}));
        el('path', {d: `M${x(d)} 18V${height}`, stroke: 'var(--line)', 'stroke-width': 1}, s);
        labelled = x(d);
      }
    }
    const runs = ds => ds.map(num).reduce((out, d) => {
      const r = out[out.length - 1];
      if (r && r[1] === d - 1) r[1] = d; else out.push([d, d]);
      return out;
    }, []);
    pic.bars.forEach((b, i) => {
      const y = 26 + i * row, g = el('g', {}, s);
      el('text', {x: 0, y: y + 15}, g, cut(`${b.n}. ${b.name}`, left - 10));
      runs(b.days).forEach(([a, z]) => el('rect', {x: x(a) + 1, y: y + 3, width: Math.max(4, (z - a + 1) * w - 2), height: row - 8, rx: 4,
        fill: b.settled ? STATUS[b.status] : 'var(--accent)', 'fill-opacity': b.settled ? 1 : Math.max(.16, .75 / Math.sqrt(b.days.length))}, g));
      el('rect', {x: 0, y, width: wideAll, height: row, fill: 'transparent'}, g);
      said(g, () => `${b.name}, ${b.status}\n${b.when}${b.settled ? '' : `: one of ${days(b.days.length)}`}`);
    });
    let y = 26 + pic.bars.length * row;
    const total = open.reduce((t, [a, z]) => t + z - a + 1, 0);
    el('text', {x: 0, y: y + 15, class: 'quiet'}, s, total ? `Open: ${days(total)}` : 'Open: none');
    open.forEach(([a, z]) => {
      el('rect', {x: x(a) + 1, y: y + 3, width: Math.max(3, (z - a + 1) * w - 2), height: row - 8, rx: 4, fill: 'none', stroke: 'var(--muted)',
        'stroke-dasharray': '3 3'}, s);
      if ((z - a + 1) * w > 18) el('text', {x: (x(a) + x(z + 1)) / 2, y: y + 15, 'text-anchor': 'middle', class: 'quiet'}, s, z - a + 1);
    });
    y += row + 6;
    pic.also.forEach((a, i) => {
      const from = Math.max(first, num(a.first)), to = Math.min(last, num(a.last)), g = el('g', {}, s);
      el('text', {x: 0, y: y + i * row + 15, class: 'quiet'}, g, cut(`also: ${a.name}`, left - 6));
      el('rect', {x: x(from) + 1, y: y + i * row + 3, width: Math.max(4, (to - from + 1) * w - 2), height: row - 8, rx: 4, fill: 'var(--muted)', 'fill-opacity': .35}, g);
      el('rect', {x: 0, y: y + i * row, width: wideAll, height: row, fill: 'transparent'}, g);
      said(g, () => `${a.name}\n${a.when}\non the calendar{% if tour %}, not on this tour{% endif %}`);
    });
  }

  function size() {
    const r = box.getBoundingClientRect(), was = W;
    if (!r.width || (r.width === W && r.height === H)) return;
    W = r.width; H = r.height;
    if (!was || Math.abs(was - W) > 1) fit();
    draw(); drawStrip();
  }
  size();
  new ResizeObserver(size).observe(box);
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', draw);

  // The box for a star: Enter adds it, Shift+Enter starts another line.
  const lines = document.getElementById('lines');
  const grow = () => { lines.style.height = '34px'; lines.style.height = Math.max(34, lines.scrollHeight + 2) + 'px'; };
  lines.addEventListener('input', grow); grow();
  lines.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (lines.value.trim()) lines.form.requestSubmit(); }
  });
  // Towns offered as one is typed in the map's own box.
  const list = document.getElementById('places'), ours = list.innerHTML;
  let asked = 0;
  pop.place.addEventListener('input', () => {
    clearTimeout(asked);
    asked = setTimeout(async () => {
      const r = await fetch(`{% url "whirly:tour_towns" %}?q=${encodeURIComponent(pop.place.value)}`, {credentials: 'same-origin'}).catch(() => null);
      if (!r || !r.ok) return;
      const { towns } = await r.json();
      list.innerHTML = ours;
      towns.forEach(t => { const o = document.createElement('option'); o.value = t; list.appendChild(o); });
    }, 180);
  });
})();
