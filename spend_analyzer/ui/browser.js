/* The viewer's light or dark choice, kept where Streamlit keeps it: in the browser, one entry for each path. */
function copyButton(root, data) {
  const button = h("button", {type: "button", class: "copy", onclick: async () => {
    try { await navigator.clipboard.writeText(data.copy); }
    catch {  // no clipboard access on a plain http address other than this machine
      const box = h("textarea", {value: data.copy, readonly: true, style: "position:fixed;opacity:0"});
      root.append(box); box.select(); document.execCommand("copy"); box.remove();
    }
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = data.name; }, 1500);
  }}, data.name);
  root.replaceChildren(button);
}

/* On a phone the page list lies over the page, so a choice made in it closes it. */
function closeAfterChoice(root) {
  if (root.dataset.closes) return;
  root.dataset.closes = "1";
  const list = root.getRootNode().host.closest('[data-testid="stSidebar"]');
  list.addEventListener("click", event => {
    if (innerWidth < 768 && event.composedPath().some(e => e.tagName === "A")) list.querySelector('[data-testid="stSidebarCollapseButton"] button')?.click();
  });
}

const saved = path => `stActiveTheme-${path}-v2`;

export default function ({parentElement, data}) {
  const [root] = mounted(parentElement);
  if (data.copy !== undefined) return copyButton(root, data);
  if (data.drawer) return closeAfterChoice(root);
  let now = "System";
  try { now = JSON.parse(localStorage.getItem(saved(location.pathname))) || "System"; } catch { /* private mode */ }
  root.replaceChildren(h("div", {class: "pickone", role: "radiogroup", "aria-label": "Theme"},
    [["System", "Auto"], ["Light", "Light"], ["Dark", "Dark"]].map(([value, name]) => h("button", {
      type: "button", role: "radio", "aria-checked": String(value === now), class: value === now ? "on" : "",
      onclick: () => {
        for (const path of data.paths) localStorage.setItem(saved(path), JSON.stringify(value));
        location.reload();
      }}, name))));
}
