export default function ({parentElement, data, setTriggerValue}) {
  const [root] = mounted(parentElement);
  tipOn(root);
  const n = data.figures.length;
  root.replaceChildren(h("div", {class: "strip"}, h("div", {class: `figures ${n > 4 ? "many" : ""} ${n % 2 ? "odd" : ""}`, style: `--n:${n};--half:${Math.ceil(n / 2)}`,
    role: "group", "aria-label": data.label}, data.figures.map(figure => {
    const go = figure.act ? {...activate(() => setTriggerValue("event", {type: "pick", id: figure.act})), role: "link", tabindex: 0} : {};
    return h("div", {class: `figure ${figure.act ? "link" : ""}`, "data-tip": figure.tip, ...go},
      h("div", {class: "label"}, figure.label),
      h("div", {class: "amount"}, h("b", {}, figure.value), figure.note ? h("span", {class: figure.t || ""}, figure.note) : null));
  }))));
}
