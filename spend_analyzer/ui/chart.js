const fill = token => `fill:var(--${token})`;
const stroke = token => `stroke:var(--${token})`;

function ticksTo(low, high, count = 5) {
  const span = high - low || 1, rough = span / count, unit = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map(m => m * unit).find(v => v >= rough);
  const out = [];
  for (let v = Math.floor(low / step) * step; v < high + step * 0.999; v += step) out.push(Math.round(v * 100) / 100);
  return out;
}
const axisText = v => Math.abs(v) >= 1000 || v === 0 ? `${v < 0 ? MINUS : ""}${Math.abs(v) / 1000}k` : whole(v);
const money = v => `${v < 0 ? MINUS : ""}$${whole(Math.abs(v))}`;

const text = (x, y, value, cls = "", extra = {}) => s("text", {x, y, class: cls, ...extra}, value);

function frame(w, height, box, low, high) {
  const marks = ticksTo(low, high), top = Math.max(...marks), bottom = Math.min(...marks);
  const y = v => box.t + (1 - (v - bottom) / (top - bottom)) * (height - box.t - box.b);
  const grid = marks.map(v => [
    s("line", {x1: box.l, x2: w - box.r, y1: y(v), y2: y(v), class: v === 0 ? "zero" : "grid"}),
    text(box.l - 8, y(v) + 4, axisText(v), "axis end")]);
  return {y, grid: grid.flat()};
}

/* Labels at the end of a line, pushed apart so that none covers another or the axis. */
function spread(labels, floor, gap = 15) {
  labels.sort((a, b) => a.y - b.y);
  for (let i = 1; i < labels.length; i++) labels[i].y = Math.max(labels[i].y, labels[i - 1].y + gap);
  labels.toReversed().forEach((one, i) => { one.y = Math.min(one.y, floor - i * gap); });
  return labels;
}

function scanner(tip, rects) {
  return rects.map(({x, y, w, height, lines, act, label}) => s("rect", {
    x, y, width: w, height, class: act ? "scan link" : "scan", "data-scan": "1", ...(act ? {...activate(act), role: "button", tabindex: 0, "aria-label": label} : {}),
    onmousemove: event => tip.show(lines.map(([name, value, token]) => h("div", {class: "row"},
      token ? h("i", {style: `background:var(--${token})`}) : h("i", {}), h("span", {}, name), h("b", {}, value))), event.clientX, event.clientY),
    onmouseleave: () => tip.hide()}));
}

