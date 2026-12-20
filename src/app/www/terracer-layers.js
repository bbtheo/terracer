// Terracer map layers: the one-colour pictures the map is painted from, drawn
// for a view and a sun position. They are shadows, water, railway tracks,
// streets with buildings, and for trees the dappled shade they cast and each
// crown's dark rim, body and lit patch. terracer.js colours them and lays them
// on the map.
//
// On a phone this runs in the page and draws as soon as it is asked. A wide
// window shows several times the area, and drawing that much holds up the page
// for longer than a frame, so there the same code runs in a worker: the page
// keeps answering the pointer and the keys, and the map shows what was drawn
// last, moved and scaled into place, until the new pictures arrive.
(() => {
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // --- Map geometry ---------------------------------------------------------
  // A uniform grid: each feature is listed in every cell its box touches, so a
  // frame only visits what is near the view.
  const CELL_M = 250;
  function grids([X0, Y0, X1, Y1]) {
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
    return { makeGrid, query };
  }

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

  const MIN_ROAD_PX = { 3: 0.8, 8: 1.5, 13: 2.5 };
  const FOOTPATHS_FADE = [3, 4.5]; // zoom over which the thinnest streets fade out
  const ROAD_ALPHA = 0.6;
  // A track's bed is wider than the 4.5 m between neighbouring tracks.
  const RAIL_BED_M = 5.5, MIN_RAIL_BED_PX = 1.5, RAIL_BED_ALPHA = 0.3;
  const RAIL_M = 1.4, MIN_RAIL_PX = 0.7, RAIL_ALPHA = 0.9;
  const HULL_ZOOM = 6; // from here shadows are cast from each building's outline hull
  const MAX_SHADOW_M = 260;
  const TREE_TINT_ZOOM = 2.6; // further out, trees are a flat tint
  const TINT_M_PER_PX = 4; // scale of the one picture that holds the tint
  const TREE_DETAIL_ZOOM = 1; // closer in, every crown gets its own outline
  const TREE_FLECK_ZOOM = 1.4; // sun flecks in the shade, where a fleck is a pixel or more
  const TREE_SHADE_SIZES = 6;
  const TREE_SHADE_M = 120;
  const FLECK_TILE_M = 32, FLECK_PX_PER_M = 4;
  const BATCH = 32; // footprints per filled path
  // Beyond the north edge the city goes on. Where the edge is land, the page
  // draws more land with made-up woods on it: patches of trees of random size
  // and thickness, different on every visit, in one small picture.
  // The land fans out from each stretch of the edge at 45 degrees on both
  // sides, so it reads as a coast running off the map, not a block set on top.
  const NORTH_DEPTH_M = 4000, NORTH_SIDE_M = 2400, NORTH_PATCHES = 150;
  const TREE_SHAPE_COUNT = 48, TREE_SHAPE_POINTS = 40;
  // A worker draws in slices of this long, with a pause after each. The GPU
  // spends several times as long on what a slice asks for as the slice took,
  // and while it does it cannot put the page's own frames on screen: longer
  // slices, or slices without a pause, stalled the screen for 100 ms at a time.
  const SLICE_MS = 2, PAUSE_MS = 4;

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

  // A renderer draws the layers for whoever asks. `makeCanvas` makes a canvas
  // to draw on, `post` hands messages back: the map's outline and what it
  // has, the version of what it draws from, and the layers it has drawn.
  // With `sliced`, it answers between pieces of the slow work, so it can put
  // a newer request first; otherwise it does everything at once.
  function createRenderer({ bounds, makeCanvas, post, sliced }) {
    const [X0, Y0, X1, Y1] = bounds;
    const { makeGrid, query } = grids(bounds);
    const found = [];
    let BLOCKS = [], ROADS = [], RAILS = [], WATER = [], ROAD_WIDTHS = [], NORTH = [];
    let BLOCK_GRID = makeGrid([]), ROAD_GRID = makeGrid([]), RAIL_GRID = makeGrid([]), version = 0;
    let TREES = null, northTint = null;
    const TREE_SHAPES = Array.from({ length: TREE_SHAPE_COUNT }, treeShape);
    const changed = () => { version++; post({ type: 'version', version }); };

    function paintNorth(done) {
      if (!NORTH.length) return;
      const span = X1 - X0 + 2 * NORTH_SIDE_M;
      if (!done) {
        const canvas = makeCanvas(Math.ceil(span / TINT_M_PER_PX), Math.ceil(NORTH_DEPTH_M / TINT_M_PER_PX));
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
      changed();
    }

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
      BLOCK_GRID = makeGrid(BLOCKS);
      ROAD_GRID = makeGrid(ROADS);
      RAIL_GRID = makeGrid(RAILS);
      version++;
      post({ type: 'map', version, north: NORTH, rails: RAILS.length > 0, water: WATER.length > 0, base: BLOCKS.length > 0 || ROADS.length > 0 });
      paintNorth(0);
    }

    // --- Trees --------------------------------------------------------------
    // The file holds a position and a crown radius per tree, three characters
    // each, grouped in square cells. Every crown gets one of a set of outlines
    // drawn afresh each time the page opens, so no two visits look quite alike.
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
      version++;
      post({ type: 'trees', version });
      paintTint(TREES, 0);
    }
    // Zoomed out, trees are a flat tint. All of them are painted once into one
    // small picture of the whole map, a few rows of cells at a time so the page
    // stays responsive, and the map then shows a piece of that picture.
    function paintTint(T, row) {
      if (!T.tint) {
        const canvas = makeCanvas(Math.ceil((T.cols * T.cell) / TINT_M_PER_PX), Math.ceil((T.rows * T.cell) / TINT_M_PER_PX));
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
      changed();
    }
    // Every cell of trees that meets the rectangle, north to south.
    function* treeCells(x0, y0, x1, y1) {
      const T = TREES, i0 = Math.max(0, Math.floor((x0 - T.x0) / T.cell)), i1 = Math.min(T.cols - 1, Math.floor((x1 - T.x0) / T.cell));
      const j0 = Math.max(0, Math.floor((y0 - T.y0) / T.cell)), j1 = Math.min(T.rows - 1, Math.floor((y1 - T.y0) / T.cell));
      for (let j = j1; j >= j0; j--) for (let i = i0; i <= i1; i++) { const c = T.cells[j * T.cols + i]; if (c) yield c; }
    }

    // The map is fetched once the page has painted, so the table never waits on it.
    async function load(mapUrl, treesUrl) {
      if (mapUrl) {
        for (let attempt = 1; attempt <= 3; attempt++) {
          try {
            const response = await fetch(mapUrl);
            if (response.ok) { useMap(await response.json()); break; }
          } catch { /* try again */ }
          await new Promise((done) => setTimeout(done, 2000 * attempt));
        }
      }
      if (!treesUrl) return;
      try {
        const response = await fetch(treesUrl);
        if (response.ok) useTrees(await response.json());
      } catch { /* the map is whole without trees */ }
    }

    // --- Drawing ------------------------------------------------------------
    // Each layer is drawn for a view plus a margin, so the page can move and
    // scale it while the view moves and only ask for a new one when it rests.
    const layer = () => ({ canvas: null, g: null, colour: '' });
    const L = {
      shadow: layer(), water: layer(), rail: layer(), base: layer(),
      treeShade: layer(), treeDark: layer(), treeMid: layer(), treeLit: layer(),
    };
    // `mask` is the view the layers are drawn for: its centre and zoom, where
    // that centre sits on screen (vx, v), the window size, the pixel ratio,
    // the margin, and how far down the drawing reaches.
    let mask = null;
    const maskW = () => mask.W + 2 * mask.margin, maskH = () => mask.H + 2 * mask.margin;
    function fit(m) {
      const w = Math.round(maskW() * mask.dpr), h = Math.round(maskH() * mask.dpr);
      if (!m.canvas) { m.canvas = makeCanvas(w, h); m.g = m.canvas.getContext('2d'); } else if (m.canvas.width !== w || m.canvas.height !== h) { m.canvas.width = w; m.canvas.height = h; }
      m.g.setTransform(mask.dpr, 0, 0, mask.dpr, 0, 0);
      m.g.globalCompositeOperation = 'source-over';
      m.g.globalAlpha = 1;
      return m.g;
    }
    // Mask pixels from map metres, and the map rectangle a mask covers.
    const maskTransform = () => { const k = 1 / mask.zoom; return [k, mask.margin + mask.vx - mask.cx * k, mask.margin + mask.v + mask.cy * k]; };
    const maskBox = () => {
      const z = mask.zoom, M = mask.margin;
      return [mask.cx - (mask.vx + M) * z, mask.cy - (mask.bottom - M - mask.v) * z, mask.cx + (mask.W - mask.vx + M) * z, mask.cy + (mask.v + M) * z];
    };
    // Buildings smaller than about a pixel are left out when zoomed far out.
    const minArea = (z) => (z > 3 ? (0.6 * z) ** 2 : 0);

    function traceRing(g, r, ex, ey, k, ox, oy) {
      g.moveTo(ox + (r[0] + ex) * k, oy - (r[1] + ey) * k);
      for (let q = 2; q < r.length; q += 2) g.lineTo(ox + (r[q] + ex) * k, oy - (r[q + 1] + ey) * k);
      g.closePath();
    }

    function drawShadows(azimuth, altitude, colour) {
      const g = fit(L.shadow);
      g.clearRect(0, 0, maskW(), maskH());
      g.fillStyle = L.shadow.colour = colour;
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

    function drawStatic(colours) {
      const [left, south, right, north] = maskBox();
      const [k, ox, oy] = maskTransform(), z = mask.zoom;
      const w = fit(L.water);
      w.clearRect(0, 0, maskW(), maskH());
      w.fillStyle = L.water.colour = colours.water;
      w.beginPath();
      for (const p of WATER) {
        if (p.x1 < left || p.x0 > right || p.y1 < south || p.y0 > north) continue;
        for (const ring of p.rings) traceRing(w, ring, 0, 0, k, ox, oy);
      }
      w.fill('evenodd');

      // Railway tracks: a faint bed that joins up where tracks run side by side,
      // then a line per track. One path, so the bed is an even tint all over.
      const t = fit(L.rail);
      t.clearRect(0, 0, maskW(), maskH());
      t.lineCap = t.lineJoin = 'round';
      t.strokeStyle = L.rail.colour = colours.rail;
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
      const g = fit(L.base);
      g.clearRect(0, 0, maskW(), maskH());
      g.lineCap = g.lineJoin = 'round';
      g.strokeStyle = g.fillStyle = L.base.colour = colours.bldg;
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

    // The tree layers are drawn black and coloured by the page.
    const blank = (m) => { const g = fit(m); g.clearRect(0, 0, maskW(), maskH()); g.fillStyle = m.colour = '#000000'; return g; };

    // The crowns' rims stay put as the sun moves, so a new sun position
    // redraws only the bodies and lit patches (`all` false). A step at a time:
    // the worker looks for newer requests between steps.
    function* drawTrees(azimuth, all) {
      const dark = all ? blank(L.treeDark) : null, mid = blank(L.treeMid), lit = blank(L.treeLit);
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
        for (const c of treeCells(left - pad, south - pad, right + pad, north + pad)) {
          if (dark) dark.beginPath();
          mid.beginPath(); lit.beginPath();
          for (let i = 0; i < c.n; i++) {
            const r = c.r[i], X = ox + c.x[i] * k, Y = oy - c.y[i] * k, R = r * 1.05 * k;
            if (dark) { dark.moveTo(X + R, Y); dark.arc(X, Y, R, 0, 7); }
            const mx = X + ux * r * 0.13 * k, my = Y - uy * r * 0.13 * k;
            mid.moveTo(mx + R * 0.88, my); mid.arc(mx, my, R * 0.88, 0, 7);
            const lx = X + ux * r * 0.38 * k, ly = Y - uy * r * 0.38 * k;
            lit.moveTo(lx + R * 0.4, ly); lit.arc(lx, ly, R * 0.4, 0, 7);
          }
          if (dark) dark.fill();
          mid.fill(); lit.fill();
          yield;
        }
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
        for (const c of treeCells(left - pad, south - pad, right + pad, north + pad)) {
          for (let i = c.n - 1; i >= 0; i--) { // stored south to north within a cell
            const r = c.r[i], X = ox + c.x[i] * k, Y = oy - c.y[i] * k, R = r * 1.05 * k, shape = TREE_SHAPES[c.shape[i]];
            if (dark) { outline(dark, shape, X, Y, R); dark.fill(); }
            for (const g of [mid, lit]) { g.globalCompositeOperation = 'destination-out'; outline(g, shape, X, Y, R); g.fill(); g.globalCompositeOperation = 'source-over'; }
            outline(mid, shape, X + ux * r * 0.13 * k, Y - uy * r * 0.13 * k, R * 0.88); mid.fill();
            outline(lit, TREE_SHAPES[(c.shape[i] + 7) % TREE_SHAPE_COUNT], X + ux * r * 0.38 * k, Y - uy * r * 0.38 * k, R * 0.4); lit.fill();
          }
          yield;
        }
      }
      // Buildings stand above the trees.
      for (const g of dark ? [dark, mid, lit] : [mid, lit]) {
        g.globalCompositeOperation = 'destination-out';
        let batch = 0;
        g.beginPath();
        for (const b of query(BLOCK_GRID, left, south, right, north, found)) {
          traceRing(g, b.ring, 0, 0, k, ox, oy);
          if (++batch % BATCH === 0) { g.fill(); g.beginPath(); }
        }
        g.fill();
        g.globalCompositeOperation = 'source-over';
        yield;
      }
    }

    // Sun flecks: a tile of random dots, repeated across the shade and cut out of it.
    let flecks = null;
    function fleckPattern(g) {
      if (flecks === null) {
        flecks = false;
        try {
          const size = FLECK_TILE_M * FLECK_PX_PER_M, tile = makeCanvas(size, size);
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
      const g = blank(L.treeShade);
      if (!TREES || altitude <= 0.3 || mask.zoom > TREE_TINT_ZOOM) return;
      const perMetre = 1 / Math.tan((altitude * Math.PI) / 180);
      const sx = -Math.sin((azimuth * Math.PI) / 180), sy = -Math.cos((azimuth * Math.PI) / 180);
      const [left, south, right, north] = maskBox(), [k, ox, oy] = maskTransform();
      // The crown hangs in the air, so its shade is the crown slid along the
      // ground: one thick round-ended stroke. Crowns of a similar size share a
      // stroke width, which keeps a cell to a handful of strokes.
      g.lineCap = 'round';
      g.strokeStyle = '#000000';
      for (const c of treeCells(left - TREE_SHADE_M, south - TREE_SHADE_M, right + TREE_SHADE_M, north + TREE_SHADE_M)) {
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
      }
      // Flecks are only worth their cost where they can be seen.
      const pattern = mask.zoom <= TREE_FLECK_ZOOM ? fleckPattern(g) : null;
      if (pattern) {
        const s = k / FLECK_PX_PER_M, at = [s, 0, 0, s, ox, oy];
        pattern.setTransform(typeof DOMMatrix === 'function' ? new DOMMatrix(at) : { a: at[0], b: 0, c: 0, d: at[3], e: at[4], f: at[5] });
        g.globalCompositeOperation = 'destination-out';
        g.fillStyle = pattern;
        g.fillRect(0, 0, maskW(), maskH());
        g.globalCompositeOperation = 'source-over';
        g.fillStyle = '#000000';
      }
    }

    // --- Requests -----------------------------------------------------------
    // A request names the view, the sun the shadows are for, the sun the
    // crowns' lit sides are for, and the colours to draw in. Only what differs
    // from what was drawn last is drawn again, sent in two goes: the ground
    // and the shadows first, the crowns after.
    const viewKey = (v) => `${v.cx} ${v.cy} ${v.zoom} ${v.v} ${v.vx} ${v.bottom} ${v.W} ${v.H} ${v.dpr} ${v.margin}`;
    const sunKey = (s) => `${s[0]} ${s[1]}`;
    let drawn = { view: '', sun: '', trees: '', treeView: '' };
    let want = null, running = false;

    function send(names) {
      const place = { ...mask, version };
      post({ type: 'layers', place, layers: names.map((name) => ({ name, colour: L[name].colour, layer: L[name] })) });
    }
    // The ground and the shadows: all of them for a new view, the shadows for a new sun.
    function drawGround(req) {
      const key = `${viewKey(req.view)} ${version}`;
      if (key !== drawn.view) {
        mask = { ...req.view };
        drawStatic(req.colours);
        drawShadows(req.sun[0], req.sun[1], req.colours.shade);
        drawTreeShade(req.sun[0], req.sun[1]);
        drawn = { view: key, sun: sunKey(req.sun), trees: '', treeView: '' };
        send(['water', 'rail', 'base', 'shadow', 'treeShade']);
        return true;
      }
      if (sunKey(req.sun) !== drawn.sun) {
        drawShadows(req.sun[0], req.sun[1], req.colours.shade);
        drawTreeShade(req.sun[0], req.sun[1]);
        drawn.sun = sunKey(req.sun);
        send(['shadow', 'treeShade']);
        return true;
      }
      return false;
    }
    const treesKey = (req) => `${drawn.view} ${sunKey(req.treeSun)}`;
    const treesDue = (req) => treesKey(req) !== drawn.trees;
    function treesDone(req, all) {
      drawn.trees = treesKey(req);
      drawn.treeView = drawn.view;
      send(all ? ['treeDark', 'treeMid', 'treeLit'] : ['treeMid', 'treeLit']);
    }

    // In the page: everything at once, before the frame is painted.
    function drawNow(req) {
      drawGround(req);
      if (!treesDue(req)) return;
      const all = drawn.treeView !== drawn.view;
      for (const step of drawTrees(req.treeSun[0], all)) void step;
      treesDone(req, all);
    }

    // In a worker: the newest request wins. The crowns take longest, so they
    // are drawn a slice at a time; between slices a new sun for the shadows
    // goes first, and a new view or a new sun for the crowns starts them over.
    const pause = () => new Promise((done) => setTimeout(done, PAUSE_MS));
    async function drawInTurn() {
      running = true;
      try {
        while (want) {
          const req = want;
          if (drawGround(req)) { await pause(); continue; }
          if (treesDue(req)) {
            const all = drawn.treeView !== drawn.view, key = treesKey(req);
            let start = performance.now(), stale = false;
            for (const step of drawTrees(req.treeSun[0], all)) {
              void step;
              if (performance.now() - start < SLICE_MS) continue;
              await pause();
              if (want !== req) {
                if (`${viewKey(want.view)} ${version}` !== drawn.view || treesKey(want) !== key) { stale = true; break; }
                drawGround(want);
              }
              start = performance.now();
            }
            if (stale) continue;
            treesDone(req, all);
            await pause();
            continue;
          }
          if (want === req) want = null;
        }
      } finally {
        running = false;
      }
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

    return {
      load,
      draw(req) {
        want = req;
        if (!sliced) { drawNow(req); want = null; } else if (!running) drawInTurn();
      },
    };
  }

  if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) {
    // In a worker the layers go back to the page as pictures, which hands them
    // over without copying. The page keeps them, so the worker lets its own
    // canvases go until it next draws on them: a layer is held once, not twice.
    let renderer = null;
    const post = (msg) => {
      if (msg.type !== 'layers') { self.postMessage(msg); return; }
      const layers = msg.layers.map(({ name, colour, layer }) => {
        const image = layer.canvas.transferToImageBitmap();
        layer.canvas.width = layer.canvas.height = 0;
        return { name, colour, image };
      });
      self.postMessage({ type: 'layers', place: msg.place, layers }, layers.map((l) => l.image));
    };
    self.onmessage = ({ data }) => {
      if (data.type === 'start') {
        renderer = createRenderer({ bounds: data.bounds, makeCanvas: (w, h) => new OffscreenCanvas(w, h), post, sliced: true });
        renderer.load(data.map, data.trees);
      } else if (data.type === 'draw' && renderer) renderer.draw(data);
    };
  } else {
    self.TerracerLayers = { grids, createRenderer };
  }
})();
