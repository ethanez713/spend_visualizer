const TONES = {good: "good", bad: "bad", muted: "muted", accent: "accent"};

const bar = (cls, left, width) => h("span", {class: cls, style: `left:${left}%;width:${Math.max(0, width)}%`});

const DRAW = {
  delta(cell) {
    const width = Math.min(1, Math.abs(cell.f || 0)) * 48;
    return h("span", {class: `delta ${cell.t || ""}`}, cell.f ? bar("fill", cell.f < 0 ? 50 - width : 50, width) : null);
  },
  bullet(cell) {
    const max = cell.max || 100, at = value => Math.max(0, Math.min(100, value / max * 100));
    return h("span", {class: "bullet"},
      h("span", {class: "track"}, max > 100 ? bar("over", at(100), 100 - at(100)) : null,
        bar(`fill ${cell.t || ""}`, 0, at(cell.p || 0))),
      cell.day ? h("span", {class: "day", style: `left:${at(cell.day)}%`}) : null,
      cell.ring === undefined || cell.ring === null ? null
        : h("span", {class: `ring ${cell.rt || ""}`, style: `left:${at(cell.ring)}%`}));
  },
  spark(cell) {
    const top = Math.max(1e-9, ...cell.l), last = cell.l.length - 1;
    return h("span", {class: "spark"}, cell.l.map((value, i) =>
      h("i", {class: i === last && cell.open ? "now" : null, style: `height:${Math.max(value > 0 ? 4 : 1.5, value / top * 100)}%`})));
  },
  share(cell) {
    return h("span", {class: "share"}, h("i", {style: `width:${Math.max(0, cell.p) * 78}px`}), h("span", {}, cell.v));
  },
  wide(cell) {
    return h("span", {class: "bullet"}, bar(`fill ${cell.t || ""}`, 0, Math.min(100, Math.abs(cell.p || 0))));
  },
  mark(cell) {
    return h("span", {class: `mark ${cell.ok ? "good" : "bad"}`}, icon(cell.ok ? CHECK : WARN, 14, 2.6),
      h("span", {class: "sr"}, cell.ok ? "passes" : "needs attention"));
  },
  img(cell) { return cell.v ? h("img", {src: cell.v, alt: "", width: 20, height: 20, referrerpolicy: "no-referrer"}) : null; },
};

function drawCell(cell, column, row, send) {
  if (column.kind === "acts") {
    return h("span", {class: `acts ${column.wrap ? "wrap" : ""}`}, (cell || []).map(act => h("button", {
      type: "button", class: `act ${act.t || ""}`, disabled: act.off, "data-tip": act.tip,
      "aria-label": act.label || `${act.v}, ${row.name || ""}`,
      onclick: event => { event.stopPropagation(); send({type: "act", id: row.id, act: act.id}); },
    }, act.v)));
  }
  if (column.kind === "select") {
    if (cell === null || cell === undefined) return null;
    const name = value => column.labels?.[value] ?? value;
    const option = value => h("option", {selected: value === cell, value}, name(value));
    const list = h("select", {
      "aria-label": `${column.t}, ${row.name || ""}`, onclick: event => event.stopPropagation(), onkeydown: event => event.stopPropagation(),
      onchange: event => send({type: "edit", id: row.id, col: column.k, value: event.target.value}),
    }, option(cell));
    // Hundreds of rows times every category is a slow page, so a list fills when it is used.
    const fill = () => {
      if (list.options.length > 1) return;
      const all = column.options.includes(cell) ? column.options : [cell, ...column.options];
      list.replaceChildren(...all.map(option));
    };
    list.addEventListener("pointerdown", fill);
    list.addEventListener("focus", fill);
    return h("span", {class: "choose"}, list);
  }
  if (column.kind === "note") {
    return h("input", {class: "note", value: cell || "", title: cell || null, placeholder: "add", "aria-label": `${column.t}, ${row.name || ""}`,
      onclick: event => event.stopPropagation(),
      onkeydown: event => { event.stopPropagation(); if (event.key === "Enter") event.target.blur(); },
      onchange: event => send({type: "edit", id: row.id, col: column.k, value: event.target.value})});
  }
  if (cell === null || cell === undefined) return null;
  if (DRAW[column.kind]) return DRAW[column.kind](cell);
  if (typeof cell !== "object") return cell;
  const text = h("span", {class: [TONES[cell.t], cell.b ? "b" : ""].join(" ")}, cell.v);
  return cell.go ? h("span", {class: "go"}, text, icon(CHEVRON, 12)) : text;
}

