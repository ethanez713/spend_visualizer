const NS = "http://www.w3.org/2000/svg";
const MINUS = "\u2212";

function build(make, tag, attrs, kids) {
  const node = make(tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "value") node.value = value;
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid instanceof Node ? kid : String(kid));
  }
  return node;
}
const h = (tag, attrs, ...kids) => build(t => document.createElement(t), tag, attrs, kids);
const s = (tag, attrs, ...kids) => build(t => document.createElementNS(NS, t), tag, attrs, kids);

const icon = (path, size = 14, width = 2) => {
  const node = s("svg", {width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": width, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", class: "icon"});
  for (const d of [].concat(path)) node.append(s("path", {d}));
  return node;
};
const CHECK = "M20 6 9 17l-5-5";
const CHEVRON = "m9 18 6-6-6-6";
const WARN = ["m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3", "M12 9v4", "M12 17h.01"];

const whole = v => (v < 0 ? MINUS : "") + Math.abs(Math.round(v)).toLocaleString("en-US");

/* What a mount keeps between calls: Streamlit calls the module again with new data. */
function mounted(parentElement) {
  let root = parentElement.querySelector(".root");
  if (!root) {
    root = h("div", {class: "root"});
    parentElement.append(root);
  }
  root._kept = root._kept || {};
  return [root, root._kept];
}

function tipOn(root) {
  if (root._tip) return root._tip;
  const box = h("div", {class: "tip", role: "status"});
  root.parentNode.append(box);
  const place = (x, y) => {
    const {width, height} = box.getBoundingClientRect();
    box.style.left = `${Math.max(4, Math.min(x + 12, innerWidth - width - 4))}px`;
    box.style.top = `${y + 16 + height > innerHeight ? y - height - 8 : y + 16}px`;
  };
  root._tip = {
    show(content, x, y) { box.replaceChildren(...[].concat(content)); box.classList.add("on"); place(x, y); },
    hide() { box.classList.remove("on"); },
  };
  root.addEventListener("mousemove", event => {
    const target = event.target.closest?.("[data-tip]");
    if (target) root._tip.show(target.dataset.tip.split("\n").map(line => h("div", {}, line)), event.clientX, event.clientY);
    else if (!event.target.closest?.("[data-scan]")) root._tip.hide();
  });
  root.addEventListener("focusin", event => {
    const target = event.target.closest?.("[data-tip]");
    if (!target || !target.matches(":focus-visible")) return;
    const at = target.getBoundingClientRect();
    root._tip.show(target.dataset.tip.split("\n").map(line => h("div", {}, line)), at.left, at.bottom - 12);
  });
  root.addEventListener("focusout", () => root._tip.hide());
  root.addEventListener("mouseleave", () => root._tip.hide());
  return root._tip;
}

const activate = act => ({
  onclick: act,
  onkeydown: event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); act(event); } },
});