const DRAWN = {
  curve(data, w, tip) {
    const height = data.height, box = {l: 42, r: 8, t: 16, b: 26};
    const all = data.lines.flatMap(line => line.values.filter(v => v !== null));
    const {y, grid} = frame(w, height, box, Math.min(0, ...all), Math.max(1, data.budget || 0, ...all));
    const x = day => box.l + (day - 1) / (data.days - 1) * (w - box.l - box.r);
    const path = line => line.values.map((v, i) => v === null ? "" : `${i === 0 || line.values[i - 1] === null ? "M" : "L"}${x(line.from + i)},${y(v)}`).join("");
    const now = data.lines.find(line => line.kind === "now");
    const nowAtEnd = now?.values.length > 0 && x(now.from + now.values.length - 1) > w - 110;
    const labels = data.lines.filter(line => line.label && (line.kind !== "now" || nowAtEnd)).map(line => {
      const last = line.values.length - 1;
      return {y: y(line.values[last]) - (line.kind === "now" ? 11 : 7), x: Math.min(x(line.from + last), w - box.r) - 2, line};
    });
    const limit = data.budget ? y(data.budget) : null;
    labels.forEach(one => { if (limit !== null && one.y > limit - 5 && one.y < limit + 14) one.y = one.line.kind === "avg" ? y(one.line.values.at(-1)) + 17 : limit - 6; });
    const parts = [...grid];
    const daysShown = [1, 5, 10, 15, 20, 25, 30].filter(d => d <= data.days && (!data.day || d === data.day || Math.abs(d - data.day) > 1));
    for (const d of new Set([...daysShown, data.day].filter(Boolean)))
      parts.push(text(x(d), height - 8, d, d === data.day ? "axis mid now-day" : "axis mid"));
    if (data.budget) {
      parts.push(s("line", {x1: box.l, x2: w - box.r, y1: y(data.budget), y2: y(data.budget), class: "budget"}));
      parts.push(text(box.l + 6, y(data.budget) - 6, data.budget_label, "direct ink"));
    }
    if (data.day) parts.push(s("line", {x1: x(data.day), x2: x(data.day), y1: box.t, y2: height - box.b, class: "today"}));
    data.lines.forEach(line => parts.push(s("path", {d: path(line), class: `line ${line.kind}`})));
    spread(labels, height - box.b - 6).forEach(({x: at, y: up, line}) => parts.push(text(at, Math.max(11, up), line.label, `direct end ${line.kind}`)));
    if (now && now.values.length) {
      const last = now.values.length - 1, cx = x(now.from + last), cy = y(now.values[last]);
      parts.push(s("circle", {cx, cy, r: 5, style: fill("accent")}));
      if (!nowAtEnd) parts.push(text(cx + 9, cy + 17 < height - box.b ? cy + 17 : cy - 10, now.label, "direct now"));
    }
    const step = (w - box.l - box.r) / (data.days - 1);
    const rects = Array.from({length: data.days}, (_, i) => i + 1).map(d => ({
      x: x(d) - step / 2, y: box.t, w: step, height: height - box.t - box.b,
      lines: [[`Day ${d}`, ""], ...data.lines.map(line => [line.name, line.values[d - line.from], line.kind === "ref" ? "muted" : line.kind === "avg" ? "mark" : "accent"])
        .filter(([, v]) => v !== undefined && v !== null).map(([name, v, token]) => [name, money(v), token])]}));
    return [...parts, ...scanner(tip, rects)];
  },

  stack(data, w, tip, send) {
    const height = data.height, box = {l: 42, r: 8, t: 22, b: 26}, n = data.cats.length;
    const sums = data.cats.map((_, i) => data.series.reduce((acc, one) => {
      const v = one.values[i]; return v < 0 ? [acc[0], acc[1] + v] : [acc[0] + v, acc[1]]; }, [0, 0]));
    const {y, grid} = frame(w, height, box, Math.min(0, ...sums.map(p => p[1])), Math.max(1, data.goal || 0, ...sums.map(p => p[0])));
    const slot = (w - box.l - box.r) / n, bw = Math.min(64, slot * 0.73);
    const parts = [...grid], names = [], every = Math.ceil(44 / slot);
    data.cats.forEach((cat, i) => {
      let up = 0, down = 0;
      const left = box.l + slot * i + (slot - bw) / 2;
      data.series.forEach(one => {
        const v = one.values[i];
        if (!v) return;
        const from = v < 0 ? down : up, to = from + v;
        if (v < 0) down = to; else up = to;
        parts.push(s("rect", {x: left, width: bw, y: y(Math.max(from, to)), height: Math.max(0, Math.abs(y(from) - y(to)) - (bw > 12 ? 1 : 0)), style: fill(one.token)}));
      });
      if (i % every === 0) parts.push(text(left + bw / 2, height - 8, cat, "axis mid"));
      if (slot > 34) names.push(text(left + bw / 2, y(up) - 6, whole(up + down), "direct ink mid halo"));
    });
    if (data.goal) parts.push(s("line", {x1: box.l, x2: w - box.r, y1: y(data.goal), y2: y(data.goal), class: "budget"}));
    if (data.average) parts.push(s("path", {class: "line net", d: data.average.map((v, i) => `${i ? "L" : "M"}${box.l + slot * (i + .5)},${y(v)}`).join("")}));
    return [...parts, ...names, ...scanner(tip, data.cats.map((cat, i) => ({
      x: box.l + slot * i, y: box.t, w: slot, height: height - box.t - box.b,
      act: data.pick ? () => send({type: "pick", id: data.pick[i]}) : null, label: cat,
      lines: [[data.full?.[i] || cat, money(sums[i][0] + sums[i][1])], ...data.series.filter(one => one.values[i]).map(one => [one.name, money(one.values[i]), one.token]),
        ...(data.average ? [[data.average_name, money(data.average[i]), "ink"]] : [])]})))];
  },

  pairs(data, w, tip, send) {
    const height = data.height, box = {l: 42, r: 8, t: 22, b: 26}, n = data.cats.length;
    const all = [...data.a, ...data.b, ...data.net];
    const {y, grid} = frame(w, height, box, Math.min(0, ...all), Math.max(1, ...all));
    const slot = (w - box.l - box.r) / n, bw = Math.min(42, slot * 0.38);
    const parts = [...grid], names = [], every = Math.ceil(56 / slot), at = i => box.l + slot * (i + .5);
    data.cats.forEach((cat, i) => {
      const soft = data.partial[i] ? .45 : 1;
      const put = (v, x, token) => {
        parts.push(s("rect", {x, width: bw, y: y(Math.max(v, 0)), height: Math.max(v ? 1 : 0, Math.abs(y(0) - y(v))), style: fill(token), opacity: soft}));
        const top = y(Math.max(v, 0)), line = y(data.net[i]), crossed = line > top - 22 && line < top + 2 && y(0) - top > 34;
        if (bw > 30) names.push(crossed ? text(x + bw / 2, top + 16, whole(v), "direct mid plain", {style: fill("page")})
          : text(x + bw / 2, top - 6, whole(v), "direct mid halo", {style: fill(token)}));
      };
      put(data.a[i], at(i) - bw - 1, "good");
      put(data.b[i], at(i) + 1, "accent");
      if (i % every === 0) parts.push(text(at(i), height - 8, cat, "axis mid"));
    });
    data.net.forEach((v, i) => { if (i) parts.push(s("line", {x1: at(i - 1), y1: y(data.net[i - 1]), x2: at(i), y2: y(v),
      class: `line net ${data.partial[i] || data.partial[i - 1] ? "dotted" : ""}`})); });
    data.net.forEach((v, i) => parts.push(s("circle", {cx: at(i), cy: y(v), r: slot > 20 ? 4 : 2, class: "dot"})));
    return [...parts, ...names, ...scanner(tip, data.cats.map((cat, i) => ({
      x: box.l + slot * i, y: box.t, w: slot, height: height - box.t - box.b, act: () => send({type: "pick", id: String(i)}), label: `${data.full[i]}, open its charges`,
      lines: [[data.full[i], ""], ["Income", money(data.a[i]), "good"], ["Spending", money(data.b[i]), "accent"], ["Net", money(data.net[i]), "ink"]]})))];
  },

  bars(data, w, tip) {
    const height = data.height, n = data.cats.length, low = Math.min(0, ...data.values), high = Math.max(1, ...data.values);
    const slot = w / n, gap = Math.min(6, slot * .2), y = v => 18 + (1 - (v - low) / (high - low)) * (height - 36), every = Math.ceil(34 / slot);
    const parts = data.cats.flatMap((cat, i) => [
      s("rect", {x: slot * i + gap / 2, width: slot - gap, y: y(Math.max(0, data.values[i])), height: Math.max(1, Math.abs(y(0) - y(data.values[i]))), rx: 2, style: fill(i === n - 1 ? "accent" : "mark")}),
      slot > 34 && data.values[i] ? text(slot * (i + .5), y(Math.max(0, data.values[i])) - 5, whole(data.values[i]), "axis mid") : null,
      i % every === 0 ? text(slot * (i + .5), height - 4, cat, "axis mid") : null]);
    return [...parts, ...scanner(tip, data.cats.map((cat, i) => ({x: slot * i, y: 0, w: slot, height, lines: [[data.full[i], money(data.values[i])]]})))];
  },

  treemap(data, w, tip, send) {
    const parts = [];
    const tile = (nodes, box, depth) => {
      squarify(nodes.filter(n => n.value > 0).sort((a, b) => b.value - a.value), box).forEach(([node, r]) => {
        const kids = data.nodes.filter(one => one.parent === node.id), wide = r.w > 46 && r.h > 18;
        parts.push(sector(node, s("rect", {x: r.x, y: r.y, width: Math.max(0, r.w - 1), height: Math.max(0, r.h - 1), rx: 2, style: fill(node.token)}), depth, tip, send));
        const nested = kids.length && depth < 2 && r.w > 60 && r.h > 44;
        if (wide) parts.push(label(node, r.x + 6, r.y + 14, r.w - 10, !nested && r.h > 34));
        if (nested) tile(kids, {x: r.x + 3, y: r.y + 20, w: r.w - 7, h: r.h - 24}, depth + 1);
      });
    };
    tile(data.nodes.filter(node => node.parent === null), {x: 0, y: 0, w, h: data.height}, 0);
    return parts;
  },

  wheel(data, w, tip, send) {
    const size = Math.min(w, data.height), cx = w / 2, cy = data.height / 2, rings = 3, inner = size * .06, ring = (size / 2 - inner) / rings;
    const parts = [], tau = Math.PI * 2;
    const point = (angle, r) => [cx + Math.sin(angle) * r, cy - Math.cos(angle) * r];
    const place = (nodes, from, to, depth) => {
      const total = nodes.reduce((sum, n) => sum + n.value, 0) || 1;
      let at = from;
      nodes.sort((a, b) => b.value - a.value).forEach(node => {
        const next = at + (to - from) * node.value / total, end = Math.min(next, at + tau - 1e-4);
        const r0 = inner + ring * depth, r1 = r0 + ring - 1, large = end - at > Math.PI ? 1 : 0;
        const d = `M${point(at, r0)}L${point(at, r1)}A${r1},${r1} 0 ${large} 1 ${point(end, r1)}L${point(end, r0)}A${r0},${r0} 0 ${large} 0 ${point(at, r0)}Z`;
        parts.push(sector(node, s("path", {d, style: fill(node.token), class: "wedge"}), depth, tip, send));
        const mid = (at + end) / 2, half = (r0 + r1) / 2;
        const arc = (end - at) * half, along = node.label.length * 6.4 + 12 < arc;
        if (arc > 15) {
          const [tx, ty] = point(mid, half), across = along ? 90 : 0;
          const turn = mid * 180 / Math.PI - 90 + across, upside = along ? mid > Math.PI / 2 && mid < Math.PI * 1.5 : mid > Math.PI;
          parts.push(s("text", {x: tx, y: ty, class: "tiletext mid", "dominant-baseline": "middle", style: fill(`on-${node.token}`),
            transform: `rotate(${upside ? turn + 180 : turn} ${tx} ${ty})`}, clipText(node.label, along ? arc : ring - 8, 6.2)));
        }
        if (depth + 1 < rings) place(data.nodes.filter(one => one.parent === node.id), at, next, depth + 1);
        at = next;
      });
    };
    place(data.nodes.filter(node => node.parent === null), 0, tau, 0);
    return parts;
  },

  flow(data, w, tip) {
    const height = data.height, total = data.total, pad = 8, bar = 12, mid = w / 2, side = Math.min(210, w * .24);
    const column = (nodes, x, toPool) => {
      const room = height - 24 - pad * (nodes.length - 1), parts = [];
      let y = 12, pool = 12;
      const poolScale = (height - 24) / total;
      nodes.forEach(node => {
        const high = Math.max(1, node.value / total * room), share = node.value * poolScale;
        const [x0, x1] = toPool ? [x + bar, mid - bar / 2] : [mid + bar / 2, x], c = (x0 + x1) / 2;
        const [a, b] = toPool ? [[y, y + high], [pool, pool + share]] : [[pool, pool + share], [y, y + high]];
        parts.push(s("path", {class: "band", style: fill(node.token), "data-tip": `${node.label}\n${money(node.value)}, ${Math.round(node.value / total * 100)}%`,
          d: `M${x0},${a[0]}C${c},${a[0]} ${c},${b[0]} ${x1},${b[0]}L${x1},${b[1]}C${c},${b[1]} ${c},${a[1]} ${x0},${a[1]}Z`}));
        parts.push(s("rect", {x, y, width: bar, height: high, style: fill(node.token)}));
        parts.push(text(toPool ? x - 8 : x + bar + 8, y + high / 2 + 4, "", `flowtext ${toPool ? "end" : ""}`));
        parts.at(-1).append(s("tspan", {class: "b"}, clipText(node.label, side - 70)), s("tspan", {class: "soft", dx: 6}, money(node.value)));
        y += high + pad; pool += share;
      });
      return parts;
    };
    return [...column(data.sources, side, true), ...column(data.uses, w - side - bar, false),
      s("rect", {x: mid - bar / 2, y: 12, width: bar, height: height - 24, style: fill("ink")}),
      text(mid, 9, `${data.pool} ${money(total)}`, "direct ink mid")];
  },
};