const sortValue = cell => {
  const raw = cell && typeof cell === "object" ? (cell.s ?? cell.v ?? cell.p ?? cell.f) : cell;
  if (typeof raw === "number") return raw;
  const number = parseFloat(String(raw ?? "").replace(MINUS, "-").replace(/[$,%+]/g, ""));
  return /^[\s$+\-\u2212]*[\d.,]+%?$/.test(String(raw ?? "")) ? number : String(raw ?? "").toLowerCase();
};

function sorted(rows, sort) {
  if (!sort) return rows;
  const sign = sort.down ? -1 : 1;
  return [...rows].sort((a, b) => {
    const x = sortValue(a.c[sort.k]), y = sortValue(b.c[sort.k]);
    return (typeof x === typeof y ? (x < y ? -1 : x > y ? 1 : 0) : typeof x === "number" ? -1 : 1) * sign;
  });
}

const measure = document.createElement("canvas").getContext("2d");

/* A cut-off number reads as another number, so a column of them is as wide as its longest. */
function fitNumbers(column, cells, font) {
  if (!column.w || column.a !== "r" || column.kind) return column;
  measure.font = font;
  const texts = cells.map(cell => String((cell && typeof cell === "object" ? cell.v : cell) ?? ""));
  return {...column, w: Math.max(column.w, ...texts.map(text => Math.ceil(measure.measureText(text).width) + 20))};
}

