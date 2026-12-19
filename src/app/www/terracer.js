// Terracer page: one screen with a shadow map above per-bar sun strips.
(() => {
  const DATA_EL = document.getElementById('terracer-data');
  const DATA = JSON.parse(DATA_EL.textContent);
  const SLOTS = DATA.slots;
  const N = SLOTS.length;
  const BARS = DATA.bars;
  const DATES = DATA.dates;
  // Sun fractions come as one string per bar, in the order of BARS.
  for (const d of DATES) d.s = d.s.map((digits) => [...digits].map((c) => parseInt(c, 11) / 10));
  BARS.forEach((b, i) => { b.i = i; b.x0 = b.x1 = b.x; b.y0 = b.y1 = b.y; });

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // --- Map geometry ---------------------------------------------------------
  // A uniform grid: each feature is listed in every cell its box touches, so a
  // frame only visits what is near the view.
  const [X0, Y0, X1, Y1] = DATA.bounds;
  const CELL_M = 250;
  const GX = Math.ceil((X1 - X0) / CELL_M) + 1, GY = Math.ceil((Y1 - Y0) / CELL_M) + 1;
  const cellX = (x) => clamp(Math.floor((x - X0) / CELL_M), 0, GX - 1);
  const cellY = (y) => clamp(Math.floor((y - Y0) / CELL_M), 0, GY - 1);
  function makeGrid(items) {
    const cells = Array.from({ length: GX * GY }, () => []);
    for (const it of items) {
      for (let j = cellY(it.y0); j <= cellY(it.y1); j++) for (let i = cellX(it.x0); i <= cellX(it.x1); i++) cells[j * GX + i].push(it);
    }
    return { cells, stamp: 0 };
  }
  // Every item whose box meets the rectangle, once each.
  function query(grid, x0, y0, x1, y1, out = []) {
    out.length = 0;
    const stamp = ++grid.stamp;
    for (let j = cellY(y0), j1 = cellY(y1); j <= j1; j++) {
      for (let i = cellX(x0), i1 = cellX(x1); i <= i1; i++) {
        for (const it of grid.cells[j * GX + i]) {
          if (it.seen === stamp || it.x1 < x0 || it.x0 > x1 || it.y1 < y0 || it.y0 > y1) continue;
          it.seen = stamp;
          out.push(it);
        }
      }
    }
    return out;
  }
  const BAR_GRID = makeGrid(BARS);

  // Layers arrive as flat integers: a header, then rings of a point count and
  // that many points, each a step from the previous point in the same layer.
  function decodeLayer(flat, head, multi) {
    const out = [];
    let k = 0, x = 0, y = 0;
    while (k < flat.length) {
      const values = flat.slice(k, k + head);
      k += head;
      const count = multi ? flat[k++] : 1, rings = [];
      for (let r = 0; r < count; r++) {
        const n = flat[k++], pts = new Float64Array(2 * n);
        for (let q = 0; q < 2 * n; q += 2) { x += flat[k++]; y += flat[k++]; pts[q] = x; pts[q + 1] = y; }
        rings.push(pts);
      }
      out.push({ values, rings });
    }
    return out;
  }
  const boxOf = (rings) => {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const r of rings) {
      for (let q = 0; q < r.length; q += 2) {
        x0 = Math.min(x0, r[q]); x1 = Math.max(x1, r[q]); y0 = Math.min(y0, r[q + 1]); y1 = Math.max(y1, r[q + 1]);
      }
    }
    return { x0, y0, x1, y1 };
  };
  const signedArea = (r) => {
    let a = 0;
    for (let q = 0, n = r.length; q < n; q += 2) a += r[q] * r[(q + 3) % n] - r[(q + 2) % n] * r[q + 1];
    return a / 2;
  };
  // Shadows rely on every ring winding the same way, so pieces add up when filled.
  const counterClockwise = (r) => {
    if (signedArea(r) >= 0) return r;
    const out = new Float64Array(r.length);
    for (let q = 0; q < r.length; q += 2) { out[r.length - 2 - q] = r[q]; out[r.length - 1 - q] = r[q + 1]; }
    return out;
  };
  function hullOf(r) {
    const pts = [];
    for (let q = 0; q < r.length; q += 2) pts.push([r[q], r[q + 1]]);
    pts.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const half = (list) => {
      const h = [];
      for (const p of list) { while (h.length >= 2 && cross(h[h.length - 2], h[h.length - 1], p) <= 0) h.pop(); h.push(p); }
      h.pop();
      return h;
    };
    return Float64Array.from([...half(pts), ...half([...pts].reverse())].flat());
  }

  let BLOCKS = [], ROADS = [], RAILS = [], WATER = [], ROAD_WIDTHS = [], NORTH = [];
  // Beyond the north edge the city goes on. Where the edge is land, the page
  // draws more land with made-up woods on it: patches of trees of random size
  // and thickness, different on every visit, in one small picture.
  // The land fans out from each stretch of the edge at 45 degrees on both
  // sides, so it reads as a coast running off the map, not a block set on top.
  const NORTH_DEPTH_M = 4000, NORTH_SIDE_M = 2400, NORTH_PATCHES = 150;
  let northTint = null;
  function paintNorth(done) {
    if (!NORTH.length) return;
    const span = X1 - X0 + 2 * NORTH_SIDE_M;
    if (!done) {
      const canvas = document.createElement('canvas');
      canvas.width = Math.ceil(span / TINT_M_PER_PX);
      canvas.height = Math.ceil(NORTH_DEPTH_M / TINT_M_PER_PX);
      const g = canvas.getContext('2d');
      g.beginPath();
      const at = (x) => (x - X0 + NORTH_SIDE_M) / TINT_M_PER_PX;
      for (const [a, b] of NORTH) {
        g.moveTo(at(a), canvas.height);
        g.lineTo(at(a - NORTH_DEPTH_M), 0);
        g.lineTo(at(b + NORTH_DEPTH_M), 0);
        g.lineTo(at(b), canvas.height);
        g.closePath();
      }
      g.clip();
      northTint = { canvas, g, ready: false };
    }
    const g = northTint.g, until = Math.min(NORTH_PATCHES, done + 10);
    const tree = (x, y) => {
      const r = (2.6 + Math.random() * 3) / TINT_M_PER_PX, X = x / TINT_M_PER_PX, Y = y / TINT_M_PER_PX;
      g.moveTo(X + r, Y);
      g.arc(X, Y, r, 0, 7);
    };
    g.beginPath();
    for (let n = done; n < until; n++) {
      // A wood is a few overlapping clumps, so its edge is never a clean circle.
      const cx = Math.random() * span, cy = Math.random() * NORTH_DEPTH_M;
      const reach = 60 + Math.random() ** 2 * 300, thick = 0.2 + Math.random() * 0.6;
      for (let clump = 2 + Math.floor(Math.random() * 5); clump > 0; clump--) {
        const away = Math.random() * reach * 0.9, bearing = Math.random() * 2 * Math.PI;
        const x = cx + away * Math.cos(bearing), y = cy + away * Math.sin(bearing), size = reach * (0.25 + Math.random() * 0.45);
        for (let q = Math.round((thick * Math.PI * size * size) / 60); q > 0; q--) {
          const far = Math.sqrt(Math.random()) * size * (0.75 + Math.random() * 0.35), turn = Math.random() * 2 * Math.PI;
          tree(x + far * Math.cos(turn), y + far * Math.sin(turn));
        }
      }
      // And single trees scattered between the woods.
      for (let q = Math.round((span * NORTH_DEPTH_M) / NORTH_PATCHES / 2500); q > 0; q--) tree(Math.random() * span, Math.random() * NORTH_DEPTH_M);
    }
    g.fill();
    if (until < NORTH_PATCHES) { setTimeout(() => paintNorth(until), 0); return; }
    northTint.ready = true;
    mapVersion++;
    requestFrame();
  }
  let BLOCK_GRID = makeGrid([]), ROAD_GRID = makeGrid([]), RAIL_GRID = makeGrid([]), mapVersion = 0;
  function useMap(map) {
    BLOCKS = decodeLayer(map.blocks, 1, false).map(({ values, rings }) => {
      const ring = counterClockwise(rings[0]);
      return { height: values[0], ring, area: signedArea(ring), hull: null, ...boxOf(rings) };
    });
    ROADS = decodeLayer(map.roads, 1, false).map(({ values, rings }) => ({ width: values[0], line: rings[0], ...boxOf(rings) }));
    RAILS = decodeLayer(map.rails || [], 0, false).map(({ rings }) => ({ line: rings[0], ...boxOf(rings) }));
    WATER = decodeLayer(map.water, 0, true).map(({ rings }) => ({ rings, ...boxOf(rings) }));
    ROAD_WIDTHS = [...new Set(ROADS.map((r) => r.width))].sort((a, b) => a - b);
    // Land carries on past the north edge.
    NORTH = map.north || [];
    paintNorth(0);
    BLOCK_GRID = makeGrid(BLOCKS);
    ROAD_GRID = makeGrid(ROADS);
    RAIL_GRID = makeGrid(RAILS);
    mapVersion++;
    requestFrame();
  }
  // After first paint, so the table never waits on the geometry.
  async function loadMap() {
    if (!DATA_EL.dataset.map) return;
    for (let attempt = 1; attempt <= 3; attempt++) {
      try {
        const response = await fetch(DATA_EL.dataset.map);
        if (response.ok) { useMap(await response.json()); return; }
      } catch { /* try again */ }
      await new Promise((done) => setTimeout(done, 2000 * attempt));
    }
  }

  // --- Trees ----------------------------------------------------------------
  // The file holds a position and a crown radius per tree, three characters
  // each, grouped in square cells. Every crown gets one of a set of outlines
  // drawn afresh each time the page opens, so no two visits look quite alike.
  const TREE_SHAPE_COUNT = 48, TREE_SHAPE_POINTS = 40;
  // A cloud-like outline: a ring of soft bumps on a slightly squashed circle.
  const treeShape = () => {
    const bumps = 6 + Math.floor(Math.random() * 3), phase = Math.random() * 7, tilt = Math.random() * Math.PI;
    const pts = new Float32Array(2 * TREE_SHAPE_POINTS);
    for (let k = 0; k < TREE_SHAPE_POINTS; k++) {
      const a = (k / TREE_SHAPE_POINTS) * 2 * Math.PI;
      const r = (1 + 0.14 * Math.cos(2 * (a - tilt))) * (0.8 + 0.2 * Math.abs(Math.sin((bumps * a) / 2 + phase)) ** 0.7);
      pts[2 * k] = r * Math.cos(a);
      pts[2 * k + 1] = r * Math.sin(a);
    }
    return pts;
  };
  const TREE_SHAPES = Array.from({ length: TREE_SHAPE_COUNT }, treeShape);
  let TREES = null;
  function useTrees(packed) {
    if (!packed.cols) return;
    const value = new Uint8Array(128);
    [...'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'].forEach((c, i) => { value[c.charCodeAt(0)] = i; });
    const at = (text, k) => value[text.charCodeAt(k)];
    const cells = [];
    let k = 0;
    for (let c = 0; c < packed.counts.length / 2; c++) {
      const n = at(packed.counts, 2 * c) * 64 + at(packed.counts, 2 * c + 1);
      if (!n) { cells.push(null); continue; }
      const cellX0 = packed.x0 + (c % packed.cols) * packed.cell, cellY0 = packed.y0 + Math.floor(c / packed.cols) * packed.cell;
      const x = new Float32Array(n), y = new Float32Array(n), r = new Float32Array(n), shape = new Uint8Array(n);
      let cover = 0;
      for (let i = 0; i < n; i++, k += 3) {
        x[i] = cellX0 + at(packed.trees, k);
        y[i] = cellY0 + at(packed.trees, k + 1);
        r[i] = 2 + at(packed.trees, k + 2) / 10;
        shape[i] = Math.floor(Math.random() * TREE_SHAPE_COUNT);
        cover += Math.PI * r[i] * r[i];
      }
      cells.push({ n, x, y, r, shape, x0: cellX0, y0: cellY0, cover: Math.min(1, cover / (packed.cell * packed.cell)) });
    }
    TREES = { cell: packed.cell, x0: packed.x0, y0: packed.y0, cols: packed.cols, rows: cells.length / packed.cols, cells, tint: null };
    mapVersion++;
    requestFrame();
    paintTint(TREES, 0);
  }
  // Zoomed out, trees are a flat tint. All of them are painted once into one
  // small picture of the whole map, a few rows of cells at a time so the page
  // stays responsive, and the map then shows a piece of that picture.
  function paintTint(T, row) {
    if (!T.tint) {
      const canvas = document.createElement('canvas');
      canvas.width = Math.ceil((T.cols * T.cell) / TINT_M_PER_PX);
      canvas.height = Math.ceil((T.rows * T.cell) / TINT_M_PER_PX);
      T.tint = { canvas, g: canvas.getContext('2d'), ready: false };
    }
    const g = T.tint.g, top = T.y0 + T.rows * T.cell, until = Math.min(T.rows, row + 6);
    g.beginPath();
    for (let j = row; j < until; j++) {
      for (let i = 0; i < T.cols; i++) {
        const c = T.cells[j * T.cols + i];
        if (!c) continue;
        for (let q = 0; q < c.n; q++) {
          const X = (c.x[q] - T.x0) / TINT_M_PER_PX, Y = (top - c.y[q]) / TINT_M_PER_PX, R = (c.r[q] * 1.1) / TINT_M_PER_PX;
          g.moveTo(X + R, Y);
          g.arc(X, Y, R, 0, 7);
        }
      }
    }
    g.fill();
    if (until < T.rows) { setTimeout(() => paintTint(T, until), 0); return; }
    T.tint.ready = true;
    mapVersion++;
    requestFrame();
  }
  // Calls back for every cell of trees that meets the rectangle.
  function treeCells(x0, y0, x1, y1, each) {
    const T = TREES, i0 = Math.max(0, Math.floor((x0 - T.x0) / T.cell)), i1 = Math.min(T.cols - 1, Math.floor((x1 - T.x0) / T.cell));
    const j0 = Math.max(0, Math.floor((y0 - T.y0) / T.cell)), j1 = Math.min(T.rows - 1, Math.floor((y1 - T.y0) / T.cell));
    for (let j = j1; j >= j0; j--) for (let i = i0; i <= i1; i++) { const c = T.cells[j * T.cols + i]; if (c) each(c); }
  }
  async function loadTrees() {
    if (!DATA_EL.dataset.trees) return;
    try {
      const response = await fetch(DATA_EL.dataset.trees);
      if (response.ok) useTrees(await response.json());
    } catch { /* the map is whole without trees */ }
  }

  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const fmt = (m) => `${String(Math.floor(m / 60) % 24).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;

  // --- Colour ---------------------------------------------------------------
  const TOKENS = ['ground', 'shade', 'bldg', 'sheet', 'ink', 'mut', 'sun', 'slot', 'line', 'dot', 'row', 'water'];
  const keys = (s) => s.split(' ').map((x) => `#${x}`);

  // Keyed on sun height scaled so the day's peak is 55 (see equivalentAltitude).
  const DARK_FROM = 7;
  const DARK = [
    [-6, keys('0E0D30 0B0A28 22215A 0D0C28 F2EEFA B4AED0 FFA95C 2E2C58 24224C 0D0C28 25234F 12254F')],
    [-2, keys('17164A 121140 2C2A6C 12113A F2EEFA B8B2D6 FFA95C 34315F 2A2755 12113A 2C2958 1A2F63')],
    [2, keys('4F3A96 35297C 6650AE 1E1A44 F4EFFA BFB6D8 FFA050 3D3568 322A5A 1E1A44 352C60 3E4FA6')],
    [7, keys('E8705E 4F3A96 F2A88E 2A1F4A F6EFFA C4B8DA FF9A4D 4A3D70 3E3260 2A1F4A 42346A 6C7FC4')],
  ];
  const AFTERNOON = [
    [7, keys('E8705E 4F3A96 F2A88E FFE1CF 2B1230 63405A B8391A EBC8BA F4D6C8 33246E FBCFB9 5F7FC8')],
    [12, keys('FF9A58 6448AE FFC79A FFEBD6 2F1530 6A4560 C84512 EFD2BD F6DFCB 3F2E80 FFDCBE 6FA8D6')],
    [20, keys('FFC56E 8470CC FFEBC8 FFF6E6 33213F 6C5367 D9531C F0DECC F7E8D9 4D3D8C FFE6CF 8CC4E0')],
    [35, keys('FFE3C2 A79ADF FFF8EE FFFDF9 2F2748 6A6189 E25A1E E7E1F3 F1ECF7 5B4F98 FFF0E6 9FD6E6')],
    [55, keys('FFF6DC A9B4F0 FFFFFF FFFFFF 2A2448 625A82 E25A1E E6E5F6 F0EFF9 4F4A9A FFF2E2 A8E0EC')],
  ];
  const MORNING = [
    AFTERNOON[0],
    [12, keys('FFC6A8 7C7FD6 FFE0CC FFF0E6 2A2048 5F4F70 D64A26 EAD6D8 F3E2E0 3E3880 FCDDD4 86B6DC')],
    [20, keys('FFDFB0 8F97DF FFF1DE FFF9F0 2C2448 63597D DB531F E8E0EC F2EAEC 4A478F FFEBDD 98CCE6')],
    [35, keys('FFEECB 9FACE8 FFFDF3 FFFFFA 2A2848 615F85 E25A1E E3E4F3 EEEFF7 54579E FFF0E3 A5DAEA')],
    AFTERNOON[4],
  ];

  const toLinear = (c) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  const toSrgb = (x) => { x = clamp(x, 0, 1); return Math.round(255 * (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055)); };
  const toLab = (h) => {
    const n = parseInt(h.slice(1), 16);
    const r = toLinear((n >> 16) & 255), g = toLinear((n >> 8) & 255), b = toLinear(n & 255);
    const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
    const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
    const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
    return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
  };
  const toHex = ([L, a, b]) => {
    const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
    const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
    const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
    const rgb = [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s];
    return `#${rgb.map((v) => toSrgb(v).toString(16).padStart(2, '0')).join('')}`;
  };
  const mix = (a, b, t) => a.map((x, k) => x + (b[k] - x) * t);
  const smooth = (t) => t * t * (3 - 2 * t);
  const toLabRamp = (ramp) => ramp.map(([alt, colours]) => [alt, colours.map(toLab)]);
  const LAB_DARK = toLabRamp(DARK);
  const LAB_AFTERNOON = toLabRamp(AFTERNOON);
  const LAB_MORNING = toLabRamp(MORNING);

  const sampleRamp = (ramp, alt) => {
    alt = clamp(alt, ramp[0][0], ramp[ramp.length - 1][0]);
    let k = 0;
    while (k < ramp.length - 2 && alt > ramp[k + 1][0]) k++;
    const t = smooth((alt - ramp[k][0]) / (ramp[k + 1][0] - ramp[k][0]));
    return ramp[k][1].map((c, q) => mix(c, ramp[k + 1][1][q], t));
  };
  // Relative, not absolute: each date runs its full light-to-dark range.
  const equivalentAltitude = (alt, peak) => (alt > 0 ? (alt / peak) * 55 : alt);
  const paletteAt = (date, slot) => {
    const x = equivalentAltitude(date.sun[slot][1], date.noon);
    if (x < DARK_FROM) return sampleRamp(LAB_DARK, x);
    const w = smooth(clamp((SLOTS[slot] - date.noonT + 60) / 120, 0, 1));
    const am = sampleRamp(LAB_MORNING, x);
    const pm = sampleRamp(LAB_AFTERNOON, x);
    return am.map((c, q) => mix(c, pm[q], w));
  };

  // --- Calendar -------------------------------------------------------------
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/Helsinki', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', hourCycle: 'h23' })
      .formatToParts(new Date()).map((p) => [p.type, p.value]),
  );
  const YEAR = +parts.year;
  const dateOf = (n) => new Date(YEAR, 0, n);
  const doyOf = (d) => Math.round((Date.UTC(YEAR, d.getMonth(), d.getDate()) - Date.UTC(YEAR, 0, 0)) / 864e5);
  const shortDate = (d) => `${d.getDate()} ${MONTHS[d.getMonth()]}`;
  const longDate = (d) => `${WEEKDAYS[d.getDay()]} ${shortDate(d)}`;
  const wrapFloat = (n) => ((n - 1) % 365 + 365) % 365 + 1;
  const wrapDay = (n) => Math.round(wrapFloat(n));
  const dayDiff = (a, b) => { let q = a - b; if (q > 182.5) q -= 365; if (q < -182.5) q += 365; return q; };
  const TODAY = Math.min(365, doyOf(new Date(YEAR, +parts.month - 1, +parts.day)));
  const NOW_SLOT = clamp(Math.round((+parts.hour * 60 + +parts.minute - SLOTS[0]) / 30), 0, N - 1);

  // The date slider is a lens around the last resting date: u is -1..1 of the
  // half-track, 46px is about a week and the far edge is half a year.
  const lensDays = (u) => { const a = Math.abs(u); return Math.sign(u) * (23 * a + 159 * a ** 5); };
  const lensPos = (days) => {
    const target = Math.min(182, Math.abs(days));
    let lo = 0, hi = 1;
    for (let k = 0; k < 26; k++) { const m = (lo + hi) / 2; if (lensDays(m) < target) lo = m; else hi = m; }
    return Math.sign(days) * lo;
  };

  const peakAt = (n) => {
    if (n <= DATES[0].doy) return DATES[0].noon;
    for (let k = 1; k < DATES.length; k++) {
      if (n <= DATES[k].doy) return DATES[k - 1].noon + (DATES[k].noon - DATES[k - 1].noon) * (n - DATES[k - 1].doy) / (DATES[k].doy - DATES[k - 1].doy);
    }
    return DATES[DATES.length - 1].noon;
  };
  const SEASON_START = [60, 152, 244, 335];
  const SEASON_NAME = ['Spring', 'Summer', 'Autumn', 'Winter'];
  const SEASON_COLOUR = ['#7CC47A', '#F5B93A', '#D9743A', '#7FB3E6'].map(toLab);
  const seasonOf = (n) => (n < 60 || n >= 335 ? 3 : n < 152 ? 0 : n < 244 ? 1 : 2);
  const seasonColour = (n) => {
    for (let k = 0; k < 4; k++) {
      const q = dayDiff(n, SEASON_START[k]);
      if (Math.abs(q) <= 12) return toHex(mix(SEASON_COLOUR[(k + 3) % 4], SEASON_COLOUR[k], (q + 12) / 24));
    }
    return toHex(SEASON_COLOUR[seasonOf(n)]);
  };
  const SEASON_ICON = [
    '<path d="M6 11V5M6 7C6 4 4 3 2 3c0 3 2 4 4 4zM6 6c0-3 2-4 4-4 0 3-2 4-4 4z"/>',
    '<circle cx="6" cy="6" r="2.3"/><path d="M6 .8v1.4M6 9.8v1.4M.8 6h1.4M9.8 6h1.4M2.3 2.3l1 1M8.7 8.7l1 1M2.3 9.7l1-1M8.7 3.3l1-1"/>',
    '<path d="M2 10C2 5 5 2 10 2c0 5-3 8-8 8zM2 10l4-4"/>',
    '<path d="M6 1v10M1.7 3.5l8.6 5M1.7 8.5l8.6-5"/>',
  ].map((p) => `<svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`);

  // --- Page -----------------------------------------------------------------
  const app = document.getElementById('app');
  // Drawn from an attribute: as real text, iOS Safari links these as a phone number.
  const HOUR_LABELS = [8, 12, 16, 20, 23]
    .map((h) => `<span aria-hidden="true" data-label="${String(h).padStart(2, '0')}" style="left:${(((h - 8) * 2 + 0.5) / N) * 100}%"></span>`).join('');
  app.innerHTML = `
    <canvas class="map"></canvas>
    <div class="credit">© City of Helsinki, HSY, OpenStreetMap, FMI</div>
    <button class="locate" aria-label="Show where I am"><svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M14 2L2 7.2l5.3 1.5L8.8 14z"/></svg></button>
    <div class="locate-note" hidden></div>
    <div class="drinks"><div class="drink-note" hidden></div><button class="drink" aria-haspopup="true" aria-expanded="false"></button><div class="drink-menu" hidden></div></div>
    <div class="sheet">
      <button class="stats round" aria-label="Sunniest terraces"><svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3.5 14V8.5M8 14V3M12.5 14v-3.5"/></svg></button>
      <button class="pill" aria-label="Drag sideways to change the value, or up and down to resize the table. Arrow keys also work."></button>
      <div class="column"></div><div class="neck"></div>
      <div class="hrow">
        <div class="date-buttons">
          <button class="date" aria-label="Change date"></button>
          <button class="today" aria-label="Go back to today">Today</button>
          <span class="no-forecast" hidden>no forecast yet</span>
        </div>
        <span class="count"></span><span class="in-view">in this view</span>
      </div>
      <div class="track-wrap"><div class="track"></div></div>
      <div class="mini"></div>
      <div class="wrap"><div class="list"><div class="rows"></div></div></div>
    </div>
    <div class="timebar"><div class="tb-head"><span class="tb-hint">Drag the pill, or use ← → keys</span></div></div>
    <div class="board" hidden>
      <button class="board-close round" aria-label="Back to the table"><svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg></button>
      <div class="board-head"><h2>Sunniest terraces</h2><div class="board-sub"></div></div>
      <div class="range"><div class="range-line"></div><button class="range-pill" aria-label="Drag to change the time range"></button><div class="range-stops"></div></div>
      <div class="board-axis"><span></span><span></span></div>
      <div class="board-list"></div>
    </div>
    <div class="board prices" hidden>
      <button class="board-close round" aria-label="Back to the table"><svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg></button>
      <div class="board-head"><h2></h2><div class="board-sub">Prices reported by visitors</div></div>
      <div class="price-list"></div>
      <div class="price-foot"></div>
      <div class="board-foot">Prices come from visitors and can be out of date. Tuopille counts how the page is used, without cookies or anything that identifies you.</div>
    </div>`;
  const $ = (q) => app.querySelector(q);
  const canvas = $('.map'), sheet = $('.sheet'), pill = $('.pill'), column = $('.column'), neck = $('.neck');
  const track = $('.track'), mini = $('.mini'), wrap = $('.wrap'), list = $('.list'), rows = $('.rows');
  const dateButton = $('.date'), todayButton = $('.today'), hrow = $('.hrow'), countLabel = $('.count');
  const statsButton = $('.stats'), noForecastNote = $('.no-forecast');
  const locateButton = $('.locate'), locateNote = $('.locate-note');
  const drinks = $('.drinks'), drinkButton = $('.drink'), drinkMenu = $('.drink-menu'), drinkNote = $('.drink-note');
  const timebar = $('.timebar'), tbHead = $('.tb-head'), dateButtons = $('.date-buttons'), trackWrap = $('.track-wrap');
  const board = $('.board'), rangeBox = $('.range'), rangePill = $('.range-pill'), rangeStops = $('.range-stops'), boardList = $('.board-list');
  const pricePanel = $('.prices'), priceHead = $('.prices h2'), priceList = $('.price-list'), priceFoot = $('.price-foot');

  // --- Server ---------------------------------------------------------------
  // The page needs its server only for prices, the usage log and the latest
  // sunshine. Both ways wait until Shiny is up.
  const toServer = (name, value) => {
    if (window.Shiny && window.Shiny.setInputValue) window.Shiny.setInputValue(name, value, { priority: 'event' });
    else setTimeout(() => toServer(name, value), 200);
  };
  const fromServer = (name, handle) => {
    if (window.Shiny && window.Shiny.addCustomMessageHandler) window.Shiny.addCustomMessageHandler(name, handle);
    else setTimeout(() => fromServer(name, handle), 50);
  };

  // --- Usage log ------------------------------------------------------------
  // Counts what is done on the page without saying who did it: nothing is
  // kept in the browser for it, and the server stores no address.
  const OPENED = performance.now();
  const LOG_EVERY_MS = 4000;
  let outbox = [], outboxTimer = 0;
  const resting = new Map(), lastLogged = new Map();
  function sendLog() {
    clearTimeout(outboxTimer);
    outboxTimer = 0;
    if (outbox.length) toServer('terracer_events', outbox);
    outbox = [];
  }
  function log(name, detail = {}) {
    outbox.push({ n: name, t: Math.round((performance.now() - OPENED) / 1000), d: detail });
    if (!outboxTimer) outboxTimer = setTimeout(sendLog, LOG_EVERY_MS);
  }
  // For values that change in runs, like the time under a drag: only where
  // one comes to rest is logged, and only if that differs from the last time.
  function logRested(name) {
    const text = JSON.stringify(resting.get(name).detail);
    clearTimeout(resting.get(name).timer);
    resting.delete(name);
    if (text === lastLogged.get(name)) return;
    lastLogged.set(name, text);
    log(name, JSON.parse(text));
  }
  function logAtRest(name, detail, wait = 1500) {
    if (resting.has(name)) clearTimeout(resting.get(name).timer);
    resting.set(name, { detail, timer: setTimeout(() => logRested(name), wait) });
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) return;
    for (const name of [...resting.keys()]) logRested(name);
    sendLog();
  });
  const ctx = canvas.getContext('2d');
  // The map is painted from three layers, so colours can ease every frame
  // without redrawing geometry: shadows (per sun position), water, and
  // streets with buildings. Each is one colour, recoloured in place.
  const layer = () => { const c = document.createElement('canvas'); return { canvas: c, g: c.getContext('2d'), colour: '' }; };
  const shadowMask = layer(), waterMask = layer(), baseMask = layer(), railMask = layer();
  // Trees add four more: the dappled shade they cast, and a crown's dark rim,
  // body and lit patch.
  const treeShade = layer(), treeDark = layer(), treeMid = layer(), treeLit = layer();
  const MASKS = [shadowMask, waterMask, baseMask, railMask, treeShade, treeDark, treeMid, treeLit];
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;

  const DEFAULT_ZOOM = 2; // metres per CSS pixel; smaller is closer
  const MIN_ZOOM = 0.5;
  const MIN_ROAD_PX = { 3: 0.8, 8: 1.5, 13: 2.5 };
  const FOOTPATHS_FADE = [3, 4.5]; // zoom over which the thinnest streets fade out
  const ROAD_ALPHA = 0.6;
  // A track's bed is wider than the 4.5 m between neighbouring tracks.
  const RAIL_BED_M = 5.5, MIN_RAIL_BED_PX = 1.5, RAIL_BED_ALPHA = 0.3;
  const RAIL_M = 1.4, MIN_RAIL_PX = 0.7, RAIL_ALPHA = 0.9, RAIL_TONE = 0.45;
  const HULL_ZOOM = 6; // from here shadows are cast from each building's outline hull
  const MAX_SHADOW_M = 260;
  const TREE_GREEN = '#7CC47A'; // spring, from the date ribbon
  const TREE_TINT_ZOOM = 2.6; // further out, trees are a flat tint
  const TINT_M_PER_PX = 4; // scale of the one picture that holds the tint
  const TREE_DETAIL_ZOOM = 1; // closer in, every crown gets its own outline
  const TREE_FLECK_ZOOM = 1.4; // sun flecks in the shade, where a fleck is a pixel or more
  const TREE_SHADE_SIZES = 6;
  const TREE_SHADE_ALPHA = 0.6; // leaves let some light through
  const TREE_SHADE_M = 120;
  const FLECK_TILE_M = 32, FLECK_PX_PER_M = 4;
  const ROW_H = 48; // keep in step with .list .row in terracer.css
  const ROW_MORE = 30; // added to the picked row for one line of prices, as .more in terracer.css
  const ROW_LINE = 19; // each line of them when there are more
  const ROW_CAPTION = 23; // and for the line under a happy hour's frame, as .under
  const ROW_MARGIN = 8; // rows kept rendered past each edge of the list
  const MIN_VIEW_PX = 120; // a smaller map is a sliver, so the table keeps its bars
  const SETTLE_MS = 120;
  const BATCH = 32; // footprints per filled path
  const MASK_MARGIN = 128; // CSS px drawn around the view, so a pan can reuse the masks
  const SHARP_MS = 90; // rest needed before shifted masks are redrawn
  const VIEW_KEY = 'terracer-view';
  const SNAP_PX = 70;
  const MINI_H = 50;
  const FULL_TABLE_PAD = 82; // the full list keeps the pill 8 px under the round buttons, the gap between the two of them

  // Wide windows: the map edge to edge, the list as a floating card on the
  // left and the time on a bar along the bottom of the map.
  const WIDE = matchMedia('(min-width: 900px) and (min-height: 560px)');
  const LIST_ROOM = 432; // card width plus its margins, keep in step with terracer.css
  const TIMEBAR_ROOM = 112;
  const CARD_ROOM = 352; // the price card's width plus its margins, keep in step with terracer.css
  let wide = null;
  let W = 0, H = 0, MID = 0, MAP_TOP = 0, maxZoom = 5;
  let doy = TODAY, slot = NOW_SLOT, picking = false;
  let rest = doy, lensCentre = doy;
  let dateRow, weekday;
  const middayHour = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/Helsinki', hour: 'numeric', hourCycle: 'h23' });
  const offsetOn = (d) => +middayHour.format(new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate(), 10))) - 10;
  const dayOfYear = (d) => Math.min(365, Math.round((Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) - Date.UTC(d.getFullYear(), 0, 0)) / 864e5));
  // Slots are clock times, so a sample across a clock change would be an hour off.
  const sampleFor = (date) => {
    const offset = offsetOn(date), n = dayOfYear(date);
    const distance = (d) => (d.utc === offset ? Math.abs(d.doy - n) : Infinity);
    return DATES.reduce((best, d) => (distance(d) < distance(best) ? d : best));
  };
  const syncDate = () => {
    dateRow = sampleFor(dateOf(doy));
    weekday = (dateOf(doy).getDay() + 6) % 7;
  };
  syncDate();

  // --- Weather --------------------------------------------------------------
  // A sky value is the share of a slot with sun: measured for the past, from
  // cloud cover for the coming days, and null when neither is known.
  const FORECAST_KEY = 'terracer-forecast';
  const FORECAST_MAX_AGE_MS = 3600e3;
  const FORECAST_DAYS = 12;
  const FORECAST_URL = 'https://opendata.fmi.fi/wfs?service=WFS&version=2.0.0&request=getFeature&storedquery_id=fmi::forecast::edited::weather::scandinavia::point::simple&latlon=60.1836,24.9515&parameters=TotalCloudCover&timestep=60&endtime=';
  const FORECAST_FILL_HOURS = 6; // later forecast steps are three-hourly
  const HOUR_MS = 3600e3;

  const decodeSky = (digits) => [...digits].map((c) => parseInt(c, 11) / 10);
  const isoDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
  const TODAY_ISO = isoDate(dateOf(TODAY));
  const clock = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/Helsinki', hour: 'numeric', minute: 'numeric', hourCycle: 'h23' });
  const minutesNow = () => { const [h, m] = clock.format(new Date()).split(':'); return +h * 60 + +m; };

  const MEASURED = new Map(Object.entries(DATA.sunshine).map(([day, digits]) => [day, decodeSky(digits)]));
  const skyCache = new Map();
  let forecast = new Map(), forecastTime = 0, forecastLoading = false;

  try {
    const saved = JSON.parse(localStorage.getItem(FORECAST_KEY));
    if (saved) { forecast = new Map(saved.hours); forecastTime = saved.time; }
  } catch { /* no saved forecast */ }

  const forecastSky = (date, minutes, offset) => {
    const instant = Date.UTC(date.getFullYear(), date.getMonth(), date.getDate(), 0, minutes) - offset * HOUR_MS;
    const hour = Math.floor(instant / HOUR_MS) * HOUR_MS;
    // The newest forecast starts on the next full hour, so the current hour looks ahead.
    for (let step = -1; step <= FORECAST_FILL_HOURS; step++) {
      const cloud = forecast.get(hour - step * HOUR_MS);
      if (cloud !== undefined) return 1 - cloud / 100;
    }
    return null;
  };
  function skyRow(date) {
    const key = isoDate(date);
    if (skyCache.has(key)) return skyCache.get(key);
    const measured = MEASURED.get(key), now = minutesNow(), offset = offsetOn(date);
    const row = SLOTS.map((minutes, j) => {
      if (key < TODAY_ISO) return measured ? measured[j] : null;
      if (key === TODAY_ISO && measured && minutes + 30 <= now) return measured[j];
      return forecastSky(date, minutes, offset);
    });
    skyCache.set(key, row);
    return row;
  }

  async function refreshForecast() {
    if (forecastLoading || Date.now() - forecastTime < FORECAST_MAX_AGE_MS) return;
    forecastLoading = true;
    try {
      const end = new Date(Date.now() + FORECAST_DAYS * 864e5).toISOString().slice(0, 19) + 'Z';
      const response = await fetch(FORECAST_URL + end);
      if (!response.ok) return;
      const pattern = /<BsWfs:Time>([^<]*)<\/BsWfs:Time>\s*<BsWfs:ParameterName>TotalCloudCover<\/BsWfs:ParameterName>\s*<BsWfs:ParameterValue>([^<]*)</g;
      const hours = [...(await response.text()).matchAll(pattern)]
        .filter((m) => m[2] !== 'NaN').map((m) => [Date.parse(m[1]), +m[2]]);
      if (!hours.length) return;
      forecast = new Map(hours);
      forecastTime = Date.now();
      try { localStorage.setItem(FORECAST_KEY, JSON.stringify({ time: forecastTime, hours })); } catch { /* storage full */ }
      weatherChanged();
    } catch { /* keep the saved forecast */ } finally {
      forecastLoading = false;
    }
  }

  const hours = (b) => b.h[weekday];
  const isOpen = (b, j) => { const h = hours(b); return !!h && h[0] <= SLOTS[j] && SLOTS[j] < h[1]; };
  const isSunny = (b, j) => isOpen(b, j) && dateRow.s[b.i][j] >= 0.5;
  const sunnyRun = (b, j) => { let k = 0; while (j + k < N && isSunny(b, j + k)) k++; return k; };
  const sunLeft = (b, j) => { let k = 0; for (let q = j; q < N; q++) if (isSunny(b, q)) k++; return k; };
  const nextSun = (b, j) => { for (let q = j; q < N; q++) if (isSunny(b, q)) return q; return -1; };
  const byName = new Intl.Collator().compare;
  // Sunny now, then most open sun left (weighted by the sky), then open now.
  // Keys are worked out once per bar, not once per comparison.
  function rank(bars) {
    const sky = skyRow(dateOf(doy));
    return bars.map((b) => {
      let skyTotal = 0, left = 0;
      for (let q = slot; q < N; q++) if (isSunny(b, q)) { left++; skyTotal += sky[q] ?? 1; }
      return { b, now: +isSunny(b, slot), skyTotal, left, open: +isOpen(b, slot) };
    }).sort((p, q) => (q.now - p.now) || (q.skyTotal - p.skyTotal) || (q.left - p.left) || (q.open - p.open) || byName(p.b.n, q.b.n))
      .map((k) => k.b);
  }

  // The table lists the bars in the visible map, as of the last time it settled.
  let inView = BARS, order = [], rowOf = new Map(), selected = null;
  const setOrder = (bars) => { order = bars; rowOf = new Map(bars.map((b, i) => [b, i])); };
  let colours = paletteAt(dateRow, slot).map((c) => [...c]), P = {};
  let top = 0, topTarget = 0, raf = 0;
  let cx = 0, cy = 0, cxTarget = 0, cyTarget = 0;

  // The last view is restored; stored in map coordinates, so new data keeps it.
  let start = { x: DATA.centre[0], y: DATA.centre[1], zoom: DEFAULT_ZOOM };
  try {
    const saved = JSON.parse(localStorage.getItem(VIEW_KEY));
    if (saved && [saved.x, saved.y, saved.z].every(Number.isFinite)) start = { x: saved.x - DATA.origin[0], y: saved.y - DATA.origin[1], zoom: saved.z };
  } catch { /* no saved view */ }
  const saveView = () => {
    try { localStorage.setItem(VIEW_KEY, JSON.stringify({ x: Math.round(cx + DATA.origin[0]), y: Math.round(cy + DATA.origin[1]), z: +zoom.toFixed(3) })); } catch { /* storage off */ }
  };
  let zoom = start.zoom, zoomTarget = start.zoom;

  // The closed list's card shows the selected venue as the list does: with its prices and the way in to change them.
  const miniHeight = () => MINI_H + (selected ? picked().more : 0);
  const cardHeight = () => (picking ? 50 + 52 : 44 + 20) + miniHeight() + 4;
  // The card's height follows the venue picked, and a sheet resting as the card stays one.
  function sizeCard() {
    if (!H) return;
    const wasFullMap = Math.abs(topTarget - MAP_TOP) < 1;
    MAP_TOP = wide ? H : H - 12 - cardHeight();
    if (wasFullMap) topTarget = MAP_TOP;
  }
  const viewCentreY = () => (wide ? (H - TIMEBAR_ROOM) / 2 : top / 2 + 8);
  const viewCentreX = () => (wide ? (LIST_ROOM + W - CARD_ROOM) / 2 : W / 2); // between the list and the price card
  const visibleBottom = () => (top >= MAP_TOP - 100 ? H : top);
  // The map can be moved until its edge meets the edge of what is in sight. On
  // a wide window that is the list card on the left and the time bar below,
  // so the venues at the west and south edges come out from under them.
  const clearLeft = () => (wide ? LIST_ROOM : 0);
  const clearRight = () => (wide ? W - CARD_ROOM : W);
  const clearBottom = () => (wide ? H - TIMEBAR_ROOM : visibleBottom());
  const clampCx = (x) => { const a = X0 + (viewCentreX() - clearLeft()) * zoom, b = X1 - (clearRight() - viewCentreX()) * zoom; return a < b ? clamp(x, a, b) : (a + b) / 2; };
  const clampCy = (y) => { const a = Y0 + (clearBottom() - viewCentreY()) * zoom, b = Y1 - viewCentreY() * zoom; return a < b ? clamp(y, a, b) : (a + b) / 2; };
  const px = (x) => viewCentreX() + (x - cx) / zoom;
  const py = (y) => viewCentreY() - (y - cy) / zoom;

  function applyColours() {
    TOKENS.forEach((name, k) => {
      const hex = toHex(colours[k]);
      if (hex !== P[name]) { P[name] = hex; app.style.setProperty(`--${name}`, hex); }
    });
    document.body.style.background = P.sheet;
  }

  function placeHandle() {
    const width = pill.parentElement.clientWidth || W;
    const inner = track.clientWidth || width - 32;
    const x = (wide ? 24 : 16) + (picking ? (1 + lensPos(dayDiff(doy, lensCentre))) / 2 : (slot + 0.5) / N) * inner;
    const slotWidth = inner / N;
    const pillTop = wide ? -18 : parseFloat(pill.style.top) || -18;
    pill.style.left = `${clamp(x, 50, width - 50)}px`;
    column.style.display = picking || wide ? 'none' : 'block';
    column.style.left = `${x - slotWidth / 2}px`;
    column.style.width = `${slotWidth}px`;
    column.style.top = `${Math.max(0, pillTop + 18)}px`;
    neck.style.left = `${x - 6}px`;
    neck.style.top = `${pillTop + 35}px`;
  }

  // Full-screen map turns the sheet into a floating card.
  function shapeSheet() {
    if (wide) { placeHandle(); return; }
    const e = smooth(clamp((top - (MAP_TOP - 118)) / 118, 0, 1));
    const nearTop = Math.min(top, 84) / 84;
    sheet.style.top = `${top}px`;
    sheet.style.left = sheet.style.right = `${10 * e}px`;
    sheet.style.bottom = `${12 * e}px`;
    sheet.style.paddingTop = `${FULL_TABLE_PAD * (1 - nearTop)}px`;
    const statsShown = clamp(1 - nearTop * 2, 0, 1);
    statsButton.style.opacity = statsShown;
    statsButton.style.pointerEvents = statsShown > 0.9 ? 'auto' : 'none';
    const mapShown = clamp((top - 60) / 40, 0, 1);
    locateButton.style.opacity = locateNote.style.opacity = mapShown;
    locateButton.style.pointerEvents = mapShown > 0.9 ? 'auto' : 'none';
    // The drink button is on the map too, and beside the leaderboard button once the list covers the map.
    const up = top < 50, drinksShown = up ? statsShown : mapShown;
    if ((drinks.parentElement === sheet) !== up) (up ? sheet : app).append(drinks);
    drinks.style.opacity = drinksShown;
    drinks.style.pointerEvents = drinksShown > 0.9 ? 'auto' : 'none';
    sheet.style.borderRadius = `${28 * nearTop}px ${28 * nearTop}px ${24 * e}px ${24 * e}px`;
    mini.style.height = `${miniHeight() * e}px`;
    mini.style.opacity = e;
    wrap.style.opacity = 1 - e;
    wrap.style.visibility = e > 0.97 ? 'hidden' : 'visible';
    pill.style.top = `${-18 + FULL_TABLE_PAD * (1 - nearTop)}px`;
    column.style.bottom = `${10 * e}px`;
    placeHandle();
  }

  // The map rectangle in metres: west, south, east, north.
  const viewBox = (bottom = H) => {
    const v = viewCentreY(), h = viewCentreX();
    return [cx - h * zoom, cy - (bottom - v) * zoom, cx + (W - h) * zoom, cy + v * zoom];
  };
  const viewKey = () => `${cx} ${cy} ${zoom} ${top} ${W} ${H}`;
  const found = [];
  let VB = 0;

  // Masks are drawn for a view plus a margin. While the view moves they are
  // shifted and scaled instead of redrawn, and redrawn sharp once it rests.
  let mask = null, maskSun = '', treeSun = '', drawnView = '', sharpTimer = 0, sharpen = false;
  const maskW = () => W + 2 * MASK_MARGIN, maskH = () => H + 2 * MASK_MARGIN;
  // Where the masks sit on screen: scale, then offset of their top-left corner.
  const maskPlace = () => {
    const s = mask.zoom / zoom;
    return [s, viewCentreX() + (mask.cx - cx) / zoom - (MASK_MARGIN + mask.vx) * s, viewCentreY() - (mask.cy - cy) / zoom - (MASK_MARGIN + mask.v) * s];
  };
  const maskCovers = () => {
    const [s, x, y] = maskPlace();
    return s > 0.67 && s < 1.5 && x <= 0 && y <= 0 && x + maskW() * s >= W && y + mask.bottom * s >= VB;
  };
  // Mask pixels from map metres, and the map rectangle a mask covers.
  const maskTransform = () => { const k = 1 / mask.zoom; return [k, MASK_MARGIN + mask.vx - mask.cx * k, MASK_MARGIN + mask.v + mask.cy * k]; };
  const maskBox = () => {
    const z = mask.zoom;
    return [mask.cx - (mask.vx + MASK_MARGIN) * z, mask.cy - (mask.bottom - MASK_MARGIN - mask.v) * z, mask.cx + (W - mask.vx + MASK_MARGIN) * z, mask.cy + (mask.v + MASK_MARGIN) * mask.zoom];
  };

  function drawMap() {
    if (top < 4 || !W) return;
    // Only the strip above the sheet is painted, plus room for its rounded corners.
    VB = Math.min(H, Math.ceil(visibleBottom()) + 32);
    const view = viewKey();
    const moving = !sharpen && (view !== drawnView || touching());
    drawnView = view;
    const [azimuth, altitude] = dateRow.sun[slot];
    const sun = `${azimuth} ${altitude}`;
    let exact = mask && mask.version === mapVersion && mask.W === W && mask.H === H
      && mask.cx === cx && mask.cy === cy && mask.zoom === zoom && mask.v === viewCentreY() && mask.vx === viewCentreX() && mask.bottom >= VB + MASK_MARGIN;
    if (!exact && (!moving || !mask || mask.version !== mapVersion || mask.W !== W || mask.H !== H || !maskCovers())) {
      mask = { cx, cy, zoom, v: viewCentreY(), vx: viewCentreX(), bottom: Math.min(maskH(), VB + 2 * MASK_MARGIN), W, H, version: mapVersion };
      drawStatic();
      drawShadows(azimuth, altitude);
      drawTreeShade(azimuth, altitude);
      drawTrees(azimuth);
      maskSun = treeSun = sun;
      exact = true;
    } else if (sun !== maskSun) {
      drawShadows(azimuth, altitude);
      drawTreeShade(azimuth, altitude);
      maskSun = sun;
    }
    // The crowns' lit side follows the sun. Redrawing them costs more than a
    // frame, so it waits until the time has stopped being dragged.
    if (sun !== treeSun && !touching()) { drawTrees(azimuth); treeSun = sun; }
    clearTimeout(sharpTimer);
    if (!exact) sharpTimer = setTimeout(() => { sharpen = true; drawMap(); sharpen = false; }, SHARP_MS);

    // Beyond the map's edge is open water on three sides, so that is what shows there.
    ctx.fillStyle = P.water;
    ctx.fillRect(0, 0, W, VB);
    ctx.fillStyle = P.ground;
    ctx.fillRect(px(X0), py(Y1), (X1 - X0) / zoom, (Y1 - Y0) / zoom);
    const edge = py(Y1);
    if (edge > 0) {
      const far = 4 * NORTH_DEPTH_M; // further than any screen shows
      ctx.beginPath();
      for (const [a, b] of NORTH) {
        ctx.moveTo(px(a), edge + 0.5);
        ctx.lineTo(px(a - far), py(Y1 + far));
        ctx.lineTo(px(b + far), py(Y1 + far));
        ctx.lineTo(px(b), edge + 0.5);
        ctx.closePath();
      }
      ctx.fill();
    }
    if (TREES && altitude > 0.3) { ctx.globalAlpha = TREE_SHADE_ALPHA; paint(treeShade, P.shade); ctx.globalAlpha = 1; }
    paint(shadowMask, P.shade);
    if (RAILS.length) paint(railMask, railTone());
    if (WATER.length) paint(waterMask, P.water);
    if (BLOCKS.length || ROADS.length) paint(baseMask, P.bldg);
    if (TREES) {
      const [dark, mid, lit] = treeTones();
      paint(treeDark, dark);
      paint(treeMid, mid);
      paint(treeLit, altitude > 0.3 ? lit : mid); // no lit side after sunset
    }
    drawDots();
    drawHere();
    drawLabel();
  }

  // drawImage for a source rectangle that may reach past the picture's edge.
  // Only the part inside is drawn. Asked for more, Safari stretches the edge
  // pixels across the rest, which smeared the trees into stripes.
  function drawPart(g, picture, sx, sy, sw, sh, dx, dy, dw, dh) {
    const x0 = Math.max(sx, 0), y0 = Math.max(sy, 0), x1 = Math.min(sx + sw, picture.width), y1 = Math.min(sy + sh, picture.height);
    if (x1 <= x0 || y1 <= y0 || sw <= 0 || sh <= 0) return;
    const kx = dw / sw, ky = dh / sh;
    g.drawImage(picture, x0, y0, x1 - x0, y1 - y0, dx + (x0 - sx) * kx, dy + (y0 - sy) * ky, (x1 - x0) * kx, (y1 - y0) * ky);
  }

  function paint(layer, colour) {
    if (layer.colour !== colour) {
      // Keeps each pixel's coverage and swaps its colour.
      const g = layer.g;
      g.globalCompositeOperation = 'source-in';
      g.fillStyle = colour;
      g.fillRect(0, 0, maskW(), mask.bottom);
      g.globalCompositeOperation = 'source-over';
      layer.colour = colour;
    }
    const [s, x, y] = maskPlace();
    drawPart(ctx, layer.canvas, (-x / s) * dpr, (-y / s) * dpr, (W / s) * dpr, (VB / s) * dpr, 0, 0, W, VB);
  }

  // Buildings smaller than about a pixel are left out when zoomed far out.
  const minArea = (z) => (z > 3 ? (0.6 * z) ** 2 : 0);

  function drawShadows(azimuth, altitude) {
    const g = shadowMask.g;
    g.clearRect(0, 0, maskW(), maskH());
    g.fillStyle = shadowMask.colour = P.shade;
    const [k, ox, oy] = maskTransform();
    if (altitude <= 0.3) {
      // Night shades the land only: the map and the land north of it. The open
      // water past the other edges keeps the colour of the water on the map.
      const far = 4 * NORTH_DEPTH_M;
      g.beginPath();
      g.rect(ox + X0 * k, oy - Y1 * k, (X1 - X0) * k, (Y1 - Y0) * k);
      for (const [a, b] of NORTH) {
        g.moveTo(ox + a * k, oy - Y1 * k + 0.5);
        g.lineTo(ox + (a - far) * k, oy - (Y1 + far) * k);
        g.lineTo(ox + (b + far) * k, oy - (Y1 + far) * k);
        g.lineTo(ox + b * k, oy - Y1 * k + 0.5);
        g.closePath();
      }
      g.fill();
      return;
    }
    const perMetre = 1 / Math.tan((altitude * Math.PI) / 180);
    const sx = -Math.sin((azimuth * Math.PI) / 180), sy = -Math.cos((azimuth * Math.PI) / 180);
    const [left, south, right, north] = maskBox();
    const reach = MAX_SHADOW_M + 10;
    const smallest = minArea(mask.zoom), hulls = mask.zoom >= HULL_ZOOM;
    // A path per building: one path for all of them would overlap itself
    // everywhere, which is slow to fill. Far out, each shadow is one convex
    // polygon, the building's hull swept along the sun's direction.
    for (const b of query(BLOCK_GRID, left - reach, south - reach, right + reach, north + reach, found)) {
      if (b.area < smallest) continue;
      const length = Math.min(b.height * perMetre, MAX_SHADOW_M), ex = sx * length, ey = sy * length;
      if (length * k < 0.5) continue; // hidden under the building itself
      if (Math.max(b.x1, b.x1 + ex) < left || Math.min(b.x0, b.x0 + ex) > right || Math.max(b.y1, b.y1 + ey) < south || Math.min(b.y0, b.y0 + ey) > north) continue;
      g.beginPath();
      if (hulls) sweepHull(g, b.hull ||= hullOf(b.ring), ex, ey, k, ox, oy);
      else sweepRing(g, b.ring, ex, ey, k, ox, oy);
      g.fill();
    }
  }

  // Edges the sun leaves the footprint through: their sweep is the shadow's outline.
  const leaves = (r, q, ex, ey) => {
    const n = r.length;
    return (r[(q + 3) % n] - r[q + 1]) * ex - (r[(q + 2) % n] - r[q]) * ey > 0;
  };
  // Any footprint: the swept far-side edges plus the footprint moved to the
  // shadow's tip, all wound the same way so overlaps add up under nonzero.
  function sweepRing(g, r, ex, ey, k, ox, oy) {
    const n = r.length;
    for (let q = 0; q < n; q += 2) {
      if (!leaves(r, q, ex, ey)) continue;
      const ax = r[q], ay = r[q + 1], bx = r[(q + 2) % n], by = r[(q + 3) % n];
      g.moveTo(ox + ax * k, oy - ay * k);
      g.lineTo(ox + (ax + ex) * k, oy - (ay + ey) * k);
      g.lineTo(ox + (bx + ex) * k, oy - (by + ey) * k);
      g.lineTo(ox + bx * k, oy - by * k);
      g.closePath();
    }
    traceRing(g, r, ex, ey, k, ox, oy);
  }
  // A convex hull swept along (ex, ey) is convex too: far-side edges move to the
  // tip, near-side ones stay, and the two chains join where the sides switch.
  function sweepHull(g, r, ex, ey, k, ox, oy) {
    const n = r.length;
    let first = true;
    const to = (x, y) => { if (first) { g.moveTo(ox + x * k, oy - y * k); first = false; } else g.lineTo(ox + x * k, oy - y * k); };
    for (let q = 0; q < n; q += 2) {
      const before = leaves(r, (q - 2 + n) % n, ex, ey), after = leaves(r, q, ex, ey);
      const x = r[q], y = r[q + 1];
      if (before && after) to(x + ex, y + ey);
      else if (!before && !after) to(x, y);
      else if (after) { to(x, y); to(x + ex, y + ey); } else { to(x + ex, y + ey); to(x, y); }
    }
    g.closePath();
  }

  function drawStatic() {
    const [left, south, right, north] = maskBox();
    const [k, ox, oy] = maskTransform(), z = mask.zoom;
    const w = waterMask.g;
    w.clearRect(0, 0, maskW(), maskH());
    w.fillStyle = waterMask.colour = P.water;
    w.beginPath();
    for (const p of WATER) {
      if (p.x1 < left || p.x0 > right || p.y1 < south || p.y0 > north) continue;
      for (const ring of p.rings) traceRing(w, ring, 0, 0, k, ox, oy);
    }
    w.fill('evenodd');

    // Railway tracks: a faint bed that joins up where tracks run side by side,
    // then a line per track. One path, so the bed is an even tint all over.
    const t = railMask.g;
    t.clearRect(0, 0, maskW(), maskH());
    t.lineCap = t.lineJoin = 'round';
    t.strokeStyle = railMask.colour = railTone();
    t.beginPath();
    for (const r of query(RAIL_GRID, left, south, right, north, found)) {
      const l = r.line;
      t.moveTo(ox + l[0] * k, oy - l[1] * k);
      for (let q = 2; q < l.length; q += 2) t.lineTo(ox + l[q] * k, oy - l[q + 1] * k);
    }
    t.globalAlpha = RAIL_BED_ALPHA;
    t.lineWidth = Math.max(RAIL_BED_M * k, MIN_RAIL_BED_PX);
    t.stroke();
    t.globalAlpha = RAIL_ALPHA;
    t.lineWidth = Math.max(RAIL_M * k, MIN_RAIL_PX);
    t.stroke();
    t.globalAlpha = 1;

    // Streets are translucent, so they stay visible in both sun and shade.
    // They go in solid, narrowest first, and are thinned all at once afterwards:
    // where a street meets a wider one the two do not add up to a lighter patch.
    const g = baseMask.g;
    g.clearRect(0, 0, maskW(), maskH());
    g.lineCap = g.lineJoin = 'round';
    g.strokeStyle = g.fillStyle = baseMask.colour = P.bldg;
    const roads = query(ROAD_GRID, left, south, right, north, found).slice();
    for (const width of ROAD_WIDTHS) {
      const fade = width <= 3 ? clamp((FOOTPATHS_FADE[1] - z) / (FOOTPATHS_FADE[1] - FOOTPATHS_FADE[0]), 0, 1) : 1;
      if (!fade) continue;
      g.globalAlpha = fade;
      g.lineWidth = Math.max(width * k, MIN_ROAD_PX[width] ?? 1);
      g.beginPath();
      for (const r of roads) {
        if (r.width !== width) continue;
        const l = r.line;
        g.moveTo(ox + l[0] * k, oy - l[1] * k);
        for (let q = 2; q < l.length; q += 2) g.lineTo(ox + l[q] * k, oy - l[q + 1] * k);
      }
      g.stroke();
    }
    g.globalCompositeOperation = 'destination-out';
    g.globalAlpha = 1 - ROAD_ALPHA;
    g.fillRect(0, 0, maskW(), maskH());
    g.globalCompositeOperation = 'source-over';
    g.globalAlpha = 1;
    // Footprints go in small batches: one huge path is slow to fill.
    const smallest = minArea(z);
    let batch = 0;
    g.beginPath();
    for (const b of query(BLOCK_GRID, left, south, right, north, found)) {
      if (b.area < smallest) continue;
      traceRing(g, b.ring, 0, 0, k, ox, oy);
      if (++batch % BATCH === 0) { g.fill(); g.beginPath(); }
    }
    g.fill();
  }

  // Greens mixed from the palette, so trees follow the day into the night.
  const channels = (hex) => [1, 3, 5].map((q) => parseInt(hex.slice(q, q + 2), 16));
  const mixHex = (a, b, t) => { const B = channels(b); return `#${channels(a).map((v, q) => Math.round(v + (B[q] - v) * t).toString(16).padStart(2, '0')).join('')}`; };
  let tones = { key: '', value: [] };
  function treeTones() {
    const key = P.ground + P.shade + P.bldg;
    if (tones.key !== key) {
      const [r, g, b] = channels(P.ground), light = (0.3 * r + 0.59 * g + 0.11 * b) / 255;
      const mid = mixHex(P.ground, TREE_GREEN, 0.2 + 0.47 * light); // fainter on dark ground
      tones = { key, value: [mixHex(mid, P.shade, 0.26), mid, mixHex(mid, P.bldg, 0.3)] };
    }
    return tones.value;
  }

  // Tracks are a tone between shade and buildings: darker than sunlit ground,
  // lighter than shade and than the ground at night, so they show on all three.
  const railTone = () => mixHex(P.shade, P.bldg, RAIL_TONE);

  const blank = (m) => { const g = m.g; g.globalCompositeOperation = 'source-over'; g.clearRect(0, 0, maskW(), maskH()); g.fillStyle = m.colour = '#000000'; return g; };

  function drawTrees(azimuth) {
    const dark = blank(treeDark), mid = blank(treeMid), lit = blank(treeLit);
    if (!TREES) return;
    const [left, south, right, north] = maskBox(), [k, ox, oy] = maskTransform(), z = mask.zoom, pad = 8;
    if (z > TREE_TINT_ZOOM) {
      // A flat tint: the piece of the ready-made picture that this mask covers.
      const T = TREES, a = 1 / TINT_M_PER_PX;
      // The piece of a picture (west edge x0, top edge at `top`) that this mask covers.
      const stamp = (picture, x0, top) => drawPart(mid, picture, (left - x0) * a, (top - north) * a, (right - left) * a, (north - south) * a,
        ox + left * k, oy - north * k, (right - left) * k, (north - south) * k);
      if (T.tint && T.tint.ready) stamp(T.tint.canvas, T.x0, T.y0 + T.rows * T.cell);
      if (northTint && northTint.ready && north > Y1) stamp(northTint.canvas, X0 - NORTH_SIDE_M, Y1 + NORTH_DEPTH_M);
      return;
    }
    const ux = Math.sin((azimuth * Math.PI) / 180), uy = Math.cos((azimuth * Math.PI) / 180); // toward the sun
    if (z > TREE_DETAIL_ZOOM) {
      // Small crowns: three discs each, all rims first, so a cell is three fills.
      treeCells(left - pad, south - pad, right + pad, north + pad, (c) => {
        dark.beginPath(); mid.beginPath(); lit.beginPath();
        for (let i = 0; i < c.n; i++) {
          const r = c.r[i], X = ox + c.x[i] * k, Y = oy - c.y[i] * k, R = r * 1.05 * k;
          dark.moveTo(X + R, Y); dark.arc(X, Y, R, 0, 7);
          const mx = X + ux * r * 0.13 * k, my = Y - uy * r * 0.13 * k;
          mid.moveTo(mx + R * 0.88, my); mid.arc(mx, my, R * 0.88, 0, 7);
          const lx = X + ux * r * 0.38 * k, ly = Y - uy * r * 0.38 * k;
          lit.moveTo(lx + R * 0.4, ly); lit.arc(lx, ly, R * 0.4, 0, 7);
        }
        dark.fill(); mid.fill(); lit.fill();
      });
    } else {
      // Close up, north to south: each crown's rim is cut out of the bodies and
      // lit patches behind it, so overlapping trees stay apart.
      // Small crowns are drawn from every other point of their outline.
      const outline = (g, shape, X, Y, R) => {
        const step = R < 6 ? 4 : 2;
        g.beginPath();
        g.moveTo(X + shape[0] * R, Y - shape[1] * R);
        for (let q = step; q < shape.length; q += step) g.lineTo(X + shape[q] * R, Y - shape[q + 1] * R);
        g.closePath();
      };
      treeCells(left - pad, south - pad, right + pad, north + pad, (c) => {
        for (let i = c.n - 1; i >= 0; i--) { // stored south to north within a cell
          const r = c.r[i], X = ox + c.x[i] * k, Y = oy - c.y[i] * k, R = r * 1.05 * k, shape = TREE_SHAPES[c.shape[i]];
          outline(dark, shape, X, Y, R); dark.fill();
          for (const g of [mid, lit]) { g.globalCompositeOperation = 'destination-out'; outline(g, shape, X, Y, R); g.fill(); g.globalCompositeOperation = 'source-over'; }
          outline(mid, shape, X + ux * r * 0.13 * k, Y - uy * r * 0.13 * k, R * 0.88); mid.fill();
          outline(lit, TREE_SHAPES[(c.shape[i] + 7) % TREE_SHAPE_COUNT], X + ux * r * 0.38 * k, Y - uy * r * 0.38 * k, R * 0.4); lit.fill();
        }
      });
    }
    // Buildings stand above the trees.
    for (const g of [dark, mid, lit]) {
      g.globalCompositeOperation = 'destination-out';
      let batch = 0;
      g.beginPath();
      for (const b of query(BLOCK_GRID, left, south, right, north, found)) {
        traceRing(g, b.ring, 0, 0, k, ox, oy);
        if (++batch % BATCH === 0) { g.fill(); g.beginPath(); }
      }
      g.fill();
      g.globalCompositeOperation = 'source-over';
    }
  }

  // Sun flecks: a tile of random dots, repeated across the shade and cut out of it.
  let flecks = null;
  function fleckPattern(g) {
    if (flecks === null) {
      flecks = false;
      try {
        const size = FLECK_TILE_M * FLECK_PX_PER_M, tile = document.createElement('canvas');
        tile.width = tile.height = size;
        const t = tile.getContext('2d');
        for (let n = 0; n < 42; n++) {
          const x = Math.random() * size, y = Math.random() * size, r = (0.75 + Math.random() * 0.85) * FLECK_PX_PER_M;
          for (const dx of [-size, 0, size]) for (const dy of [-size, 0, size]) { t.beginPath(); t.arc(x + dx, y + dy, r, 0, 7); t.fill(); }
        }
        const pattern = g.createPattern(tile, 'repeat');
        if (pattern && pattern.setTransform) flecks = pattern;
      } catch { /* shade without flecks */ }
    }
    return flecks;
  }

  function drawTreeShade(azimuth, altitude) {
    const g = blank(treeShade);
    if (!TREES || altitude <= 0.3 || mask.zoom > TREE_TINT_ZOOM) return;
    const perMetre = 1 / Math.tan((altitude * Math.PI) / 180);
    const sx = -Math.sin((azimuth * Math.PI) / 180), sy = -Math.cos((azimuth * Math.PI) / 180);
    const [left, south, right, north] = maskBox(), [k, ox, oy] = maskTransform();
    // The crown hangs in the air, so its shade is the crown slid along the
    // ground: one thick round-ended stroke. Crowns of a similar size share a
    // stroke width, which keeps a cell to a handful of strokes.
    g.lineCap = 'round';
    g.strokeStyle = '#000000';
    treeCells(left - TREE_SHADE_M, south - TREE_SHADE_M, right + TREE_SHADE_M, north + TREE_SHADE_M, (c) => {
      for (let size = 0; size < TREE_SHADE_SIZES; size++) {
        let any = false;
        for (let i = 0; i < c.n; i++) {
          const r = c.r[i];
          if (Math.min(TREE_SHADE_SIZES - 1, Math.floor((r - 2) / 0.9)) !== size) continue;
          if (!any) { g.beginPath(); g.lineWidth = 2 * (2.45 + size * 0.9) * k; any = true; }
          const far = Math.min(clamp((r - 1.3) / 0.26, 4, 25) * perMetre, TREE_SHADE_M), near = far / 2;
          g.moveTo(ox + (c.x[i] + sx * near) * k, oy - (c.y[i] + sy * near) * k);
          g.lineTo(ox + (c.x[i] + sx * far) * k, oy - (c.y[i] + sy * far) * k);
        }
        if (any) g.stroke();
      }
    });
    // Flecks are only worth their cost where they can be seen.
    const pattern = mask.zoom <= TREE_FLECK_ZOOM ? fleckPattern(g) : null;
    if (pattern) {
      const s = k / FLECK_PX_PER_M;
      pattern.setTransform(new DOMMatrix([s, 0, 0, s, ox, oy]));
      g.globalCompositeOperation = 'destination-out';
      g.fillStyle = pattern;
      g.fillRect(0, 0, maskW(), maskH());
      g.globalCompositeOperation = 'source-over';
      g.fillStyle = '#000000';
    }
  }

  function traceRing(g, r, ex, ey, k, ox, oy) {
    g.moveTo(ox + (r[0] + ex) * k, oy - (r[1] + ey) * k);
    for (let q = 2; q < r.length; q += 2) g.lineTo(ox + (r[q] + ex) * k, oy - (r[q + 1] + ey) * k);
    g.closePath();
  }

  // Dots shrink as the map zooms out, so a dense area stays a scatter, not a blob.
  const dotScale = () => clamp(Math.sqrt(DEFAULT_ZOOM / zoom), 0.42, 1);
  function drawDots() {
    const [left, south, right, north] = viewBox(VB);
    const margin = 60 * zoom, s = dotScale();
    const near = query(BAR_GRID, left - margin, south - margin, right + margin, north + margin, found);
    const priced = zoom <= PRICE_ZOOM ? layoutMarks() : null;
    const draw = (b, sunny, isSelected) => {
      const m = priced && priced.get(b);
      if (m && m.pill) { drawPill(b, m, sunny, isSelected); return; }
      drawDot(b, isSelected ? Math.max(s, 0.8) : s, sunny, isSelected);
      if (m) drawTag(b, m, sunny);
    };
    // Sunny dots go on top, then the selected one.
    for (const b of near) if (b !== selected && !isSunny(b, slot)) draw(b, false, false);
    for (const b of near) if (b !== selected && isSunny(b, slot)) draw(b, true, false);
    if (selected) draw(selected, isSunny(selected, slot), true);
  }

  // Zoomed in, an open venue with a price for the chosen drink is marked by the
  // price itself, with a small clock in front while it is a happy hour price
  // and the glass after it in smaller type when it is not the glass offered
  // first (a bar with only a 0,4 l beer). A closed one stays a plain dot. Where
  // two markers would touch, both stay dots with the price on a tag beside
  // them, on whichever side is free. A tag with no free side is left out, so
  // a crowded corner shows plain dots until the map is zoomed in further.
  const PRICE_ZOOM = 1.3; // metres per CSS pixel
  const PILL_H = 19, PILL_PAD = 12, SELECTED_PILL_H = 24, SELECTED_PILL_PAD = 16;
  const TAG_H = 17, TAG_PAD = 10, TAG_GAP = 5, TAG_ARROW = 4;
  const DOT_BOX = 9, SELECTED_DOT_BOX = 12; // half a dot's box, with its outline
  const PRICE_FONT = '800 11px Nunito, system-ui', SELECTED_PRICE_FONT = '800 12.5px Nunito, system-ui', LABEL_FONT = '800 13px Nunito, system-ui';
  const CLOCK_ROOM = 12, SELECTED_CLOCK_ROOM = 14, TAG_CLOCK_ROOM = 11; // what the clock adds to a marker's width
  const GLASS_FONT = '800 10px Nunito, system-ui', SELECTED_GLASS_FONT = '800 11px Nunito, system-ui', GLASS_GAP = 3;
  // How wide a marker's words are, the price and any glass after it. Tags use the plain fonts.
  function markWidth(text, glass, on) {
    ctx.font = on ? SELECTED_PRICE_FONT : PRICE_FONT;
    const w = ctx.measureText(text).width;
    if (!glass) return w;
    ctx.font = on ? SELECTED_GLASS_FONT : GLASS_FONT;
    return w + GLASS_GAP + ctx.measureText(glass).width;
  }
  function drawMarkText(X, Y, text, glass, on) {
    const left = X - markWidth(text, glass, on) / 2;
    ctx.font = on ? SELECTED_PRICE_FONT : PRICE_FONT;
    ctx.fillStyle = '#FFFFFF';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.fillText(text, left, Y + 0.5);
    if (!glass) return;
    const w = ctx.measureText(text).width;
    ctx.font = on ? SELECTED_GLASS_FONT : GLASS_FONT;
    ctx.globalAlpha = 0.85;
    ctx.fillText(glass, left + w + GLASS_GAP, Y + 0.5);
    ctx.globalAlpha = 1;
  }
  const touches = (p, q) => Math.abs(p.X - q.X) < p.w + q.w && Math.abs(p.Y - q.Y) < p.h + q.h;
  let markLayout = new Map(), marksKey = '', pricesVersion = 0;
  function layoutMarks() {
    const key = `${zoom} ${pricesVersion} ${drink} ${selected ? selected.id : ''} ${doy} ${slot}`;
    if (key === marksKey) return markLayout;
    marksKey = key;
    const marks = markLayout = new Map();
    // Each venue's marker as a box in screen pixels from the map's origin: X and Y
    // are its centre, w and h half its size. The layout is the same wherever the map is panned.
    const boxes = [], mine = chosenDrink();
    for (const b of BARS) {
      const price = isOpen(b, slot) ? drinkPrice(b, mine, slot) : null, on = b === selected, X = b.x / zoom, Y = -b.y / zoom;
      const dot = on ? SELECTED_DOT_BOX : DOT_BOX;
      if (price === null) { boxes.push({ b, X, Y, w: dot, h: dot, dot, text: null }); continue; }
      const text = euros(price.cents), happy = price.happy, glass = price.glass;
      const width = markWidth(text, glass, on) + (on ? SELECTED_PILL_PAD : PILL_PAD) + (!happy ? 0 : on ? SELECTED_CLOCK_ROOM : CLOCK_ROOM);
      boxes.push({ b, X, Y, w: width / 2 + 1, h: (on ? SELECTED_PILL_H : PILL_H) / 2 + 1, dot, text, glass, on, happy });
    }
    // The selected venue's name sits above its marker and covers what is under it.
    if (selected) {
      ctx.font = LABEL_FONT;
      boxes.push({ X: selected.x / zoom, Y: -selected.y / zoom - 28, w: ctx.measureText(selected.n).width / 2 + 9, h: 13, text: null });
    }
    const taken = [], crowded = [];
    for (const p of boxes) {
      if (p.text === null) { taken.push(p); continue; }
      if (boxes.some((q) => q !== p && touches(p, q))) crowded.push(p);
      else { marks.set(p.b, { pill: true, text: p.text, glass: p.glass, happy: p.happy }); taken.push(p); }
    }
    for (const p of crowded) taken.push({ b: p.b, X: p.X, Y: p.Y, w: p.dot, h: p.dot });
    // The selected venue picks its side first. Its name sits above it, so its tag never does.
    crowded.sort((p, q) => !!q.on - !!p.on);
    for (const p of crowded) {
      const w = (markWidth(p.text, p.glass, false) + TAG_PAD + (p.happy ? TAG_CLOCK_ROOM : 0)) / 2, h = TAG_H / 2, reach = p.dot + TAG_GAP;
      const sides = [[reach + w, 0], [-reach - w, 0], [0, reach + h], [0, -reach - h]];
      for (const [dx, dy] of p.on ? sides.slice(0, 3) : sides) {
        const tag = { X: p.X + dx, Y: p.Y + dy, w: w + 1, h: h + 1 };
        if (taken.some((q) => q.b !== p.b && touches(tag, q))) continue;
        taken.push(tag);
        marks.set(p.b, { pill: false, text: p.text, glass: p.glass, happy: p.happy, dx, dy, w: 2 * w, h: 2 * h });
        break;
      }
    }
    return marks;
  }

  // A white clock face with its hands in the marker's colour: this price holds for a time.
  function drawClock(X, Y, r, colour) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(X, Y, r + 0.4, 0, 7);
    ctx.fillStyle = '#FFFFFF';
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(X, Y - r * 0.55);
    ctx.lineTo(X, Y);
    ctx.lineTo(X + r * 0.5, Y);
    ctx.lineWidth = 1.4;
    ctx.lineCap = ctx.lineJoin = 'round';
    ctx.strokeStyle = colour;
    ctx.stroke();
    ctx.restore();
  }
  function drawPill(b, m, sunny, isSelected) {
    const X = px(b.x), Y = py(b.y), pad = isSelected ? SELECTED_PILL_PAD : PILL_PAD, room = !m.happy ? 0 : isSelected ? SELECTED_CLOCK_ROOM : CLOCK_ROOM;
    const w = markWidth(m.text, m.glass, isSelected) + pad + room, h = isSelected ? SELECTED_PILL_H : PILL_H;
    const colour = sunny ? P.sun : P.dot;
    ctx.beginPath();
    ctx.roundRect(X - w / 2, Y - h / 2, w, h, h / 2);
    ctx.fillStyle = colour;
    ctx.fill();
    ctx.lineWidth = isSelected ? 3 : 2;
    ctx.strokeStyle = '#FFFFFF';
    ctx.stroke();
    if (m.happy) drawClock(X - w / 2 + pad / 2 + 3.5, Y, isSelected ? 4.6 : 4, colour);
    drawMarkText(X + room / 2, Y, m.text, m.glass, isSelected);
  }
  // A tag takes its dot's colour and points at it with a small arrow.
  function drawTag(b, m, sunny) {
    const X = px(b.x) + m.dx, Y = py(b.y) + m.dy, w = m.w / 2, h = m.h / 2;
    const sx = -Math.sign(m.dx), sy = -Math.sign(m.dy); // towards the dot
    const box = () => { ctx.beginPath(); ctx.roundRect(X - w, Y - h, m.w, m.h, 6); };
    // The arrow's base sits on the side facing the dot, well inside the box, so the two always overlap.
    const arrow = () => {
      const bx = X + sx * (w - 3), by = Y + sy * (h - 3);
      ctx.beginPath();
      ctx.moveTo(bx + sy * 5.5, by + sx * 5.5);
      ctx.lineTo(bx + sx * (TAG_ARROW + 3), by + sy * (TAG_ARROW + 3));
      ctx.lineTo(bx - sy * 5.5, by - sx * 5.5);
      ctx.closePath();
    };
    // Both outlines first, then both fills, each shape on its own. Filled as one
    // path, an arrow wound the other way from the box left a gap where they overlap.
    ctx.lineWidth = 3;
    ctx.lineJoin = 'round';
    ctx.strokeStyle = '#FFFFFF';
    box();
    ctx.stroke();
    arrow();
    ctx.stroke();
    ctx.fillStyle = sunny ? P.sun : P.dot;
    box();
    ctx.fill();
    arrow();
    ctx.fill();
    if (m.happy) drawClock(X - w + TAG_PAD / 2 + 3, Y, 3.6, sunny ? P.sun : P.dot);
    drawMarkText(X + (m.happy ? TAG_CLOCK_ROOM / 2 : 0), Y, m.text, m.glass, false);
  }

  function drawDot(b, s, sunny, isSelected = false) {
    const X = px(b.x), Y = py(b.y);
    ctx.beginPath();
    ctx.arc(X, Y, (isSelected ? 10 : sunny ? 8 : 6) * s, 0, 7);
    ctx.fillStyle = sunny ? P.sun : isOpen(b, slot) ? P.dot : '#FFFFFF';
    ctx.fill();
    ctx.lineWidth = Math.max((isSelected ? 3 : 2) * s, 1);
    ctx.strokeStyle = '#FFFFFF';
    ctx.stroke();
  }

  // Only while the selected dot is on the visible map, so it never points off screen.
  function drawLabel() {
    if (!selected) return;
    const dotX = px(selected.x), dotY = py(selected.y);
    if (dotX < -10 || dotX > W + 10 || dotY < -10 || dotY > top + 10) return;
    ctx.font = LABEL_FONT;
    const labelW = ctx.measureText(selected.n).width + 16;
    const labelX = clamp(dotX - labelW / 2, 6, W - labelW - 6);
    const labelY = dotY - 40 < 8 ? dotY + 16 : dotY - 40;
    ctx.fillStyle = P.ink;
    ctx.beginPath();
    ctx.roundRect(labelX, labelY, labelW, 24, 6);
    ctx.fill();
    ctx.fillStyle = P.sheet;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'center';
    ctx.fillText(selected.n, labelX + labelW / 2, labelY + 12.5);
  }

  // A row is the venue's name, the chosen drink's price and its strip of the
  // day. The strip says when the sun is there, so the row has no words for that:
  // only for what the strip cannot show.
  function rowHtml(b, i) {
    const note = !isOpen(b, slot) ? 'closed' : b.u ? 'hours unknown' : '';
    // On a phone the picked row opens up and lists every price itself; a wide window has the price card for that.
    const inList = i !== undefined, on = b === selected, open = on && !wide;
    const said = [open ? '' : rowPrice(b), note].filter(Boolean).join(' · ');
    const place = inList ? ` data-i="${i}" style="top:${rowTop(i)}px${open ? `;height:${ROW_H + picked().more}px` : ''}"` : '';
    return `<div class="row${on ? ' on' : ''}"${place}><div class="title"><span>${esc(b.n)}</span><em>${said}</em></div>${stripHtml(b, on)}${open ? picked().html : ''}</div>`;
  }

  // Rows below the picked one sit lower by the room it takes to open up.
  const rowTop = (i) => i * ROW_H + (!wide && selected && rowOf.has(selected) && i > rowOf.get(selected) ? picked().more : 0);

  // Only the rows in sight, plus a margin, exist; scrolling fills in the rest.
  const EMPTY = '<div class="empty">No terraces in view</div>';
  let drawnRows = [0, 0];
  function renderRows(force) {
    // The full page height, not the list's: the sheet can grow without a re-render.
    const first = Math.floor(list.scrollTop / ROW_H), last = Math.ceil((list.scrollTop + H) / ROW_H);
    if (!force && first >= drawnRows[0] && Math.min(last, order.length) <= drawnRows[1]) return;
    const a = Math.max(0, first - ROW_MARGIN), b = Math.min(order.length, last + ROW_MARGIN);
    drawnRows = [a, b];
    let html = '';
    for (let i = a; i < b; i++) html += rowHtml(order[i], i);
    rows.innerHTML = order.length ? html : EMPTY;
  }
  function renderList(scrollTo) {
    rows.style.height = `${rowTop(order.length)}px`;
    if (scrollTo !== undefined) list.scrollTop = scrollTo;
    renderRows(true);
    mini.innerHTML = selected ? rowHtml(selected) : EMPTY;
    sizeCard();
    syncCard();
  }

  function renderLabels() {
    let count = 0;
    for (const b of inView) if (isSunny(b, slot)) count++;
    countLabel.textContent = `${count} in the sun`;
    pill.textContent = picking ? shortDate(dateOf(doy)) : fmt(SLOTS[slot]);
    dateButton.textContent = picking ? 'Done' : `${longDate(dateOf(doy))} ▾`;
    dateButton.classList.toggle('done', picking);
    hrow.classList.toggle('picking', picking);
    todayButton.style.display = picking ? '' : 'none';
    todayButton.disabled = doy === TODAY;
    noForecastNote.hidden = picking || !forecast.size || isoDate(dateOf(doy)) <= TODAY_ISO || skyRow(dateOf(doy)).some((v) => v !== null);
    placeHandle();
  }

  function renderTrack() {
    track.classList.toggle('year', picking);
    track.innerHTML = picking
      ? `<canvas class="ribbon" width="${Math.round(track.clientWidth * dpr)}" height="${36 * dpr}"></canvas><div class="seasons"></div><div class="marks"></div>`
      : HOUR_LABELS;
    drawRibbon();
  }

  // The ribbon's colour is the season and its height is that date's peak sun.
  function drawRibbon() {
    if (!picking) return;
    const ribbon = $('.ribbon');
    if (!ribbon) return;
    const width = ribbon.width, height = ribbon.height, bandH = 30 * dpr, g = ribbon.getContext('2d');
    const halfCss = track.clientWidth / 2;
    g.clearRect(0, 0, width, height);
    for (let p = 0; p < width; p++) {
      const day = wrapFloat(lensCentre + lensDays((2 * (p + 0.5)) / width - 1));
      const h = (14 + (peakAt(day) / 53.3) * 16) * dpr;
      g.fillStyle = seasonColour(day);
      g.fillRect(p, bandH - h, 1, h);
    }
    const centre = Math.round(lensCentre);
    g.fillStyle = '#8A8296';
    for (let k = -16; k <= 16; k++) {
      const n = centre + k;
      const isMonday = dateOf(wrapDay(n)).getDay() === 1;
      g.fillRect(((1 + lensPos(n - lensCentre)) / 2) * width - 0.6 * dpr, bandH + dpr, 1.2 * dpr, (isMonday ? 5 : 2.5) * dpr);
    }

    const cuts = [-182, ...SEASON_START.map((c) => dayDiff(c, lensCentre)).filter((c) => c > -182 && c < 182).sort((a, b) => a - b), 182];
    let seasons = '';
    for (let k = 0; k < cuts.length - 1; k++) {
      const a = lensPos(cuts[k]), b = lensPos(cuts[k + 1]);
      if ((b - a) * halfCss < 62) continue;
      const q = seasonOf(wrapDay(lensCentre + (cuts[k] + cuts[k + 1]) / 2));
      seasons += `<span style="left:${((a + b) / 2 + 1) * 50}%">${SEASON_ICON[q]}${SEASON_NAME[q]}</span>`;
    }
    $('.seasons').innerHTML = seasons;

    const placed = [];
    let marks = '';
    const put = (days, text, w) => {
      const x = (lensPos(days) + 1) * halfCss;
      if (x < w / 2 || x > 2 * halfCss - w / 2 || placed.some(([px2, w2]) => Math.abs(px2 - x) < (w2 + w) / 2 + 6)) return;
      placed.push([x, w]);
      marks += `<span style="left:${(x / (2 * halfCss)) * 100}%">${text}</span>`;
    };
    [-7, 7].forEach((q) => put(q, shortDate(dateOf(wrapDay(centre + q))), 40));
    MONTHS.map((m, k) => [dayDiff(doyOf(new Date(YEAR, k, 1)), lensCentre), m])
      .sort((a, b) => Math.abs(a[0]) - Math.abs(b[0]))
      .forEach(([days, m]) => put(days, m, 24));
    $('.marks').innerHTML = marks;
  }

  // One animation loop eases colours, sheet, map and lens together.
  function frame() {
    raf = 0;
    let moving = false;
    const target = paletteAt(dateRow, slot);
    let delta = 0;
    colours.forEach((c, k) => c.forEach((x, q) => {
      const e = target[k][q] - x;
      delta += Math.abs(e);
      c[q] = x + e * (still ? 1 : 0.13);
    }));
    if (delta > 0.006) moving = true; else colours = target.map((c) => [...c]);
    applyColours();

    if (picking) {
      const e = dayDiff(rest, lensCentre);
      if (Math.abs(e) > 0.08) { lensCentre = wrapFloat(lensCentre + e * (still ? 1 : 0.2)); drawRibbon(); moving = true; }
      else if (lensCentre !== rest) { lensCentre = rest; drawRibbon(); }
    }

    const et = topTarget - top;
    if (Math.abs(et) > 0.5) { top += et * (still ? 1 : 0.25); moving = true; } else top = topTarget;
    shapeSheet();

    const ez = zoomTarget - zoom;
    if (Math.abs(ez) > 0.005) { zoom += ez * (still ? 1 : 0.25); moving = true; } else zoom = zoomTarget;

    cxTarget = clampCx(cxTarget);
    cyTarget = clampCy(cyTarget);
    const ex = cxTarget - cx, ey = cyTarget - cy;
    if (Math.abs(ex) + Math.abs(ey) > 1) { cx += ex * (still ? 1 : 0.22); cy += ey * (still ? 1 : 0.22); moving = true; } else { cx = cxTarget; cy = cyTarget; }

    drawMap();
    if (moving) raf = requestAnimationFrame(frame);
    watchView(moving);
  }
  const requestFrame = () => { if (!raf) raf = requestAnimationFrame(frame); };

  // The table follows the map once it comes to rest: after a pan, pinch, zoom
  // or sheet drag has finished and SETTLE_MS have passed with nothing moving.
  let settledView = '', lastView = '', settleTimer = 0;
  const touching = () => pointers.size > 0 || !!sheetGesture || !!pillGesture || !!barGesture;
  function watchView(moving) {
    const view = viewKey();
    if (moving || touching() || view !== lastView) { clearTimeout(settleTimer); settleTimer = 0; }
    lastView = view;
    if (moving || touching() || view === settledView || settleTimer) return;
    settleTimer = setTimeout(() => { settleTimer = 0; if (!touching()) viewSettled(); }, SETTLE_MS);
  }

  const barsInView = () => {
    const [left, south, right, north] = viewBox(wide ? H - TIMEBAR_ROOM : top);
    return query(BAR_GRID, wide ? left + LIST_ROOM * zoom : left, south, right, north);
  };
  function viewSettled() {
    settledView = lastView = viewKey();
    saveView();
    if (top < MIN_VIEW_PX) return; // the map is hidden: keep the last set
    const next = barsInView();
    const ranking = rank(next);
    inView = next;
    logAtRest('view', {
      layout: wide ? 'wide' : top > MAP_TOP - 1 ? 'map' : 'split', zoom: +zoom.toFixed(1), venues: next.length,
      x: Math.round((cx + DATA.origin[0]) / 100) * 100, y: Math.round((cy + DATA.origin[1]) / 100) * 100,
    }, 3000);
    renderLabels();
    if (ranking.length === order.length && ranking.every((b, i) => b === order[i])) { revealPending(); return; }
    // A selected row in sight stays where it is on screen; otherwise start from the top.
    const at = selected && rowOf.has(selected) ? rowOf.get(selected) * ROW_H - list.scrollTop : -1;
    setOrder(ranking);
    let scrollTo = 0;
    if (selected && rowOf.has(selected)) {
      if (at >= 0 && at < list.clientHeight) scrollTo = rowOf.get(selected) * ROW_H - at;
    } else {
      // Moved without re-centring, so the full-map card and label stay on screen.
      selected = order[0] ?? null;
    }
    renderList(scrollTo);
    revealPending();
    requestFrame();
  }
  // A dot tapped on the map scrolls the table to its row, once the row exists.
  let reveal = null;
  function revealPending() {
    if (!reveal || !rowOf.has(reveal)) return;
    list.scrollTop = rowOf.get(reveal) * ROW_H - 8;
    reveal = null;
    renderRows(false);
  }

  function setSlot(next) {
    next = clamp(next, 0, N - 1);
    if (next === slot) return;
    slot = next;
    renderLabels();
    renderList();
    requestFrame();
  }
  function setDay(next) {
    next = wrapDay(next);
    if (next === doy) return;
    doy = next;
    syncDate();
    setOrder(rank(inView));
    renderLabels();
    renderList();
    requestFrame();
  }
  // Rows only re-sort on release, so they don't jump under a dragging finger.
  function settle() {
    requestFrame(); // the trees catch up with the sun once the drag is over
    if (picking) { rest = doy; logAtRest('date', { date: isoDate(dateOf(doy)), ahead: dayDiff(doy, TODAY) }); return; }
    logAtRest('time', { time: fmt(SLOTS[slot]) });
    setOrder(rank(inView));
    renderList();
  }
  function selectBar(b, fromMap) {
    log('select', { venue: b.id, name: b.n, from: fromMap ? 'map' : 'list' });
    // The row that was open closes; a tapped row below it must not slide out from under the finger.
    const before = rowOf.has(b) ? rowTop(rowOf.get(b)) : 0;
    selected = b;
    cardShut = false;
    if (!fromMap && rowOf.has(b)) list.scrollTop += rowTop(rowOf.get(b)) - before;
    cxTarget = clampCx(b.x);
    cyTarget = clampCy(b.y);
    if (fromMap) reveal = b;
    renderList();
    revealPending();
    requestFrame();
  }
  function setPicking(on) {
    const wasFullMap = Math.abs(topTarget - MAP_TOP) < 1;
    picking = on;
    rest = lensCentre = doy;
    MAP_TOP = wide ? H : H - 12 - cardHeight();
    if (wasFullMap) topTarget = MAP_TOP;
    renderTrack();
    renderLabels();
    requestFrame();
  }

  // --- Sheet sizing ---------------------------------------------------------
  const clampTop = (v) => clamp(v, 0, MAP_TOP);
  const snapTop = (v) => (v < SNAP_PX ? 0 : v > MAP_TOP - SNAP_PX ? MAP_TOP : v);
  function resizeTo(gesture, dy) { moveSheet(gesture, clampTop(gesture.top + dy)); }
  function moveSheet(gesture, raw) {
    const snapped = snapTop(raw);
    const isSnapped = snapped !== raw;
    if (isSnapped && !gesture.snapped && navigator.vibrate) navigator.vibrate(8);
    gesture.snapped = isSnapped;
    topTarget = snapped;
    if (!isSnapped && Math.abs(top - raw) < 12) top = raw;
    requestFrame();
  }
  function cycleSize() {
    const stops = [0, MID, MAP_TOP];
    const k = stops.findIndex((q) => q > topTarget + 1);
    topTarget = stops[k < 0 ? 0 : k];
    requestFrame();
  }

  // --- Gestures -------------------------------------------------------------
  const timeFromTrack = (p) => setSlot(Math.floor(p * N));
  const valueFromTrack = (p) => (picking ? setDay(rest + Math.round(lensDays(2 * p - 1))) : timeFromTrack(p));
  const ratioIn = (el, e, pad) => {
    const r = el.getBoundingClientRect();
    return clamp((e.clientX - r.left - pad) / (r.width - 2 * pad), 0, 1);
  };

  // The whole table is one bottom sheet: sideways scrubs, up and down resizes
  // it, and once the table is full-screen the same drag scrolls the bars.
  let sheetGesture = null, suppressRowTap = false, coastFrame = 0;

  function coast(velocity) {
    let last = performance.now();
    const step = (now) => {
      const dt = now - last;
      last = now;
      list.scrollTop += velocity * dt;
      velocity *= Math.exp(-dt / 325);
      coastFrame = Math.abs(velocity) > 0.02 ? requestAnimationFrame(step) : 0;
    };
    coastFrame = requestAnimationFrame(step);
  }

  function dragVertically(g, step) {
    let scrolled = false;
    if (step < 0) {
      if (topTarget > 0) {
        g.pos = Math.max(0, g.pos + step);
        moveSheet(g, g.pos);
        if (topTarget === 0) g.pos = 0;
      } else if (g.inList) {
        list.scrollTop -= step;
        scrolled = true;
      }
      return scrolled;
    }
    let rest = step;
    if (g.inList && list.scrollTop > 0) {
      const used = Math.min(rest, list.scrollTop);
      list.scrollTop -= used;
      rest -= used;
      scrolled = true;
    }
    if (rest > 0) {
      g.pos = Math.min(MAP_TOP, g.pos + rest);
      moveSheet(g, g.pos);
    }
    return scrolled;
  }

  sheet.addEventListener('pointerdown', (e) => {
    if (!e.isPrimary || e.target.closest('button')) return;
    cancelAnimationFrame(coastFrame);
    suppressRowTap = false;
    sheetGesture = {
      id: e.pointerId, x: e.clientX, y: e.clientY, lastY: e.clientY, lastTime: e.timeStamp,
      axis: null, inList: !!e.target.closest('.wrap'), inTrack: !!e.target.closest('.track'),
      pos: topTarget, snapped: topTarget < 1 || topTarget > MAP_TOP - 1, velocity: 0, scrolling: false,
    };
  });
  sheet.addEventListener('pointermove', (e) => {
    const g = sheetGesture;
    if (!g || e.pointerId !== g.id) return;
    if (!g.axis) {
      const dx = e.clientX - g.x, dy = e.clientY - g.y;
      if (Math.hypot(dx, dy) <= 6) return;
      g.axis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
      suppressRowTap = true;
      sheet.setPointerCapture(e.pointerId);
    }
    if (g.axis === 'x') {
      if (g.inTrack) valueFromTrack(ratioIn(track, e, 0)); else timeFromTrack(ratioIn(wrap, e, 16));
      return;
    }
    const step = e.clientY - g.lastY;
    const dt = Math.max(e.timeStamp - g.lastTime, 1);
    if (wide) { if (g.inList) list.scrollTop -= step; g.scrolling = g.inList; } else g.scrolling = dragVertically(g, step);
    g.velocity = 0.7 * (-step / dt) + 0.3 * g.velocity;
    g.lastY = e.clientY;
    g.lastTime = e.timeStamp;
  });
  sheet.addEventListener('pointerup', (e) => {
    const g = sheetGesture;
    if (!g || e.pointerId !== g.id) return;
    sheetGesture = null;
    if (g.axis === 'x') settle();
    else if (g.axis === 'y' && g.scrolling && e.timeStamp - g.lastTime < 80) coast(g.velocity);
    else if (!g.axis && g.inTrack) { valueFromTrack(ratioIn(track, e, 0)); settle(); }
    requestFrame();
  });
  sheet.addEventListener('pointercancel', () => { sheetGesture = null; requestFrame(); });

  let pillGesture = null;
  pill.addEventListener('pointerdown', (e) => {
    pillGesture = { x: e.clientX, y: e.clientY, top, slot, axis: null, snapped: top < 1 || top > MAP_TOP - 1, u0: picking ? lensPos(dayDiff(doy, lensCentre)) : 0 };
    pill.setPointerCapture(e.pointerId);
  });
  pill.addEventListener('pointermove', (e) => {
    const g = pillGesture;
    if (!g) return;
    const dx = e.clientX - g.x, dy = e.clientY - g.y;
    if (!g.axis && Math.hypot(dx, dy) > 6) g.axis = wide || Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
    if (g.axis === 'y') { resizeTo(g, dy); return; }
    if (g.axis !== 'x') return;
    const inner = track.clientWidth;
    if (picking) setDay(rest + Math.round(lensDays(clamp(g.u0 + dx / (inner / 2), -1, 1))));
    else setSlot(g.slot + Math.round(dx / (inner / N)));
  });
  pill.addEventListener('pointerup', () => {
    if (pillGesture) { if (!pillGesture.axis) { if (!wide) cycleSize(); } else if (pillGesture.axis === 'x') settle(); }
    pillGesture = null;
    requestFrame();
  });
  pill.addEventListener('pointercancel', () => { pillGesture = null; requestFrame(); });
  pill.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      stepValue(e.key === 'ArrowLeft' ? -1 : 1);
    } else if (!wide && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
      e.preventDefault();
      const d = e.key === 'ArrowUp' ? -40 : 40;
      topTarget = snapTop(clampTop(topTarget < 1 && d > 0 ? SNAP_PX + d : topTarget > MAP_TOP - 1 && d < 0 ? MAP_TOP - SNAP_PX + d : topTarget + d));
      requestFrame();
    }
  });

  function stepValue(step) {
    if (picking) setDay(doy + step); else setSlot(slot + step);
    settle();
  }
  // On a wide window the arrow keys move the time from anywhere on the page.
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !drinkMenu.hidden) { openDrinks(false); return; }
    if (e.key === 'Escape' && !pricePanel.hidden) { if (changing()) cancelChanges(); else shutPrices(); return; }
    if (!wide || e.defaultPrevented || !board.hidden || changing() || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    stepValue(e.key === 'ArrowLeft' ? -1 : 1);
  });

  // The time bar's track: tap or drag along it.
  let barGesture = null;
  timebar.addEventListener('pointerdown', (e) => {
    if (!e.isPrimary || !e.target.closest('.track')) return;
    barGesture = { id: e.pointerId };
    timebar.setPointerCapture(e.pointerId);
    valueFromTrack(ratioIn(track, e, 0));
  });
  timebar.addEventListener('pointermove', (e) => { if (barGesture && e.pointerId === barGesture.id) valueFromTrack(ratioIn(track, e, 0)); });
  const endBarGesture = (e) => { if (!barGesture || e.pointerId !== barGesture.id) return; barGesture = null; settle(); };
  timebar.addEventListener('pointerup', endBarGesture);
  timebar.addEventListener('pointercancel', endBarGesture);

  dateButton.addEventListener('click', () => setPicking(!picking));
  statsButton.addEventListener('click', openBoard);
  board.querySelector('.board-close').addEventListener('click', () => { board.hidden = true; });
  todayButton.addEventListener('click', () => { setDay(TODAY); settle(); });

  list.addEventListener('click', (e) => {
    if (suppressRowTap) { suppressRowTap = false; return; }
    const row = e.target.closest('.row');
    if (!row || !order[row.dataset.i]) return;
    const bar = order[row.dataset.i];
    if (!e.target.closest('.edit')) { selectBar(bar, false); return; }
    showPrices(bar, !!e.target.closest('.ask'));
  });
  // The closed list's card has the same button for the venue it shows.
  mini.addEventListener('click', (e) => {
    if (!selected || !e.target.closest('.edit')) return;
    showPrices(selected, !!e.target.closest('.ask'));
  });
  list.addEventListener('scroll', () => renderRows(false), { passive: true });

  // Keeps the map point under (sx, sy) in place while the zoom changes.
  function zoomAround(sx, sy, next) {
    next = clamp(next, MIN_ZOOM, maxZoom);
    const mx = cx + (sx - viewCentreX()) * zoom, my = cy + (viewCentreY() - sy) * zoom;
    zoom = zoomTarget = next;
    cx = cxTarget = clampCx(mx - (sx - viewCentreX()) * next);
    cy = cyTarget = clampCy(my - (viewCentreY() - sy) * next);
    requestFrame();
  }

  const pointers = new Map();
  const canvasPoint = (e) => { const r = canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
  const pinchOf = () => {
    const [a, b] = [...pointers.values()];
    return { distance: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  };
  let panGesture = null, pinchGesture = null, lastTap = null;
  const startPan = (p, moved) => { panGesture = { x: p.x, y: p.y, cx, cy, moved }; };

  canvas.addEventListener('pointerdown', (e) => {
    canvas.setPointerCapture(e.pointerId);
    const p = canvasPoint(e);
    pointers.set(e.pointerId, p);
    if (pointers.size === 2) {
      pinchGesture = { ...pinchOf(), zoom };
      panGesture = null;
    } else if (pointers.size === 1) {
      startPan(p, false);
    }
  });
  canvas.addEventListener('pointermove', (e) => {
    if (!pointers.has(e.pointerId)) return;
    const p = canvasPoint(e);
    pointers.set(e.pointerId, p);
    if (pinchGesture && pointers.size >= 2) {
      const now = pinchOf();
      zoomAround(now.x, now.y, pinchGesture.zoom * (pinchGesture.distance / Math.max(now.distance, 1)));
      return;
    }
    const g = panGesture;
    if (!g) return;
    const dx = p.x - g.x, dy = p.y - g.y;
    if (Math.abs(dx) + Math.abs(dy) > 5) g.moved = true;
    if (g.moved) {
      cx = cxTarget = clampCx(g.cx - dx * zoom);
      cy = cyTarget = clampCy(g.cy + dy * zoom);
      requestFrame();
    }
  });
  const endPointer = (e) => {
    if (!pointers.has(e.pointerId)) return;
    const p = pointers.get(e.pointerId);
    pointers.delete(e.pointerId);
    requestFrame();
    if (pinchGesture) {
      if (pointers.size < 2) pinchGesture = null;
      if (pointers.size === 1) startPan([...pointers.values()][0], true);
      return;
    }
    const g = panGesture;
    panGesture = null;
    if (e.type !== 'pointerup' || !g || g.moved) return;
    const now = performance.now();
    if (lastTap && now - lastTap.time < 300 && Math.hypot(p.x - lastTap.x, p.y - lastTap.y) < 30) {
      lastTap = null;
      // Double tap steps closer, then back out once fully zoomed in.
      const next = zoomTarget <= MIN_ZOOM + 0.01 ? DEFAULT_ZOOM : Math.max(MIN_ZOOM, zoomTarget / 2);
      const mx = cx + (p.x - viewCentreX()) * zoom, my = cy + (viewCentreY() - p.y) * zoom;
      zoomTarget = next;
      cxTarget = mx - (p.x - viewCentreX()) * next;
      cyTarget = my - (viewCentreY() - p.y) * next;
      requestFrame();
      return;
    }
    lastTap = { time: now, x: p.x, y: p.y };
    let best = null, bestDist = 24 * 24;
    const mx = cx + (p.x - viewCentreX()) * zoom, my = cy + (viewCentreY() - p.y) * zoom, reach = 24 * zoom;
    for (const b of query(BAR_GRID, mx - reach, my - reach, mx + reach, my + reach)) {
      const q = (px(b.x) - p.x) ** 2 + (py(b.y) - p.y) ** 2;
      if (q < bestDist) { bestDist = q; best = b; }
    }
    if (!best && zoom <= PRICE_ZOOM) {
      for (const [b, m] of layoutMarks()) {
        if (!m.pill && Math.abs(px(b.x) + m.dx - p.x) < m.w / 2 + 4 && Math.abs(py(b.y) + m.dy - p.y) < m.h / 2 + 4) { best = b; break; }
      }
    }
    if (best) selectBar(best, true);
  };
  canvas.addEventListener('pointerup', endPointer);
  canvas.addEventListener('pointercancel', endPointer);
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    const p = canvasPoint(e);
    zoomAround(p.x, p.y, zoom * Math.exp(e.deltaY * 0.0015));
  }, { passive: false });

  // --- Leaderboard ----------------------------------------------------------
  // Hours a bar was open, out of the shade, and the sun was actually out.
  const RANGES = ['week', 'month', 'year'];
  let boardRange = 'month', boardTally = null, rangeDrag = null;

  const daysBetween = (a, b) => Math.round((Date.UTC(b.getFullYear(), b.getMonth(), b.getDate()) - Date.UTC(a.getFullYear(), a.getMonth(), a.getDate())) / 864e5);
  const fmtHours = (h) => `${h >= 100 ? Math.round(h).toLocaleString('en-US') : h >= 10 ? Math.round(h) : Math.round(h * 2) / 2}\u00a0h`;

  function hoursOn(bar, date, sample, sky) {
    const h = bar.h[(date.getDay() + 6) % 7];
    if (!h) return 0;
    let total = 0;
    SLOTS.forEach((minutes, j) => { if (h[0] <= minutes && minutes < h[1] && sample.s[bar.i][j] >= 0.5) total += 0.5 * sky[j]; });
    return total;
  }

  // Bars with unknown hours would score every sunny hour, open or not, so they sit out.
  const RANKABLE = BARS.filter((b) => !b.u);

  // Tallies end with the last day that has complete measurements.
  function tallyBoard() {
    let end = addDays(dateOf(TODAY), -1);
    for (let guard = 0; !MEASURED.has(isoDate(end)) && guard < 400; guard++) end = addDays(end, -1);
    if (!MEASURED.has(isoDate(end))) return null;
    const jan1 = new Date(end.getFullYear(), 0, 1);
    const spans = { week: [addDays(end, -6), 7, 1], month: [addDays(end, -29), 30, 1], year: [jan1, daysBetween(jan1, end) + 1, 7] };
    const scores = new Map(RANKABLE.map((b) => [b.id, {}]));
    for (const key of RANGES) {
      const [first, days, bin] = spans[key];
      for (const b of RANKABLE) scores.get(b.id)[key] = { total: 0, cells: new Array(Math.ceil(days / bin)).fill(0) };
      for (let i = 0; i < days; i++) {
        const date = addDays(first, i), sky = MEASURED.get(isoDate(date));
        if (!sky) continue;
        const sample = sampleFor(date);
        for (const b of RANKABLE) {
          const hours = hoursOn(b, date, sample, sky), score = scores.get(b.id)[key];
          score.total += hours;
          score.cells[Math.floor(i / bin)] += hours;
        }
      }
    }
    return { end, spans, scores };
  }

  const rangeLabel = (key, tally) => (key === 'week' ? '7 days' : key === 'month' ? '30 days' : String(tally.end.getFullYear()));
  const rangeLeft = (i) => 46 + (i * (rangeBox.clientWidth - 92)) / 2;

  function renderBoard() {
    boardTally = boardTally || tallyBoard();
    const tally = boardTally;
    if (!tally) { $('.board-sub').textContent = 'No sunshine data yet'; boardList.innerHTML = ''; return; }
    const first = tally.spans[boardRange][0];
    $('.board-sub').textContent = `Hours open, unshaded and sunny, ${shortDate(first)} to ${shortDate(tally.end)}`;
    rangePill.textContent = rangeLabel(boardRange, tally);
    rangePill.style.left = `${rangeLeft(RANGES.indexOf(boardRange))}px`;
    rangeStops.innerHTML = RANGES.map((key) => `<button data-range="${key}" class="${key === boardRange ? 'on' : ''}">${rangeLabel(key, tally)}</button>`).join('');
    const [axisStart, axisEnd] = app.querySelectorAll('.board-axis span');
    axisStart.textContent = shortDate(first);
    axisEnd.textContent = shortDate(tally.end);
    const rows = RANKABLE.map((b) => ({ name: b.n, ...tally.scores.get(b.id)[boardRange] })).filter((r) => r.total > 0)
      .sort((a, b) => b.total - a.total || byName(a.name, b.name));
    const peak = rows.reduce((m, r) => r.cells.reduce((m2, c) => Math.max(m2, c), m), 1e-6);
    const empty = RANKABLE.length - rows.length, unknown = BARS.length - RANKABLE.length;
    boardList.innerHTML = rows.map((r, i) => `<div class="board-row"><span class="rank${i < 3 ? ' lead' : ''}">${i + 1}</span><div><div class="title"><span>${esc(r.name)}</span><em>${fmtHours(r.total)}</em></div><div class="cells">${r.cells.map((c) => (c > 0 ? `<i style="opacity:${(0.3 + (0.7 * c) / peak).toFixed(2)}"></i>` : '<i class="none"></i>')).join('')}</div></div></div>`).join('')
      + `<div class="board-foot">${empty ? `${empty} ${empty === 1 ? 'terrace' : 'terraces'} had no open sun. ` : ''}${unknown ? `${unknown} left out because their opening hours are unknown. ` : ''}Sunshine measured at Kumpula by FMI.</div>`;
  }
  function openBoard() { board.hidden = false; renderBoard(); log('board', { range: boardRange }); }
  function setRange(key) {
    if (key !== boardRange) log('board', { range: key });
    boardRange = key;
    boardList.scrollTop = 0;
    renderBoard();
  }

  rangeStops.addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setRange(b.dataset.range); });
  rangePill.addEventListener('pointerdown', (e) => {
    rangeDrag = { x: e.clientX, left: parseFloat(rangePill.style.left) };
    rangePill.classList.add('dragging');
    rangePill.setPointerCapture(e.pointerId);
  });
  rangePill.addEventListener('pointermove', (e) => {
    if (rangeDrag) rangePill.style.left = `${clamp(rangeDrag.left + e.clientX - rangeDrag.x, rangeLeft(0), rangeLeft(2))}px`;
  });
  const endRangeDrag = () => {
    if (!rangeDrag) return;
    rangeDrag = null;
    rangePill.classList.remove('dragging');
    const at = parseFloat(rangePill.style.left);
    setRange(RANGES.reduce((best, key, i) => (Math.abs(rangeLeft(i) - at) < Math.abs(rangeLeft(RANGES.indexOf(best)) - at) ? key : best), boardRange));
  };
  rangePill.addEventListener('pointerup', endRangeDrag);
  rangePill.addEventListener('pointercancel', endRangeDrag);

  function weatherChanged() {
    skyCache.clear();
    boardTally = null;
    if (!sheetGesture && !pillGesture) setOrder(rank(inView));
    renderList();
    renderLabels();
    if (!board.hidden) renderBoard();
  }

  // --- Prices ---------------------------------------------------------------
  // Visitors report what a drink costs and when a venue's happy hour is, and
  // vouch for what still holds.
  // PRICES is { venue id: { item: [cents, vouches, confirmed (s since 1970)] } },
  // where a drink's happy hour price is an item of its own: the drink's key with HAPPY on the end.
  // HAPPY_HOURS is { venue id: [days, start, end, vouches, confirmed] }: the weekdays as
  // bits with Monday the lowest, and minutes from midnight. No days: the venue has none.
  // A drink comes in the glasses listed, smallest first, and each glass is an
  // item of its own. The glass under the drink's own key is the one a card
  // offers first and the one the map and the list compare. A glass `apart`
  // (the wine bottle) never stands in for the others. `ask` is how a bar
  // without prices asks for the drink's. `fi` and `also` are what finding a
  // drink by name looks through. The long drink is a tentacle: "lonkero" means one too.
  const ITEMS = [
    { key: 'beer', name: 'Beer', short: 'Beer', ask: 'a beer', hint: 'The cheapest one', fi: 'olut', also: 'kalja bisse lager ipa',
      glasses: [{ key: 'beer_33cl', glass: '0,33 l' }, { key: 'beer_40cl', glass: '0,4 l' }, { key: 'beer', glass: '0,5 l' }],
      icon: '<path d="M6 8h9v10a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2z"/><path d="M15 10.5h1.5a2 2 0 0 1 2 2v1.5a2 2 0 0 1-2 2H15"/><path d="M6 8a2.6 2.6 0 0 1 1.6-4.4 3.2 3.2 0 0 1 5.8 0A2.6 2.6 0 0 1 15 8"/>' },
    { key: 'long_drink', name: 'Long drink', short: 'Long drink', ask: 'a long drink', hint: 'The cheapest, tap or can', fi: 'lonkero', also: 'lonkku',
      glasses: [{ key: 'long_drink', glass: '0,33 l' }, { key: 'long_drink_40cl', glass: '0,4 l' }, { key: 'long_drink_50cl', glass: '0,5 l' }],
      icon: '<path d="M15.2 20.87 14.59 18.77 14.06 17.51 13.13 15.98 10.99 13.12 10.5 12.19 10.2 11.12 10.14 10.22 10.24 9.46 10.52 8.72 10.95 8.09 11.5 7.58 12.14 7.23 12.83 7.04 13.52 7.02 13.96 7.09 14.38 7.23 14.75 7.42 15.09 7.67 15.38 7.96 15.61 8.28 15.78 8.62 15.92 9.16 15.94 9.51 15.88 10.02 15.7 10.47 15.44 10.84 15.12 11.11 14.76 11.29 14.52 11.36 14.15 11.37A0.6 0.6 0 0 1 14 12.56L14.63 12.62 15.32 12.51 15.77 12.33 16.22 12.08 16.63 11.74 16.99 11.33 17.29 10.84 17.53 10.3 17.67 9.7 17.73 9.07 17.68 8.41 17.52 7.75 17.25 7.11 16.88 6.49 16.12 5.66 15.14 5 14.39 4.68 13.99 4.56 13.15 4.42 12.71 4.4 12.27 4.41 11.38 4.54 10.94 4.65 10.06 4.99 9.23 5.48 8.46 6.1 7.78 6.85 7.48 7.27 6.97 8.19 6.76 8.69 6.46 9.78 6.34 10.52 6.29 11.24 6.34 12.61 6.57 13.88 6.94 15.03 7.37 16.05 8.39 18.18 8.75 19.21 8.85 19.82 8.85 20.11 8.76 20.69 8.6 21.13z"/><circle cx="10.57" cy="18.39" r="0.35"/><circle cx="8.75" cy="14.18" r="0.35"/><circle cx="8.68" cy="9.27" r="0.35"/>' },
    { key: 'cider', name: 'Cider', short: 'Cider', ask: 'a cider', hint: 'The cheapest, tap or bottle', fi: 'siideri',
      glasses: [{ key: 'cider', glass: '0,33 l' }, { key: 'cider_40cl', glass: '0,4 l' }, { key: 'cider_50cl', glass: '0,5 l' }],
      icon: '<path d="M13.4 21H18l1-17h-9l.2 3.6"/><path d="M8.8 12c1.29-1.02 4.08-.61 4.08 2.45 0 2.51-1.63 5.44-2.99 5.44-.55 0-.68-.34-1.09-.34s-.54.34-1.09.34c-1.36 0-2.99-2.93-2.99-5.44 0-3.06 2.79-3.47 4.08-2.45z"/><path d="M8.8 12c0-1.36-.61-2.31-1.77-2.72"/>' },
    { key: 'wine', name: 'Wine', short: 'Wine', ask: 'a glass of wine', hint: 'The cheapest glass', fi: 'viini', also: 'punaviini valkoviini roseviini red white rose',
      glasses: [{ key: 'wine', glass: '12 cl' }, { key: 'wine_16cl', glass: '16 cl' }, { key: 'wine_24cl', glass: '24 cl' }, { key: 'wine_bottle', glass: 'bottle', hint: 'The cheapest bottle', apart: true }],
      icon: '<path d="M7.5 3h9c0 5.5-1.8 8.5-4.5 8.5S7.5 8.5 7.5 3z"/><path d="M12 11.5V20M8.5 20.5h7"/>' },
    { key: 'coffee', name: 'Coffee', short: 'Coffee', ask: 'a coffee', hint: 'A regular filter coffee', fi: 'kahvi', also: 'suodatinkahvi',
      icon: '<path d="M5 10h11v4a4 4 0 0 1-4 4H9a4 4 0 0 1-4-4z"/><path d="M16 11h1.2a2.4 2.4 0 0 1 0 4.8H16"/><path d="M8.5 4v2.5M12.5 4v2.5M4 21h13"/>' },
  ];
  // Drinks a card adds by name, in one measure or, for a beer, in a beer's
  // glasses. Each can be chosen for the map and the list like the five; the
  // first four are beers, which the drink menu sets apart from the rest.
  const MORE_DRINKS = [
    { key: 'guinness', name: 'Guinness', short: 'Guinness', ask: 'a Guinness', hint: 'On tap or in a bottle', fi: '', also: 'stout', glasses: [{ key: 'guinness_33cl', glass: '0,33 l' }, { key: 'guinness_40cl', glass: '0,4 l' }, { key: 'guinness', glass: '0,5 l' }] },
    { key: 'spaten', name: 'Spaten', short: 'Spaten', ask: 'a Spaten', hint: 'On tap or in a bottle', fi: '', also: 'munchen helles', glasses: [{ key: 'spaten_33cl', glass: '0,33 l' }, { key: 'spaten_40cl', glass: '0,4 l' }, { key: 'spaten', glass: '0,5 l' }] },
    { key: 'pilsner_urquell', name: 'Pilsner Urquell', short: 'Urquell', ask: 'a Pilsner Urquell', hint: 'On tap or in a bottle', fi: '', also: 'tankkiolut', glasses: [{ key: 'pilsner_urquell_33cl', glass: '0,33 l' }, { key: 'pilsner_urquell_40cl', glass: '0,4 l' }, { key: 'pilsner_urquell', glass: '0,5 l' }] },
    { key: 'paulaner', name: 'Paulaner', short: 'Paulaner', ask: 'a Paulaner', hint: 'On tap or in a bottle', fi: '', also: 'weissbier hefeweizen vehnaolut', glasses: [{ key: 'paulaner_33cl', glass: '0,33 l' }, { key: 'paulaner_40cl', glass: '0,4 l' }, { key: 'paulaner', glass: '0,5 l' }] },
    { key: 'na_beer', name: 'Non-alcoholic beer', short: 'Non-alc. beer', ask: 'a non-alcoholic beer', hint: 'The cheapest one', measure: '0,33 l', fi: 'alkoholiton olut', also: 'alcohol-free nolla 0%' },
    { key: 'seltzer', name: 'Hard seltzer', short: 'Seltzer', ask: 'a hard seltzer', hint: 'The cheapest one', measure: '0,33 l', fi: 'seltzeri', also: 'selzer white claw' },
    { key: 'gin_tonic', name: 'Gin tonic', short: 'Gin tonic', ask: 'a gin tonic', hint: 'With the cheapest gin', measure: '4 cl', fi: 'gintonic', also: 'gt g&t gin and tonic' },
    { key: 'spritz', name: 'Aperol spritz', short: 'Spritz', ask: 'an Aperol spritz', hint: 'The house one', measure: '', fi: 'spritz', also: 'aperol' },
    { key: 'sparkling_wine', name: 'Sparkling wine', short: 'Sparkling wine', ask: 'a glass of sparkling wine', hint: 'The cheapest glass', measure: '12 cl', fi: 'kuohuviini', also: 'kuohari skumppa samppanja champagne cava prosecco' },
    { key: 'shot', name: 'Shot', short: 'Shot', ask: 'a shot', hint: 'The cheapest one', measure: '4 cl', fi: 'shotti', also: 'snapsi paukku' },
    { key: 'soft_drink', name: 'Soft drink', short: 'Soft drink', ask: 'a soft drink', hint: 'A can or a bottle', measure: '0,33 l', fi: 'limsa', also: 'limu virvoitusjuoma cola kokis' },
  ];
  const ALL_DRINKS = [...ITEMS, ...MORE_DRINKS];
  // Every item a card can hold: its drink, and its glass when the drink comes in more than one.
  const PRICE_ITEMS = {};
  const fold = (text) => text.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/\s+/g, ' ').trim();
  for (const d of ALL_DRINKS) {
    const keys = (d.glasses || [d]).filter((g) => !g.apart).map((g) => g.key), at = keys.indexOf(d.key);
    for (const g of d.glasses || [d]) PRICE_ITEMS[g.key] = { drink: d, glass: g.glass || '', hint: g.hint || d.hint };
    // Where a drink's price is looked for: the glass offered first, then the nearest sizes.
    d.order = keys.map((key, n) => [key, Math.abs(n - at)]).sort((p, q) => p[1] - q[1]).map(([key]) => key);
    d.words = [d.name, d.fi, d.also || ''].map(fold);
  }
  const ALL_KEYS = Object.keys(PRICE_ITEMS);
  const HAPPY = '_hh';
  const BACKED_KEY = 'terracer-backed'; // what this browser reported or vouched for
  const DRINK_KEY = 'terracer-drink'; // the drink whose price the map and the list show
  const UNCONFIRMED_KEY = 'terracer-unconfirmed'; // changes this browser reported that have not replaced what everyone sees
  const CLOSED_KEY = 'terracer-closed'; // venues this browser said have closed for good
  const OLD_PRICE_DAYS = 120;
  const REPLY_WAIT_MS = 10e3;
  let PRICES = {}, HAPPY_HOURS = {}, priceBar = null, cardShut = false;
  // What is being changed on the card: the price being typed (`cell`, an item's
  // key), what has been typed so far ({ key: text }), and a happy hour being set (`plan`).
  let cell = null, typed = {}, plan = null, saving = null, savingTimer = 0, priceError = null, asking = false;
  // Adding a drink: whether the drinks to pick from are open, what is typed to
  // search them, the drinks added to the card, and the name this browser
  // suggested (folded), which the card thanks for. `cellHome` is the row a
  // price was opened in, which keeps its place when another glass is picked.
  // A drink not on the list is suggested with what it costs here if the
  // visitor knows (`suggestText`), and the box folds away once it is sent.
  let adding = false, findText = '', added = [], suggested = null, cellHome = null;
  let suggestText = '', suggestError = null, foldTimer = 0;
  const SUGGEST_THANKS_MS = 1200; // how long the thanks shows before the box folds
  const SUGGEST_CENTS = [50, 15000]; // what a suggested drink may cost, as the server takes it
  // A card opens with the five drinks. "Show more" brings out the drinks added
  // by name and the way to add one.
  let showAll = false;
  // backed and unconfirmed are keyed 'venue|item', or 'venue|hh' for the happy hour, whose
  // value is its days and hours as text. unconfirmed holds [what was reported, what showed then, when].
  // Until a change replaces what everyone sees, the browser that sent it shows it as if it had.
  let backed = {}, unconfirmed = {}, saidClosed = [], drink = 'beer', drinkNoteTimer = 0;
  try {
    backed = JSON.parse(localStorage.getItem(BACKED_KEY)) || {};
    unconfirmed = JSON.parse(localStorage.getItem(UNCONFIRMED_KEY)) || {};
    saidClosed = JSON.parse(localStorage.getItem(CLOSED_KEY)) || [];
    const kept = localStorage.getItem(DRINK_KEY);
    if (ALL_DRINKS.some((d) => d.key === kept)) drink = kept;
  } catch { /* storage off */ }
  const keep = () => {
    try {
      localStorage.setItem(BACKED_KEY, JSON.stringify(backed));
      localStorage.setItem(UNCONFIRMED_KEY, JSON.stringify(unconfirmed));
      localStorage.setItem(CLOSED_KEY, JSON.stringify(saidClosed));
    } catch { /* storage off */ }
  };

  const euros = (cents) => (cents / 100).toFixed(2).replace('.', ',');
  const priceAge = (seconds) => daysBetween(new Date(seconds * 1000), new Date());
  const ago = (days) => (days < 1 ? 'today' : days < 2 ? 'yesterday' : days < 14 ? `${days} days ago` : days < 63 ? `${Math.round(days / 7)} weeks ago` : `${Math.round(days / 30)} months ago`);
  const baseKey = (key) => (key.endsWith(HAPPY) ? key.slice(0, -HAPPY.length) : key);
  const itemOf = (key) => PRICE_ITEMS[baseKey(key)];
  const drinkOf = (key) => itemOf(key).drink;
  const priceName = (key) => { const it = itemOf(key); return `${it.drink.name}${it.glass ? ` ${it.glass}` : ''}${key.endsWith(HAPPY) ? ' at happy hour' : ''}`; };
  const chosenDrink = () => ALL_DRINKS.find((d) => d.key === drink);
  // A drink found by name that is not the chosen one: on a card it waits behind "Show more".
  const folded = (d) => MORE_DRINKS.includes(d) && d.key !== drink;

  // What this browser shows: its own change while that waits, otherwise what everyone sees.
  const hoursKey = (h) => `${h[0]} ${h[1]} ${h[2]}`;
  function seenPrice(venue, key) {
    const own = unconfirmed[`${venue}|${key}`], entry = (PRICES[venue] || {})[key];
    return own && entry && entry[0] === own[1] ? [own[0], 0, own[2] ?? entry[2]] : entry;
  }
  function seenHappy(venue) {
    const own = unconfirmed[`${venue}|hh`], entry = HAPPY_HOURS[venue];
    return own && entry && hoursKey(entry) === own[1] ? [...own[0].split(' ').map(Number), 0, own[2]] : entry;
  }
  // The happy hour on the chosen day, as [start, end], and whether it is on in a slot.
  const happyToday = (b) => { const h = seenHappy(b.id); return h && (h[0] >> weekday) & 1 ? [h[1], h[2]] : null; };
  const happyOn = (b, j) => { const h = happyToday(b); return !!h && isOpen(b, j) && h[0] <= SLOTS[j] && SLOTS[j] < h[1]; };
  // What a drink costs in a slot: the happy hour price while that is on, with the normal one it undercuts.
  function priceAt(b, key, j) {
    const normal = seenPrice(b.id, key), cut = happyOn(b, j) ? seenPrice(b.id, key + HAPPY) : null;
    if (cut) return { cents: cut[0], was: normal && normal[0] > cut[0] ? normal[0] : null, at: cut[2], happy: true };
    return normal ? { cents: normal[0], was: null, at: normal[2], happy: false } : null;
  }
  // A drink's price in a slot, in the glass offered first or failing that the
  // nearest one, with that glass named (`glass`) when it is not the first.
  // While a happy hour is on, the first glass in that order with a happy hour price wins.
  function drinkPrice(b, d, j) {
    const cut = happyOn(b, j) ? d.order.find((key) => seenPrice(b.id, key + HAPPY)) : undefined;
    for (const key of cut ? [cut] : d.order) {
      const p = priceAt(b, key, j);
      if (p) return { ...p, glass: key === d.key ? '' : itemOf(key).glass };
    }
    return null;
  }

  const DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const LONG_DAYS = ['Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays'];
  function daysText(mask) {
    if (mask === 127) return 'Every day';
    const on = DAY_NAMES.map((_, k) => (mask >> k) & 1);
    const first = on.indexOf(1), last = on.lastIndexOf(1), count = on.reduce((sum, v) => sum + v, 0);
    if (count === 1) return DAY_NAMES[first];
    return count === last - first + 1 ? `${DAY_NAMES[first]}–${DAY_NAMES[last]}` : DAY_NAMES.filter((_, k) => on[k]).join(', ');
  }
  const shortHour = (m) => (m % 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}` : `${m / 60}`);
  const spanText = (start, end) => `${shortHour(start)}–${shortHour(end)}`;

  // A row carries the chosen drink's price, or failing that the first of the
  // five with one, with its name. Another glass than the one offered first is named too.
  function rowPrice(b) {
    const mine = chosenDrink();
    let d = mine, p = drinkPrice(b, d, slot);
    if (!p) for (const it of ITEMS) { p = drinkPrice(b, it, slot); if (p) { d = it; break; } }
    if (!p) return '';
    const name = `${d === mine ? '' : `${d.name} `}${p.glass ? `${p.glass} ` : ''}`, was = p.was === null ? '' : `<s>${euros(p.was)}</s> `;
    return `${name}${was}<b${priceAge(p.at) > OLD_PRICE_DAYS ? ' class="old"' : ''}>${euros(p.cents)} €</b>`;
  }

  // On a phone the picked row opens up: a line under its happy hour's frame
  // says when that is, and the prices follow, one per drink by the same rule
  // as the row's: the chosen drink first when it is one found by name, then
  // the five. They take as many lines as the row's width asks for, up to
  // three, and "+2 more" says what did not fit. The button opens the card.
  const measure = document.createElement('canvas').getContext('2d');
  const MORE_FONT = '800 12.5px Nunito, system-ui', MORE_LINES = 3;
  const MORE_ROOM = 20 + 32 + 8 + 20; // the closed list's card and the row inset it, then the gap and the button's own padding
  let pickedKey = '', pickedInfo = null;
  // Words into at most `most` lines no wider than `room`; the last keeps what is left.
  function wrapWords(text, room, most) {
    const lines = [''];
    for (const word of text.split(' ')) {
      const line = lines[lines.length - 1], next = line ? `${line} ${word}` : word;
      if (line && measure.measureText(next).width > room && lines.length < most) lines.push(word);
      else lines[lines.length - 1] = next;
    }
    return lines;
  }
  function picked() {
    const key = `${selected.id} ${slot} ${doy} ${drink} ${pricesVersion} ${W}`;
    if (key === pickedKey) return pickedInfo;
    const b = selected, today = happyToday(b), mine = chosenDrink();
    // The line starts under the frame's left edge, and gives way to the left where it would not fit.
    const under = today
      ? `<div class="under"><i style="flex-basis:${clamp((today[0] - SLOTS[0]) / 30 / N, 0, 1) * 100}%"></i><b>${happyOn(b, slot) ? `Happy hour until ${fmt(today[1])}` : `Happy hour ${spanText(today[0], today[1])}`}</b></div>`
      : '';
    measure.font = MORE_FONT;
    const items = [];
    for (const d of MORE_DRINKS.includes(mine) ? [mine, ...ITEMS] : ITEMS) {
      const p = drinkPrice(b, d, slot);
      if (!p) continue;
      const label = `${d.short}${p.glass ? ` ${p.glass}` : ''}`, was = p.was === null ? '' : euros(p.was);
      items.push({ text: `${label} ${was && `${was} `}${euros(p.cents)}`, html: `${label} ${was && `<s>${was}</s> `}<b>${euros(p.cents)}</b>` });
    }
    let html, n;
    if (items.length) {
      const room = W - MORE_ROOM - measure.measureText('Show more').width, gap = measure.measureText(' · ').width;
      const width = (texts) => measure.measureText(texts.join(' · ')).width;
      const lines = [[]];
      let placed = 0;
      for (const it of items) {
        const line = lines[lines.length - 1];
        if (line.length && width([...line, it.text]) > room) {
          if (lines.length === MORE_LINES) break;
          lines.push([]);
        }
        lines[lines.length - 1].push(it.text);
        placed++;
      }
      // What did not fit is counted at the end of the last line, which gives up prices until the count fits.
      const last = lines[lines.length - 1];
      while (placed < items.length && last.length > 1 && width(last) + gap + measure.measureText(`+${items.length - placed} more`).width > room) { last.pop(); placed--; }
      const rows = [];
      let k = 0;
      for (const line of lines) rows.push(items.slice(k, k += line.length).map((it) => it.html).join(' · '));
      if (placed < items.length) rows[rows.length - 1] += ` · +${items.length - placed} more`;
      n = lines.length;
      html = `<div class="more"${n > 1 ? ` style="height:${ROW_LINE * n}px;line-height:${ROW_LINE}px"` : ''}><span>${rows.join('<br>')}</span><button class="edit">Show more</button></div>`;
    } else {
      // No price at all: ask for the chosen drink's, and the button goes straight to typing it.
      const room = W - MORE_ROOM - measure.measureText('Add price').width;
      const lines = wrapWords(`Know what ${mine.ask} costs here?`, room, 2);
      n = lines.length;
      html = `<div class="more ask"${n > 1 ? ` style="height:${ROW_LINE * n}px;line-height:${ROW_LINE}px"` : ''}><span>${lines.join('<br>')}</span><button class="edit">Add price</button></div>`;
    }
    pickedKey = key;
    pickedInfo = { html: under + html, more: (under ? ROW_CAPTION : 0) + (n > 1 ? 8 + ROW_LINE * n : ROW_MORE) };
    return pickedInfo;
  }

  // On a wide window the panel is a card at the right of the map that follows
  // the selected venue until it is closed. Picking a venue brings it back.
  const changing = () => cell !== null || plan !== null || Object.keys(typed).length > 0;
  function syncCard() {
    if (!wide) return;
    if (!selected || cardShut) { if (priceBar) closePrices(); return; }
    if (changing() || saving) return;
    if (priceBar !== selected) openPrices(selected, true); else renderPrices(); // the card says what holds at the chosen time
  }

  // A happy hour being set: days as bits, start and end in minutes (null until
  // picked), and whether the presets have given way to the day buttons and the slider.
  const DAY_SETS = [[31, 'Mon–Fri'], [127, 'Every day']];
  const HOUR_SETS = [[840, 1020], [900, 1080], [960, 1140]];
  const SLIDER_LO = SLOTS[0], SLIDER_HI = SLOTS[N - 1] + 30;
  const planReady = () => plan.days > 0 && plan.start !== null;
  function startPlan() {
    // From the happy hour shown. After this browser said there is none, from the one everyone still sees.
    const seen = seenHappy(priceBar.id), now = seen && seen[0] > 0 ? seen : HAPPY_HOURS[priceBar.id], has = !!now && now[0] > 0;
    plan = { days: has ? now[0] : 0, start: has ? now[1] : null, end: has ? now[2] : null };
    plan.fineDays = has && !DAY_SETS.some(([mask]) => mask === plan.days);
    plan.fineHours = has && !HOUR_SETS.some(([a, z]) => a === plan.start && z === plan.end);
  }
  function planHtml() {
    const days = plan.fineDays
      ? `<div class="chips days">${DAY_NAMES.map((d, k) => `<button data-day="${k}" class="${(plan.days >> k) & 1 ? 'on' : ''}" aria-pressed="${!!((plan.days >> k) & 1)}" aria-label="${LONG_DAYS[k]}">${d.slice(0, 2)}</button>`).join('')}</div>`
      : `<div class="chips">${DAY_SETS.map(([mask, text]) => `<button data-days="${mask}" class="${plan.days === mask ? 'on' : ''}" aria-pressed="${plan.days === mask}">${text}</button>`).join('')}<button data-act="other-days">Other days</button></div>`;
    const at = (m) => ((m - SLIDER_LO) / (SLIDER_HI - SLIDER_LO)) * 100;
    const knob = (k, text) => `<button class="knob" data-knob="${k}" role="slider" aria-label="${text}" aria-valuemin="${SLIDER_LO}" aria-valuemax="${SLIDER_HI}"></button>`;
    const hours = plan.fineHours
      ? `<div class="dayline"><div class="rail"></div><div class="span"></div>${knob(0, 'Starts')}${knob(1, 'Ends')}<div class="tag"></div></div>`
        + `<div class="hours">${[8, 12, 16, 20, 23].map((h) => `<span aria-hidden="true" data-label="${String(h).padStart(2, '0')}" style="left:${at(h * 60)}%"></span>`).join('')}</div>`
      : `<div class="chips">${HOUR_SETS.map(([a, z]) => `<button data-hours="${a} ${z}" class="${plan.start === a && plan.end === z ? 'on' : ''}" aria-pressed="${plan.start === a && plan.end === z}">${spanText(a, z)}</button>`).join('')}<button data-act="other-hours">Other</button></div>`;
    return days + hours;
  }
  function placeSlider() {
    const line = pricePanel.querySelector('.dayline');
    if (!line || !plan) return;
    const at = (m) => (m - SLIDER_LO) / (SLIDER_HI - SLIDER_LO);
    const knobs = line.querySelectorAll('.knob'), tag = line.querySelector('.tag'), width = line.clientWidth;
    line.querySelector('.span').style.cssText = `left:${at(plan.start) * 100}%;width:${(at(plan.end) - at(plan.start)) * 100}%`;
    [plan.start, plan.end].forEach((m, k) => {
      knobs[k].style.left = `${at(m) * 100}%`;
      knobs[k].setAttribute('aria-valuenow', m);
      knobs[k].setAttribute('aria-valuetext', fmt(m));
    });
    tag.textContent = `${fmt(plan.start)} – ${fmt(plan.end)}`;
    const half = tag.offsetWidth / 2;
    tag.style.left = `${clamp(((at(plan.start) + at(plan.end)) / 2) * width, half - 12, width - half + 12)}px`;
  }
  // Which knob a press or a key moves, and where to. The two stay half an hour apart.
  function moveKnob(which, minutes) {
    const m = Math.round(minutes / 30) * 30;
    if (which === 0) plan.start = clamp(m, SLIDER_LO, plan.end - 30); else plan.end = clamp(m, plan.start + 30, SLIDER_HI);
    placeSlider();
  }

  // The card: the happy hour first, then a price for every drink, with a second
  // column while the venue has a happy hour. A price is changed by tapping it,
  // and one button vouches for everything on the card.
  const stripHtml = (b, mark) => {
    const sky = skyRow(dateOf(doy));
    let html = '';
    for (let j = 0; j < N; j++) {
      if (!isOpen(b, j)) { html += '<i></i>'; continue; }
      const past = j < slot ? ' past' : '';
      if (!isSunny(b, j)) { html += `<i class="shade${past}"></i>`; continue; }
      const first = j === 0 || !isSunny(b, j - 1) ? ' first' : '';
      const last = j === N - 1 || !isSunny(b, j + 1) ? ' last' : '';
      html += `<i class="sun${first}${last}${past}" style="--f:${sky[j] ?? 1}"></i>`;
    }
    // A frame around the happy hour's hours, as far as they are on the strip.
    const today = happyToday(b);
    if (today) {
      const a = clamp((today[0] - SLOTS[0]) / 30, 0, N), z = clamp((today[1] - SLOTS[0]) / 30, 0, N);
      if (z > a) html += `<span class="frame" style="left:${(a / N) * 100}%;width:${((z - a) / N) * 100}%"></span>`;
    }
    // The picked venue's strip says when the sun it still has ends. Unknown
    // hours count as open all day, so a time would claim the bar is open then.
    const from = mark && !b.u ? (isSunny(b, slot) ? slot : nextSun(b, slot)) : -1;
    if (from >= 0) {
      const end = from + sunnyRun(b, from), time = fmt(SLOTS[end - 1] + 30);
      // Near the strip's end there is no room after the sun, so the time sits on its last stretch.
      html += end > N - 4 ? `<span class="ends tight" style="right:${((N - end) / N) * 100}%">${time}</span>` : `<span class="ends" style="left:${(end / N) * 100}%">${time}</span>`;
    }
    return `<div class="strip">${html}</div>`;
  };
  // A drink's rows on the card: one for each glass with a price, or being
  // typed, or else one for the glass offered first. A drink found by name has
  // a row once it has a price or was added, and only under "Show more" unless
  // it is being typed. The chosen drink is always on view, like the five.
  function rowKeys(d, two) {
    const extra = folded(d);
    const using = (key) => (two ? [key, key + HAPPY] : [key]).some((k) => (seenPrice(priceBar.id, k) && (!extra || showAll)) || typed[k] !== undefined || cell === k);
    const keys = (d.glasses || [d]).map((g) => g.key).filter(using);
    if (keys.length) return keys;
    return !extra || (showAll && added.includes(d.key)) ? [d.key] : [];
  }
  const cardTwo = () => { const h = seenHappy(priceBar.id); return (!!h && h[0] > 0) || !!plan; };
  // Under the price being typed, the sizes it can be for (glasses, and a bottle for wine), its own picked.
  const glassHtml = (d, key) => `<div class="glass-ask"><span>Size</span><div class="chips" role="group" aria-label="Size">${d.glasses.map((g) => `<button data-glass="${g.key}" class="${g.key === key ? 'on' : ''}" aria-pressed="${g.key === key}">${g.glass}</button>`).join('')}</div></div>`;
  const SEARCH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/></svg>';
  const CHEVRON = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg>';
  const PLUS = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M8 2.5v11M2.5 8h11"/></svg>';
  // The prices on view, with their happy hour prices while the card has a
  // column for them: what "Still right" vouches for and "Last checked" dates.
  const viewKeys = (two) => ALL_DRINKS.flatMap((d) => rowKeys(d, two)).flatMap((key) => (two ? [key, key + HAPPY] : [key]));
  // The drinks to pick from: with nothing typed, those not on the card yet;
  // otherwise every drink whose English or Finnish name starts a word with it.
  function foundDrinks() {
    const q = fold(findText);
    if (!q) return MORE_DRINKS.filter((d) => !rowKeys(d, cardTwo()).length);
    return ALL_DRINKS.filter((d) => d.words.some((w) => w.startsWith(q) || w.includes(` ${q}`)));
  }
  function foundHtml() {
    const hits = foundDrinks();
    if (hits.length) return `<div class="drink-chips">${hits.map((d) => `<button data-find="${d.key}">${d.name}</button>`).join('')}</div>`;
    if (!findText.trim()) return '';
    if (suggested === fold(findText)) return '<div class="nomatch"><span>Thanks for the tip</span></div>';
    const lead = suggestError ? `<div class="suggest-lead error">${esc(suggestError)}</div>`
      : '<div class="suggest-lead">Not on the list. Suggest it, and say what it costs here if you know.</div>';
    return `<div class="suggest">${lead}<div class="suggest-row"><span aria-hidden="true">Price here<br>(optional)</span>`
      + `<input inputmode="decimal" autocomplete="off" enterkeyhint="send" placeholder="0,00" aria-label="What it costs here in euros, if you know" value="${esc(suggestText).replace(/"/g, '&quot;')}">`
      + '<button data-act="suggest">Suggest it</button></div></div>';
  }
  // Under the prices, a button opens the drinks to add. Tapping one adds its
  // row and opens its price, so the usual drinks take no typing at all.
  const addHtml = () => (!adding ? `<button class="add-drink" data-act="add">${PLUS}Add a drink</button>`
    : `<div class="picker"><div class="picker-head"><span>Add a drink</span><button class="small" data-act="close-add">Close</button></div>`
      + `<div class="found-list">${foundHtml()}</div>`
      + `<label class="find">${SEARCH}<input type="text" enterkeyhint="search" autocomplete="off" spellcheck="false" placeholder="Search" aria-label="Search drinks by name" value="${esc(findText).replace(/"/g, '&quot;')}"></label></div>`);
  function renderPrices() {
    const b = priceBar, id = b.id, hours = seenHappy(id), has = !!hours && hours[0] > 0, two = has || !!plan;
    priceHead.textContent = b.n;
    let hint = 'Does this place have one?', body = '';
    if (plan) {
      hint = 'Pick the days and the hours';
      body = planHtml();
    } else if (has) {
      const today = happyToday(b), now = SLOTS[slot];
      hint = !today ? `Not on ${LONG_DAYS[weekday]}` : now < today[0] ? `Starts at ${fmt(today[0])}` : now < today[1] ? `On until ${fmt(today[1])}` : 'Over for the day';
      body = `<div class="sumrow"><div class="sum">${daysText(hours[0])} ${spanText(hours[1], hours[2])}</div><button class="small" data-act="change">Change</button></div>${today ? `<div class="hh-day">${stripHtml(b, false)}</div>` : ''}`;
    } else if (hours) {
      hint = 'None';
    }
    const no = !two && !!hours;
    const happy = `<div class="hh"><div class="price-what"><span>Happy hour</span><em>${hint}</em></div>`
      + `<div class="seg" role="group" aria-label="Does it have a happy hour?"><button data-act="yes" class="${two ? 'on' : ''}" aria-pressed="${two}">Yes</button><button data-act="no" class="${no ? 'on' : ''}" aria-pressed="${no}">No</button></div>${body}</div>`;
    const priceCell = (key) => {
      if (cell === key) return `<form class="cell-form"><input inputmode="decimal" autocomplete="off" enterkeyhint="done" placeholder="0,00" aria-label="${priceName(key)}, price in euros" value="${esc(typed[key] || '').replace(/"/g, '&quot;')}"></form>`;
      const entry = seenPrice(id, key), text = typed[key] ?? (entry ? euros(entry[0]) : '');
      if (!text) return `<button class="cell add" data-cell="${key}" aria-label="Add a price for ${priceName(key).toLowerCase()}">+</button>`;
      const look = typed[key] !== undefined ? ' typed' : priceAge(entry[2]) > OLD_PRICE_DAYS ? ' old' : '';
      return `<button class="cell${look}" data-cell="${key}" aria-label="${priceName(key)}, ${esc(text)} euros. Change">${esc(text)}</button>`;
    };
    let rows = '', extras = '';
    for (const d of ALL_DRINKS) {
      // The price being typed stays in the row it was opened in when another glass is picked.
      let keys = rowKeys(d, two);
      const open = cell === null ? null : baseKey(cell);
      if (open !== cellHome && keys.includes(open) && keys.includes(cellHome)) {
        keys = keys.filter((k) => k !== open);
        keys.splice(keys.indexOf(cellHome), 0, open);
      }
      for (const key of keys) {
        const glass = itemOf(key).glass || d.measure || '';
        const row = `<div class="name">${d.name}${glass ? ` <small>${glass}</small>` : ''}</div>${priceCell(key)}${two ? priceCell(key + HAPPY) : ''}`
          + (d.glasses && cell !== null && baseKey(cell) === key ? glassHtml(d, key) : '');
        if (folded(d)) extras += row; else rows += row;
      }
    }
    const grid = (body, head) => `<div class="grid${two ? '' : ' one'}${head ? '' : ' more-drinks'}">${head && two ? '<div></div><div class="th">Normal</div><div class="th">Happy hour</div>' : ''}${body}</div>`;
    const seen = viewKeys(two).map((key) => [key, seenPrice(id, key)]).filter(([, entry]) => entry);
    const under = priceError ? `<div class="price-error">${esc(priceError)}</div>`
      : cell ? `<div class="hint">${priceName(cell)}: ${itemOf(cell).hint.replace(/^./, (c) => c.toLowerCase())}</div>`
      : `<div class="hint">${seen.length ? 'Tap a price to change it.' : 'Tap + to add a price.'}</div>`;
    // "Show more" brings out the drinks added by name under the five, the hint under them, then the way to add one.
    // The toggle stays last, so "Show less" sits at the bottom of what it opened.
    const toggle = plan ? '' : `<button class="show-all" data-act="show-all" aria-expanded="${showAll}">${showAll ? 'Show less' : 'Show more'}${CHEVRON}</button>`;
    // Rebuilding the card keeps someone typing a drink's name, or its price, where they were.
    const active = document.activeElement;
    const typing = active && priceList.contains(active) ? (active.closest('.find') ? '.find input' : active.closest('.suggest-row') ? '.suggest-row input' : null) : null;
    priceList.innerHTML = happy + grid(rows, true) + (extras ? grid(extras, false) : '') + under + (showAll && !plan ? addHtml() : '') + toggle;
    if (typing) { const input = priceList.querySelector(typing); if (input) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); } }

    let foot = '';
    if (changing()) {
      foot = `<div class="check"><button data-act="cancel"${saving ? ' disabled' : ''}>Cancel</button><button class="main" data-act="save"${saving || (plan && !planReady()) ? ' disabled' : ''}>${saving ? 'Saving…' : plan ? 'Save happy hour' : 'Save'}</button></div>`;
    } else {
      // Everything on the card is checked with one button, which rests once this browser has backed it all.
      const times = seen.map(([, entry]) => entry[2]).concat(hours ? [hours[4]] : []);
      const mine = seen.every(([key, entry]) => entry !== (PRICES[id] || {})[key] || backed[`${id}|${key}`] === entry[0])
        && (!hours || hours !== HAPPY_HOURS[id] || backed[`${id}|hh`] === hoursKey(hours));
      if (times.length) foot = `<div class="check"><span>Last checked ${ago(priceAge(Math.max(...times)))}</span><button class="main" data-act="still"${mine || saving ? ' disabled' : ''}>${saving ? 'Saving…' : mine ? 'Saved' : 'Still right'}</button></div>`;
      foot += saidClosed.includes(id) ? `<div class="gone"><span>You said ${esc(b.n)} has closed for good</span><button class="small" data-act="reopen">Undo</button></div>`
        : asking ? `<div class="gone ask"><span>Has ${esc(b.n)} closed for good?</span><div><button class="main" data-act="closed">Yes, it is gone</button><button data-act="keep">Cancel</button></div></div>`
        : `<div class="gone"><span>Has ${esc(b.n)} closed for good?</span><button class="small" data-act="ask">Report</button></div>`;
    }
    priceFoot.innerHTML = foot;
    placeSlider();
  }
  // quiet: the card followed the selection, nobody asked for it. all: it opens with "Show more" open.
  function openPrices(b, quiet, all = false) {
    priceBar = b;
    cancelChanges(false);
    showAll = all;
    pricePanel.hidden = false;
    markCard();
    priceList.scrollTop = 0;
    renderPrices();
    if (!quiet) log('prices', { venue: b.id, name: b.n });
  }
  // The picked row's button: "Show more" opens the card with every price on
  // view, and "Add price" opens it ready to type the chosen drink's.
  function showPrices(b, ask) {
    openPrices(b, false, !ask);
    if (ask) openCell(drink);
  }
  function closePrices() {
    cancelChanges(false);
    pricePanel.hidden = true;
    priceBar = null;
    markCard();
  }
  // The time bar makes room for the card (#app.has-card in terracer.css).
  function markCard() {
    app.classList.toggle('has-card', wide && !pricePanel.hidden);
  }
  function shutPrices() {
    cardShut = wide;
    closePrices();
  }
  function cancelChanges(show = true) {
    clearTimeout(savingTimer);
    clearTimeout(foldTimer);
    cell = plan = saving = priceError = suggested = suggestError = null;
    typed = {};
    findText = suggestText = '';
    added = [];
    adding = false;
    asking = false;
    if (show) { renderPrices(); syncCard(); }
  }
  const focusCell = () => { const input = priceList.querySelector('.cell-form input'); if (input) { input.focus(); input.select(); } };
  // Leaving a price as it was, or empty, changes nothing. A drink added by
  // name and left without a price goes away again.
  function closeCell() {
    if (cell === null) return;
    const text = (typed[cell] || '').trim(), entry = seenPrice(priceBar.id, cell), d = drinkOf(cell);
    if (!text || (entry && text === euros(entry[0]))) delete typed[cell];
    cell = null;
    const keys = (d.glasses || [d]).flatMap((g) => [g.key, g.key + HAPPY]);
    if (added.includes(d.key) && !keys.some((k) => seenPrice(priceBar.id, k) || typed[k] !== undefined)) added = added.filter((k) => k !== d.key);
  }
  function openCell(key) {
    closeCell();
    const entry = seenPrice(priceBar.id, key);
    cell = key;
    cellHome = baseKey(key);
    typed[key] ??= entry ? euros(entry[0]) : '';
    priceError = null;
    asking = false;
    renderPrices();
    focusCell();
  }
  // Picking another glass while typing moves what was typed to that glass. A
  // price left as it was stays with its own glass, and the field shows the new
  // glass's price. A price typed for that glass before trades places with it, so neither is lost.
  function pickGlass(key) {
    const from = cell, to = from.endsWith(HAPPY) ? key + HAPPY : key;
    if (to === from) return;
    const id = priceBar.id;
    const change = (k) => { const text = (typed[k] || '').trim(), entry = seenPrice(id, k); return text && !(entry && text === euros(entry[0])) ? text : null; };
    const moving = change(from), there = change(to), own = seenPrice(id, to);
    delete typed[from];
    if (moving && there) typed[from] = there;
    typed[to] = moving ?? there ?? (own ? euros(own[0]) : '');
    cell = to;
    priceError = null;
    renderPrices();
    focusCell();
  }
  // A drink picked gets its row, with the price open for typing: for a drink
  // with glasses, the glass offered first unless only others have a row.
  function addDrink(key) {
    const d = PRICE_ITEMS[key].drink;
    closeCell();
    if (MORE_DRINKS.includes(d) && !added.includes(key)) added.push(key);
    adding = false;
    findText = '';
    suggested = null;
    const keys = rowKeys(d, cardTwo());
    openCell(keys.includes(d.key) ? d.key : keys[0]);
  }
  // A drink that is not on the list goes to the server by name, with what it
  // costs here if that was typed. Only a thank-you shows, and then the box
  // folds back into its button.
  function suggestDrink() {
    const name = Array.from(findText.replace(/\s+/g, ' ').trim()).slice(0, 60).join(''); // 60 characters, as the server counts them
    if (!name) return;
    const text = suggestText.trim(), found = priceList.querySelector('.found-list');
    let cents = null;
    if (text) {
      cents = Math.round(parseFloat(text.replace(',', '.').replace(/[^\d.]/g, '')) * 100);
      if (!(cents >= SUGGEST_CENTS[0] && cents <= SUGGEST_CENTS[1])) {
        suggestError = `Enter a price between ${euros(SUGGEST_CENTS[0])} and ${SUGGEST_CENTS[1] / 100} euros`;
        found.innerHTML = foundHtml();
        const input = found.querySelector('.suggest-row input');
        input.focus();
        input.select();
        return;
      }
    }
    toServer('terracer_suggest', cents === null ? { venue: priceBar.id, name } : { venue: priceBar.id, name, cents });
    if (priceList.contains(document.activeElement)) document.activeElement.blur(); // a phone's keyboard goes down
    suggested = fold(findText);
    suggestText = '';
    suggestError = null;
    found.innerHTML = foundHtml();
    clearTimeout(foldTimer);
    foldTimer = setTimeout(foldPicker, SUGGEST_THANKS_MS);
  }
  // The box shrinks to the size of the "Add a drink" button as it fades, and
  // the button takes its place. Nothing folds once the visitor has moved on.
  const ADD_DRINK_H = () => (wide ? 34 : 40); // .add-drink in terracer.css
  function foldPicker() {
    const picker = priceList.querySelector('.picker');
    if (!adding || !picker || suggested === null || suggested !== fold(findText)) return;
    const done = () => {
      adding = false;
      findText = '';
      suggested = null;
      renderPrices();
      const button = priceList.querySelector('.add-drink');
      if (button && !still) button.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 160, easing: 'ease-out' });
    };
    if (still) { done(); return; }
    picker.style.overflow = 'hidden';
    picker.animate([{ height: `${picker.offsetHeight}px`, opacity: 1 }, { height: `${ADD_DRINK_H()}px`, opacity: 0 }],
      { duration: 280, easing: 'cubic-bezier(.4, 0, .2, 1)', fill: 'forwards' }).finished.then(done, () => {});
  }
  function send(message) {
    saving = message;
    priceError = null;
    clearTimeout(savingTimer);
    savingTimer = setTimeout(() => {
      if (saving !== message) return;
      saving = null;
      priceError = 'No answer from the server, try again';
      if (priceBar) renderPrices();
    }, REPLY_WAIT_MS);
    toServer('terracer_report', message);
    renderPrices();
  }
  // Sends every price typed, and the happy hour being set, in one go.
  function saveChanges() {
    closeCell();
    const id = priceBar.id, prices = {};
    for (const [key, text] of Object.entries(typed)) {
      const value = parseFloat(text.replace(',', '.').replace(/[^\d.]/g, ''));
      if (!Number.isFinite(value) || value <= 0) {
        cell = key;
        priceError = 'Enter a price like 7,50';
        renderPrices();
        focusCell();
        return;
      }
      // What already shows here needs no sending: that includes a change this browser made before.
      const cents = Math.round(value * 100), entry = seenPrice(id, key);
      if (!entry || entry[0] !== cents) prices[key] = cents;
    }
    const now = seenHappy(id);
    const happy = plan && planReady() && !(now && hoursKey(now) === hoursKey([plan.days, plan.start, plan.end])) ? [plan.days, plan.start, plan.end] : null;
    if (!happy && !Object.keys(prices).length) { cancelChanges(); return; }
    send(happy ? { venue: id, prices, happy } : { venue: id, prices });
  }
  // Saying the venue has no happy hour is a report of its own, sent at once.
  function sayNoHappyHour() {
    const now = seenHappy(priceBar.id);
    cancelChanges(false);
    if (now && now[0] === 0) { renderPrices(); return; }
    send({ venue: priceBar.id, prices: {}, happy: [0, 0, 0] });
  }
  // Vouches for what everyone sees on the card, as far as it is on view. This
  // browser's own waiting changes are not part of that.
  function vouchForAll() {
    const id = priceBar.id, hours = HAPPY_HOURS[id], shown = seenHappy(id), prices = {};
    for (const key of viewKeys(!!shown && shown[0] > 0)) {
      const entry = (PRICES[id] || {})[key];
      if (entry && seenPrice(id, key) === entry) prices[key] = entry[0];
    }
    send(hours && shown === hours ? { venue: id, prices, happy: hours.slice(0, 3), vouch: true } : { venue: id, prices, vouch: true });
  }
  function sayClosed(closed) {
    const id = priceBar.id;
    saidClosed = saidClosed.filter((venue) => venue !== id);
    if (closed) saidClosed.push(id);
    asking = false;
    keep();
    toServer('terracer_closed', { venue: id, closed });
    renderPrices();
  }

  pricePanel.querySelector('.board-close').addEventListener('click', shutPrices);
  pricePanel.addEventListener('click', (e) => {
    const button = e.target.closest('button');
    if (!button || button.disabled || !priceBar || !pricePanel.contains(button)) return;
    const d = button.dataset;
    if (d.cell) { openCell(d.cell); return; }
    if (d.glass) { pickGlass(d.glass); return; }
    if (d.find) { addDrink(d.find); return; }
    if (d.act === 'suggest') { suggestDrink(); return; }
    if (d.act === 'show-all') { closeCell(); showAll = !showAll; adding = false; renderPrices(); return; }
    if (d.act === 'add' || d.act === 'close-add') {
      closeCell();
      clearTimeout(foldTimer);
      adding = d.act === 'add';
      findText = suggestText = '';
      suggested = suggestError = null;
      renderPrices();
      const picker = priceList.querySelector('.picker');
      if (picker) picker.scrollIntoView({ block: 'nearest' }); // it opens at the foot of the card
      return;
    }
    if (d.days) plan.days = +d.days;
    else if (d.day) plan.days ^= 1 << +d.day;
    else if (d.hours) [plan.start, plan.end] = d.hours.split(' ').map(Number);
    else if (d.act === 'other-days') plan.fineDays = true;
    else if (d.act === 'other-hours') { plan.fineHours = true; if (plan.start === null) [plan.start, plan.end] = HOUR_SETS[1]; }
    else if (d.act === 'yes' || d.act === 'change') {
      const hours = seenHappy(priceBar.id);
      if (plan || (d.act === 'yes' && hours && hours[0] > 0)) return;
      closeCell();
      startPlan();
      asking = false;
    }
    else if (d.act === 'no') { sayNoHappyHour(); return; }
    else if (d.act === 'save') { saveChanges(); return; }
    else if (d.act === 'cancel') { cancelChanges(); return; }
    else if (d.act === 'still') { vouchForAll(); return; }
    else if (d.act === 'ask') asking = true;
    else if (d.act === 'keep') asking = false;
    else if (d.act === 'closed' || d.act === 'reopen') { sayClosed(d.act === 'closed'); return; }
    else return;
    priceError = null;
    renderPrices();
  });
  priceList.addEventListener('input', (e) => {
    if (e.target.closest('.find')) {
      findText = e.target.value;
      const found = priceList.querySelector('.found-list');
      found.innerHTML = foundHtml();
      found.scrollIntoView({ block: 'nearest' }); // what turns up can be below the card's fold
    } else if (e.target.closest('.suggest-row')) {
      suggestText = e.target.value;
      if (suggestError) {
        suggestError = null;
        const lead = priceList.querySelector('.suggest-lead');
        lead.className = 'suggest-lead';
        lead.textContent = 'Not on the list. Suggest it, and say what it costs here if you know.';
      }
    } else if (cell !== null) typed[cell] = e.target.value;
  });
  // A glass picked while typing leaves the field, and a phone's keyboard, where they are.
  priceList.addEventListener('mousedown', (e) => { if (e.target.closest('[data-glass]')) e.preventDefault(); });
  // Enter in the search adds the first drink found, and in a suggested drink's price sends it.
  priceList.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    if (e.target.closest('.suggest-row')) { e.preventDefault(); suggestDrink(); return; }
    if (!e.target.closest('.find')) return;
    e.preventDefault();
    const hits = foundDrinks();
    if (findText.trim() && hits.length) addDrink(hits[0].key);
  });
  priceList.addEventListener('submit', (e) => { e.preventDefault(); saveChanges(); });

  // The slider for other hours: press or drag along it, or use the arrow keys on a knob.
  let knobGesture = null;
  const minutesAt = (line, e) => { const r = line.getBoundingClientRect(); return SLIDER_LO + clamp((e.clientX - r.left) / r.width, 0, 1) * (SLIDER_HI - SLIDER_LO); };
  priceList.addEventListener('pointerdown', (e) => {
    const line = e.target.closest('.dayline');
    if (!line || !e.isPrimary || !plan) return;
    const m = minutesAt(line, e);
    knobGesture = { id: e.pointerId, line, which: m <= plan.start ? 0 : m >= plan.end ? 1 : m - plan.start < plan.end - m ? 0 : 1 };
    line.setPointerCapture(e.pointerId);
    moveKnob(knobGesture.which, m);
  });
  priceList.addEventListener('pointermove', (e) => { if (knobGesture && e.pointerId === knobGesture.id) moveKnob(knobGesture.which, minutesAt(knobGesture.line, e)); });
  const endKnobGesture = (e) => { if (knobGesture && e.pointerId === knobGesture.id) knobGesture = null; };
  priceList.addEventListener('pointerup', endKnobGesture);
  priceList.addEventListener('pointercancel', endKnobGesture);
  priceList.addEventListener('keydown', (e) => {
    const knob = e.target.closest('.knob');
    if (!knob || !plan || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    e.preventDefault();
    const which = +knob.dataset.knob;
    moveKnob(which, (which ? plan.end : plan.start) + (e.key === 'ArrowLeft' ? -30 : 30));
  });

  const pricesChanged = () => { pricesVersion++; renderList(); requestFrame(); };
  fromServer('terracer-prices', (all) => {
    PRICES = all.prices || {};
    HAPPY_HOURS = all.happy || {};
    pricesChanged();
    if (priceBar && !changing() && !saving) renderPrices();
  });
  // The answer to what a card sent: what shows after it, which changes wait for
  // a second visitor (`waiting`, `happy_waiting`), and what was not saved and why (`errors`).
  fromServer('terracer-report', ({ venue, prices = {}, waiting = {}, errors = {}, happy, happy_waiting: happyWaits }) => {
    const sent = saving && saving.venue === venue ? saving : null, now = Math.floor(Date.now() / 1000);
    const known = PRICES[venue] = PRICES[venue] || {};
    for (const [key, entry] of Object.entries(prices)) {
      if (entry) known[key] = entry;
      const at = `${venue}|${key}`, asked = sent && sent.prices[key];
      if (!entry || !asked || errors[key] || errors.all) continue;
      if (key in waiting) unconfirmed[at] = [asked, entry[0], now];
      else if (entry[0] === asked) { backed[at] = asked; delete unconfirmed[at]; }
    }
    if (happy) {
      HAPPY_HOURS[venue] = happy;
      const at = `${venue}|hh`, asked = sent && sent.happy && hoursKey(sent.happy);
      if (asked && !errors.happy && !errors.all) {
        if (happyWaits) unconfirmed[at] = [asked, hoursKey(happy), now];
        else if (hoursKey(happy) === asked) { backed[at] = asked; delete unconfirmed[at]; }
      }
    }
    keep();
    if (sent) {
      clearTimeout(savingTimer);
      saving = null;
      const failed = Object.keys(errors);
      if (failed.length) {
        // What was saved is done with. What was not stays as typed, the first of it open.
        priceError = errors[failed[0]];
        for (const key of Object.keys(typed)) if (!(key in errors) && !errors.all) delete typed[key];
        if (!errors.happy && !errors.all) plan = null;
        cell = failed.find((key) => key in typed) ?? null;
      } else {
        cell = plan = null;
        typed = {};
      }
    }
    pricesChanged();
    if (priceBar) { renderPrices(); focusCell(); }
  });

  // --- The drink whose price shows ---------------------------------------------
  // A round button with the drink's icon. A phone unfolds it into a row of the
  // five drinks' icons and names the one picked for a moment, since icons
  // carry no names; a sixth button lists the drinks found by name, the four
  // beers first. A wide window opens a menu with the five and their names,
  // then the rest under a line. A drink without an icon is named on the button itself.
  const drinkIcon = (it) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${it.icon}</svg>`;
  const TICK = '<svg class="tick" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3.2 3.2L13 4.8"/></svg>';
  const DOTS = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5.5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="18.5" cy="12" r="1.6"/></svg>';
  const BEERS = 4; // the first of MORE_DRINKS are beers by brand
  const DRINK_NOTE_MS = 1800;
  let namesOpen = false;
  function renderDrinks() {
    const now = chosenDrink(), named = MORE_DRINKS.includes(now);
    drinkButton.innerHTML = named ? `<span>${now.short}</span>` : drinkIcon(now);
    drinkButton.classList.toggle('named', named);
    drinkButton.setAttribute('aria-label', `Price to show, now ${now.name}`);
    const choice = (d) => `<button class="${d.key === drink ? 'on' : ''}${d.icon ? '' : ' by-name'}" data-drink="${d.key}" aria-label="${d.name}" aria-pressed="${d.key === drink}">${d.icon ? drinkIcon(d) : ''}<span>${d.name}</span>${d.key === drink ? TICK : ''}</button>`;
    drinkMenu.innerHTML = '<div class="drink-title">Price to show</div>' + ITEMS.map(choice).join('')
      + `<button class="drink-more${named ? ' on' : ''}" data-act="names" aria-label="More drinks" aria-expanded="${namesOpen}">${DOTS}</button>`
      + `<div class="drink-names${namesOpen ? ' open' : ''}">${MORE_DRINKS.slice(0, BEERS).map(choice).join('')}<hr>${MORE_DRINKS.slice(BEERS).map(choice).join('')}</div>`;
  }
  function openDrinks(open) {
    drinkMenu.hidden = !open;
    drinks.classList.toggle('open', open);
    drinkButton.setAttribute('aria-expanded', open);
    if (open) drinkNote.hidden = true;
    // The names start folded on a phone, unless the drink shown is one of them.
    namesOpen = open && MORE_DRINKS.includes(chosenDrink());
    renderDrinks();
  }
  function setDrink(key) {
    openDrinks(false);
    if (key !== drink) {
      drink = key;
      try { localStorage.setItem(DRINK_KEY, key); } catch { /* storage off */ }
      log('drink', { item: key });
      renderDrinks();
      renderList();
      requestFrame();
      if (priceBar && !changing() && !saving) renderPrices(); // the chosen drink has a row on the card
    }
    // The button names a drink found by name itself; an icon needs the note.
    if (wide || MORE_DRINKS.includes(chosenDrink())) { drinkNote.hidden = true; return; }
    drinkNote.textContent = chosenDrink().name;
    drinkNote.hidden = false;
    clearTimeout(drinkNoteTimer);
    drinkNoteTimer = setTimeout(() => { drinkNote.hidden = true; }, DRINK_NOTE_MS);
  }
  drinkButton.addEventListener('click', () => openDrinks(drinkMenu.hidden));
  drinkMenu.addEventListener('click', (e) => {
    if (e.target.closest('[data-act="names"]')) {
      namesOpen = !namesOpen;
      renderDrinks();
      return;
    }
    const button = e.target.closest('[data-drink]');
    if (button) setDrink(button.dataset.drink);
  });
  // A press anywhere else puts the choices away.
  document.addEventListener('pointerdown', (e) => { if (!drinkMenu.hidden && !drinks.contains(e.target)) openDrinks(false); }, true);
  renderDrinks();

  // --- Where the phone is ---------------------------------------------------
  // GPS gives WGS84 degrees; the map is EPSG:3879 (ETRS-GK25FIN: transverse
  // Mercator on GRS80, central meridian 25°E, false easting 25 500 000 m),
  // projected here with Krüger's series, which is good to a millimetre.
  const toMap = (lat, lon) => {
    const f = 1 / 298.257222101, n = f / (2 - f), e = Math.sqrt(f * (2 - f));
    const A = (6378137 / (1 + n)) * (1 + n * n / 4 + n ** 4 / 64);
    const alpha = [n / 2 - (2 / 3) * n * n + (5 / 16) * n ** 3, (13 / 48) * n * n - (3 / 5) * n ** 3, (61 / 240) * n ** 3];
    const phi = lat * Math.PI / 180, dl = (lon - 25) * Math.PI / 180, sin = Math.sin(phi);
    const t = Math.sinh(Math.atanh(sin) - e * Math.atanh(e * sin));
    const xi = Math.atan2(t, Math.cos(dl)), eta = Math.atanh(Math.sin(dl) / Math.sqrt(1 + t * t));
    let x = eta, y = xi;
    alpha.forEach((a, k) => { const j = 2 * (k + 1); x += a * Math.cos(j * xi) * Math.sinh(j * eta); y += a * Math.sin(j * xi) * Math.cosh(j * eta); });
    return [25500000 + A * x - DATA.origin[0], A * y - DATA.origin[1]];
  };
  const onMap = (x, y) => x >= X0 && x <= X1 && y >= Y0 && y <= Y1;

  // `here` is the last fix inside the map, or null. The view moves to it on the
  // first fix after a tap on the button, or after opening with location already allowed.
  // A wide window has no button and shows no position: a desktop does not walk around.
  let here = null, fix = null, watchId = null, panToNext = false, noteTimer = 0;
  function showNote(text) {
    locateNote.textContent = text;
    locateNote.hidden = false;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => { locateNote.hidden = true; }, 3500);
  }
  function panToFix() {
    if (!fix.inside) { showNote('You are outside the map'); return; }
    cxTarget = fix.x;
    cyTarget = fix.y;
    if (zoomTarget > DEFAULT_ZOOM) zoomTarget = DEFAULT_ZOOM;
  }
  function gotPosition(position) {
    const { latitude, longitude, accuracy } = position.coords;
    const [x, y] = toMap(latitude, longitude);
    fix = { x, y, r: accuracy, inside: onMap(x, y) };
    here = fix.inside ? fix : null;
    locateButton.classList.toggle('on', fix.inside);
    if (panToNext) { panToNext = false; panToFix(); log('locate', { result: fix.inside ? 'shown' : 'outside' }); }
    requestFrame();
  }
  function lostPosition(error) {
    if (panToNext) log('locate', { result: error.code === error.PERMISSION_DENIED ? 'denied' : 'failed' });
    if (error.code === error.PERMISSION_DENIED) {
      stopWatching();
      here = fix = null;
      locateButton.classList.remove('on');
      if (panToNext) showNote('Location is turned off for this page');
    } else if (panToNext) {
      showNote('Could not find your location');
    }
    panToNext = false;
    requestFrame();
  }
  function startWatching() {
    if (watchId === null) watchId = navigator.geolocation.watchPosition(gotPosition, lostPosition, { enableHighAccuracy: true, maximumAge: 10e3, timeout: 20e3 });
  }
  function stopWatching() {
    if (watchId !== null) navigator.geolocation.clearWatch(watchId);
    watchId = null;
  }
  if (!navigator.geolocation) locateButton.hidden = true;
  locateButton.addEventListener('click', () => {
    if (fix && watchId !== null) { panToFix(); requestFrame(); log('locate', { result: fix.inside ? 'shown' : 'outside' }); return; }
    panToNext = true;
    startWatching();
  });
  // A page that was allowed before shows the position straight away, without asking again.
  if (navigator.geolocation && navigator.permissions) {
    navigator.permissions.query({ name: 'geolocation' }).then((status) => {
      if (status.state === 'granted' && !wide) { panToNext = true; startWatching(); }
    }).catch(() => { /* no Permissions API for geolocation (older Safari) */ });
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopWatching(); else if (fix && !wide) startWatching();
  });
  WIDE.addEventListener('change', () => { if (WIDE.matches) stopWatching(); else if (fix) startWatching(); requestFrame(); });

  function drawHere() {
    if (!here || wide) return;
    const X = px(here.x), Y = py(here.y), R = here.r / zoom;
    if (X < -R || X > W + R || Y < -R || Y > VB + R) return;
    if (R > 12) {
      ctx.beginPath();
      ctx.arc(X, Y, R, 0, 7);
      ctx.fillStyle = '#3B82F626';
      ctx.fill();
    }
    ctx.beginPath();
    ctx.arc(X, Y, 7, 0, 7);
    ctx.fillStyle = '#3B82F6';
    ctx.fill();
    ctx.lineWidth = 3;
    ctx.strokeStyle = '#FFFFFF';
    ctx.stroke();
  }

  // --- Layout ---------------------------------------------------------------
  function applyMode() {
    if (WIDE.matches === wide) return false;
    wide = WIDE.matches;
    app.classList.toggle('wide', wide);
    for (const el of [sheet, pill, column, neck, mini, wrap, statsButton, locateButton, locateNote, drinks]) el.removeAttribute('style');
    if (wide) {
      timebar.prepend(pill, neck);
      tbHead.prepend(dateButtons);
      timebar.append(trackWrap);
      app.append(statsButton, drinks);
    } else {
      sheet.prepend(statsButton, pill, column, neck);
      hrow.prepend(dateButtons);
      hrow.after(trackWrap);
    }
    return true;
  }

  function layout() {
    const switched = applyMode();
    const wasFullMap = !switched && H > 0 && Math.abs(topTarget - MAP_TOP) < 1;
    const wasFullTable = !switched && H > 0 && topTarget < 1;
    const ratio = !switched && H > 0 ? topTarget / H : null;
    W = app.clientWidth;
    H = app.clientHeight;
    MID = Math.round(H * 0.49);
    MAP_TOP = wide ? H : H - 12 - cardHeight();
    topTarget = wide ? H : wasFullMap ? MAP_TOP : wasFullTable ? 0 : ratio === null ? MID : clampTop(Math.round(ratio * H));
    top = topTarget;
    // Zoomed fully out, the whole map fits above the sheet at its middle stop.
    maxZoom = Math.max(5, (X1 - X0) / (W - clearLeft()), (Y1 - Y0) / MID) * 1.05;
    zoom = zoomTarget = clamp(zoomTarget, MIN_ZOOM, maxZoom);
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    for (const m of MASKS) {
      m.canvas.width = maskW() * dpr;
      m.canvas.height = maskH() * dpr;
      m.g.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    mask = null;
    renderTrack();
    cx = cxTarget = clampCx(cxTarget);
    cy = cyTarget = clampCy(cyTarget);
    shapeSheet();
    drawMap();
    requestFrame();
  }

  applyColours();
  cxTarget = start.x;
  cyTarget = start.y;
  layout();
  inView = barsInView();
  setOrder(rank(inView));
  selected = order[0] ?? null;
  settledView = lastView = viewKey();
  renderLabels();
  renderList();
  drawMap();
  new ResizeObserver(() => { if (app.clientWidth !== W || app.clientHeight !== H) layout(); }).observe(app);
  WIDE.addEventListener('change', () => { openDrinks(false); layout(); viewSettled(); if (priceBar) { if (wide) renderPrices(); else closePrices(); } markCard(); renderList(); });
  // The time bar changes width when the price card comes and goes.
  new ResizeObserver(() => { if (wide) { renderTrack(); placeHandle(); } }).observe(timebar);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { marksKey = pickedKey = ''; renderList(); drawMap(); });
  requestAnimationFrame(() => setTimeout(() => loadMap().then(loadTrees), 0));

  fromServer('terracer-sunshine', (days) => {
    for (const [day, digits] of Object.entries(days)) MEASURED.set(day, decodeSky(digits));
    weatherChanged();
  });
  // Where the visitor came from, as a site name only.
  let cameFrom = '';
  try { cameFrom = new URL(document.referrer).hostname; } catch { /* opened directly */ }
  log('open', { wide, lang: navigator.language || '', from: cameFrom === location.hostname ? '' : cameFrom });
  refreshForecast();
  setInterval(refreshForecast, 10 * 60e3);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshForecast(); });
})();