function squarify(nodes, box) {
  const out = [], total = nodes.reduce((sum, n) => sum + n.value, 0);
  if (!total || box.w <= 0 || box.h <= 0) return out;
  const area = box.w * box.h / total;
  let {x, y, w, h: tall} = box, rest = [...nodes];
  const worst = (row, side) => {
    const sum = row.reduce((acc, n) => acc + n.value * area, 0), big = row[0].value * area, small = row.at(-1).value * area;
    return Math.max(side * side * big / (sum * sum), sum * sum / (side * side * small));
  };
  while (rest.length) {
    const side = Math.min(w, tall), row = [rest.shift()];
    while (rest.length && worst([...row, rest[0]], side) <= worst(row, side)) row.push(rest.shift());
    const thick = row.reduce((acc, n) => acc + n.value * area, 0) / side;
    let along = 0;
    row.forEach(node => {
      const length = node.value * area / thick;
      out.push([node, w >= tall ? {x, y: y + along, w: thick, h: length} : {x: x + along, y, w: length, h: thick}]);
      along += length;
    });
    if (w >= tall) { x += thick; w -= thick; } else { y += thick; tall -= thick; }
  }
  return out;
}

function sector(node, shape, depth, tip, send) {
  const act = () => send({type: "pick", id: node.id});
  const lines = `${node.label}\n${money(node.value)}`;
  const group = s("g", {class: "sector", "data-tip": lines, "data-label": node.label, "data-depth": depth, role: "button", tabindex: 0,
    "aria-label": `${node.label}, ${money(node.value)}`, ...activate(act)}, shape);
  return group;
}
const clipText = (value, room, char = 6.6) => value.length * char <= room ? value
  : room < char * 4 ? "" : `${value.slice(0, Math.floor(room / char) - 1)}\u2026`;
const label = (node, x, y, room, second) => s("text", {x, y, class: "tiletext", style: fill(`on-${node.token}`)},
  s("tspan", {class: "b"}, clipText(node.label, room)), second ? s("tspan", {x, dy: 15}, clipText(money(node.value), room)) : null);

export default function ({parentElement, data, setTriggerValue}) {
  const [root, kept] = mounted(parentElement);
  const tip = tipOn(root), send = event => setTriggerValue("event", event);
  const draw = () => {
    const w = Math.max(260, Math.floor(root.clientWidth));
    const parts = DRAWN[data.kind](data, w, tip, send).filter(Boolean);
    root.replaceChildren(s("svg", {width: w, height: data.height, viewBox: `0 0 ${w} ${data.height}`, role: "group", "aria-label": data.label, class: "chart"}, parts));
    kept.width = w;
  };
  draw();
  kept.resize?.disconnect();
  kept.resize = new ResizeObserver(() => { if (Math.abs(Math.floor(root.clientWidth) - kept.width) > 1 && root.clientWidth) draw(); });
  kept.resize.observe(root);
  return () => kept.resize.disconnect();
}