export default function ({parentElement, data, setTriggerValue}) {
  const [root, kept] = mounted(parentElement);
  tipOn(root);
  const send = event => setTriggerValue("event", event);
  if ((data.seq || 0) >= (kept.seq || 0)) {
    kept.seq = data.seq || 0;
    kept.checked = new Set(data.checked || []);
  }
  const serverSort = data.sort !== undefined;

  const check = ids => {
    const adding = ids.some(id => !kept.checked.has(id));
    ids.forEach(id => adding ? kept.checked.add(id) : kept.checked.delete(id));
    kept.seq += 1;
    draw();
    send({type: "check", ids: [...kept.checked], seq: kept.seq});
  };

  const tick = (ids, label) => {
    const on = ids.filter(id => kept.checked.has(id)).length;
    return h("button", {type: "button", class: `tick ${on ? "on" : ""}`, role: "checkbox", "aria-label": label,
      "aria-checked": on === 0 ? "false" : on === ids.length ? "true" : "mixed",
      onclick: event => { event.stopPropagation(); check(ids); }},
      h("i", {}, on === ids.length && on ? icon(CHECK, 11, 3) : on ? "\u2013" : null));
  };

  const header = column => {
    const sort = serverSort ? data.sort : kept.sort;
    const active = sort && sort.k === column.k;
    const act = () => {
      const next = {k: column.k, down: active ? !sort.down : column.a === "r"};
      if (serverSort) send({type: "sort", ...next});
      else { kept.sort = next; draw(); }
    };
    return h("th", {class: [column.a === "r" ? "r" : "", column.stick ? "stick" : ""].join(" "), scope: "col", "data-kind": column.kind || null,
      "aria-sort": active ? (sort.down ? "descending" : "ascending") : null},
      column.sort === false || !column.t ? h("span", {"data-tip": column.tip}, column.t || "")
        : h("button", {type: "button", class: "head", onclick: act, "data-tip": column.tip},
          column.t, active ? h("span", {class: "arrow", "aria-hidden": "true"}, sort.down ? "\u2193" : "\u2191") : null));
  };

  const line = (row, total) => {
    const picks = data.pick && !total && row.pick !== false;
    const keys = event => {
      if (event.target !== event.currentTarget || (data.follow && event.key !== " ")) return;
      const step = {ArrowDown: "nextElementSibling", ArrowUp: "previousElementSibling"}[event.key];
      if (step) { event.preventDefault(); event.currentTarget[step]?.focus(); }
      else if (event.key === "Enter" && picks) send({type: "pick", id: row.id});
      else if (event.key === " " && data.check) { event.preventDefault(); check([row.id]); }
    };
    return h("tr", {
      class: [total ? "total" : "", row.id === data.picked && !total ? "picked" : "", row.dim ? "dim" : "", picks ? "picks" : ""].join(" "),
      tabindex: picks || (data.check && !total) ? 0 : null, "data-id": row.id, "aria-label": picks ? row.name : null,
      onclick: picks ? () => { if (!String(getSelection())) send({type: "pick", id: row.id}); } : null,
      onkeydown: keys},
      data.check ? h("td", {class: "tickcell"}, total ? null : tick([row.id], `Select ${row.name || "row"}`)) : null,
      data.columns.map(column => {
        const cell = row.c[column.k];
        const heat = cell && typeof cell === "object" && cell.h;
        return h("td", {class: [column.a === "r" ? "r" : "", column.kind ? `k-${column.kind}` : "", heat ? "heat" : "", cell && cell.act ? "cellact" : "", column.stick ? "stick" : "", column.wrap ? "wraps" : ""].join(" "),
          style: heat ? `--h:${heat}` : null, "data-tip": cell && typeof cell === "object" ? cell.tip : null,
          onclick: cell && cell.act ? event => { event.stopPropagation(); send({type: "cell", id: row.id, col: column.k}); } : null},
          drawCell(cell, column, row, send));
      }));
  };

  function draw() {
    const held = root.getRootNode().activeElement?.closest?.("tr")?.dataset.id;
    const top = root.querySelector(".scroll")?.scrollTop || 0, left = root.querySelector(".scroll")?.scrollLeft || 0;
    const shown = serverSort ? data.rows : sorted(data.rows, kept.sort);
    const ids = data.rows.map(row => row.id);
    const cells = [...data.rows, ...(data.total ? [{c: data.total}] : [])];
    const columns = data.columns.map(column => fitNumbers(column, cells.map(row => row.c[column.k]), `700 13px ${getComputedStyle(root).fontFamily}`));
    const least = columns.reduce((sum, column) => sum + (column.w || column.min || 110), data.check ? 34 : 0);
    const table = h("table", {style: `min-width:${least}px;--rh:${data.rh || 29}px`, "aria-label": data.label},
      h("colgroup", {}, data.check ? h("col", {style: "width:34px"}) : null,
        columns.map(column => h("col", {style: column.w ? `width:${column.w}px` : null}))),
      h("thead", {}, h("tr", {}, data.check ? h("th", {class: "tickcell"}, ids.length ? tick(ids, "Select all") : null) : null,
        data.columns.map(header))),
      h("tbody", {}, shown.map(row => line(row, false))),
      data.total ? h("tfoot", {}, line({id: "total", c: data.total}, true)) : null);
    const scroll = h("div", {class: "scroll", style: data.maxh ? `max-height:${data.maxh}px` : null}, table,
      data.more ? h("button", {type: "button", class: "more", onclick: () => send({type: "more"})}, data.more) : null);
    root.replaceChildren(scroll, data.rows.length ? "" : h("div", {class: "none"}, data.empty || "None"));
    scroll.scrollTop = top; scroll.scrollLeft = left;
    if (held) root.querySelector(`tr[data-id="${CSS.escape(held)}"]`)?.focus({preventScroll: true});
    root.querySelectorAll("td:not(.k-acts):not(.k-note)").forEach(cell => {
      cell.addEventListener("mouseenter", () => {
        if (!cell.dataset.tip && cell.scrollWidth > cell.clientWidth + 1) cell.dataset.tip = cell.textContent;
      });
    });
    if (data.more) {
      kept.watch?.disconnect();
      kept.watch = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting) && scroll.scrollTop > 0) { kept.watch.disconnect(); send({type: "more"}); }
      }, {root: scroll, rootMargin: "200px"});
      kept.watch.observe(root.querySelector(".more"));
    }
  }
  draw();
}
