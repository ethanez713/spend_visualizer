/* The Review card: one shop, the budget lines it could go to, and the keys that settle it. */
const typing = event => event.composedPath().some(node => node.matches?.("input, select, textarea, [contenteditable=true], [role=dialog]"))
  || document.querySelector("[role=dialog]");

export default function ({parentElement, data, setTriggerValue}) {
  const [root, kept] = mounted(parentElement);
  tipOn(root);
  if (kept.shop !== data.shop || kept.turn !== data.turn) {
    Object.assign(kept, {shop: data.shop, turn: data.turn, choice: data.now, other: null, same: true, sign: true});
  }
  kept.busy = false;
  // The keys stay live while the page redraws, so a second press must not settle the next shop.
  const send = event => {
    if (kept.busy) return;
    kept.busy = true;
    setTimeout(() => { kept.busy = false; }, 6000);
    setTriggerValue("event", event);
  };
  const accept = () => send({type: "accept", shop: data.shop, choice: kept.choice, same: kept.same && data.rules, sign: kept.sign});
  const choose = value => { kept.choice = value; draw(); };

  const box = (name, label, off) => h("label", {class: "tickbox"}, h("input", {type: "checkbox", checked: kept[name] && !off, disabled: off,
    onchange: event => { kept[name] = event.target.checked; draw(); }}), h("i", {}, kept[name] && !off ? icon(CHECK, 11, 3) : null), label);

  function draw() {
    const label = value => data.labels[value] ?? value;
    const buttons = data.choices.map((value, i) => h("button", {type: "button", class: `line-choice ${kept.choice === value ? "on" : ""}`,
      "aria-pressed": String(kept.choice === value), onclick: () => choose(value)}, h("kbd", {}, i + 1), value === data.out ? "Leave out of budget" : label(value)));
    const listed = data.choices.includes(kept.choice);
    const other = h("span", {class: `line-choice other ${listed ? "" : "on"}`}, h("kbd", {}, "/"),
      h("input", {list: "budget-lines", placeholder: "Other", "aria-label": "Other budget line", value: listed ? "" : label(kept.choice),
        onkeydown: event => { if (event.key === "Escape") event.target.blur(); if (event.key === "Enter") event.target.blur(); },
        onchange: event => {
          const typed = event.target.value.trim().toLowerCase();
          const hit = data.options.find(option => label(option).toLowerCase() === typed) || data.options.find(option => typed && label(option).toLowerCase().startsWith(typed));
          choose(hit || data.now);
        }}), h("datalist", {id: "budget-lines"}, data.options.map(option => h("option", {value: label(option)}))));
    const top = Math.max(1e-9, ...data.spark);
    const moving = kept.choice !== data.now;
    root.replaceChildren(h("div", {class: "pad"},
      h("div", {class: "padhead"},
        h("div", {class: "who"}, h("h2", {}, data.name), h("div", {class: "small"}, data.descriptor)),
        data.facts.map(([value, name]) => h("div", {class: "fact"}, h("b", {}, value), h("span", {}, name))),
        h("span", {class: "spark", role: "img", "aria-label": `Spending in the last ${data.spark.length} months`}, data.spark.map((v, i) =>
          h("i", {class: i === data.spark.length - 1 ? "now" : "", style: `height:${Math.max(v > 0 ? 4 : 1.5, v / top * 100)}%`})))),
      h("div", {class: "choices", role: "group", "aria-label": "Budget line"}, buttons, other),
      h("div", {class: "padfoot"},
        box("same", data.rules ? "Same for new charges here" : "No shop name to make a rule from", !data.rules), box("sign", data.sign),
        h("button", {type: "button", class: "accept", onclick: accept}, kept.sign ? "Accept" : "Save only"),
        h("button", {type: "button", class: "skip", onclick: () => send({type: "skip"})}, "Skip"),
        h("span", {class: "small hint"}, "Enter accept, S skip, Z undo, \u2191 \u2193 shop")),
      data.notes.concat(moving ? [`Moves from ${label(data.now)} to ${label(kept.choice)}`] : []).map(note => h("div", {class: "small"}, note))));
  }
  draw();

  if (kept.listen) document.removeEventListener("keydown", kept.listen);
  kept.listen = event => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || typing(event)) return;
    const onControl = event.composedPath()[0].closest?.("button, a, summary, [role=button], [role=radio]");
    const key = event.key.toLowerCase(), number = Number(event.key);
    if (number >= 1 && number <= data.choices.length) choose(data.choices[number - 1]);
    else if (key === "/") root.querySelector(".other input").focus();
    else if (key === "enter" && !onControl) accept();
    else if (key === "s") send({type: "skip"});
    else if (key === "z") send({type: "undo"});
    else if (key === "arrowdown" || key === "arrowup") send({type: "move", by: key === "arrowdown" ? 1 : -1});
    else return;
    event.preventDefault();
  };
  document.addEventListener("keydown", kept.listen);
  return () => { document.removeEventListener("keydown", kept.listen); kept.listen = null; };
}
