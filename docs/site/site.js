// Map: show the block that was clicked and light up the ones it deals with.
document.querySelectorAll(".map").forEach((map) => {
  const boxes = [...map.querySelectorAll("svg a")];
  const panels = [...map.querySelectorAll(".block")];
  const idOf = (box) => decodeURIComponent(box.getAttribute("href").slice(1));

  function show(id) {
    const chosen = boxes.find((box) => idOf(box) === id);
    const near = (chosen.dataset.near || "").split(" ");
    panels.forEach((panel) => panel.classList.toggle("show", panel.id === id));
    boxes.forEach((box) => {
      const on = idOf(box) === id;
      box.classList.toggle("on", on);
      box.classList.toggle("near", !on && near.includes(idOf(box)));
      if (on) box.setAttribute("aria-current", "true");
      else box.removeAttribute("aria-current");
    });
  }

  const known = (id) => panels.some((panel) => panel.id === id);
  const fromHash = () => decodeURIComponent(location.hash.slice(1));
  show(known(fromHash()) ? fromHash() : map.dataset.show);
  map.classList.add("js");

  map.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#"]');
    if (!link || !known(idOf(link))) return;
    event.preventDefault();
    history.replaceState(null, "", link.getAttribute("href"));
    show(idOf(link));
    map.querySelector(".show").firstElementChild.scrollIntoView({ block: "nearest" });
  });
  window.addEventListener("hashchange", () => known(fromHash()) && show(fromHash()));
});

// The domain map: three views, chosen by the address so that Back and shared links work.
document.querySelectorAll(".atlas").forEach((atlas) => {
  const blocks = [...atlas.querySelectorAll(".block")];
  const plays = [...atlas.querySelectorAll(".play")];
  const views = [...atlas.querySelectorAll(".view")];
  const all = document.getElementById("all");
  const targetOf = (link) => decodeURIComponent(link.getAttribute("href").slice(1));
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  let block = atlas.dataset.show;
  let play = plays[0].id;

  function show(id) {
    if (blocks.some((b) => b.id === id)) block = id;
    if (plays.some((p) => p.id === id)) play = id;
    const view = ["flows", "all"].includes(id) ? id : id === play ? "flows" : "one";
    views.forEach((v) => v.classList.toggle("show", v.id === view));
    blocks.forEach((b) => b.classList.toggle("show", b.id === block));
    plays.forEach((p) => p.classList.toggle("show", p.id === play));
    atlas.querySelectorAll(".views a, #flows > nav a").forEach((link) => {
      if ([view, play].includes(targetOf(link))) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
  }

  // The block that was clicked travels to the middle, so the eye can follow it.
  function travel(from) {
    const core = [...document.getElementById(block).querySelectorAll(".core")].find((c) => c.getBoundingClientRect().width);
    if (still.matches || !from || !core) return;
    const svg = core.ownerSVGElement;
    const to = core.getBoundingClientRect();
    const scale = svg.viewBox.baseVal.width / svg.getBoundingClientRect().width;
    const x = (from.left + from.width / 2 - to.left - to.width / 2) * scale;
    const y = (from.top + from.height / 2 - to.top - to.height / 2) * scale;
    core.animate([{ transform: `translate(${x}px, ${y}px)` }, { transform: "none" }], { duration: 320, easing: "ease-out" });
    [...svg.children].forEach((part) => part !== core && part.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 420 }));
  }

  // In the overview a click only lights up the neighbours; the link below opens the block.
  function pick(id) {
    const near = new Set();
    const drawing = all.querySelector(".overview");
    drawing.classList.add("picked");
    drawing.querySelectorAll("[data-ends]").forEach((line) => {
      const ends = line.dataset.ends.split(" ");
      line.classList.toggle("lit", ends.includes(id));
      if (ends.includes(id)) ends.forEach((end) => near.add(end));
    });
    all.querySelectorAll(".overview a, .every a").forEach((link) => {
      const on = targetOf(link) === id;
      link.classList.toggle("on", on);
      link.classList.toggle("near", !on && near.has(targetOf(link)));
      if (on) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
    const panel = document.getElementById(id);
    const name = document.createElement("h3");
    name.textContent = panel.querySelector("h2").firstChild.textContent;
    const job = document.createElement("p");
    job.textContent = panel.querySelector("dd").textContent;
    const more = document.createElement("a");
    more.href = `#${id}`;
    more.textContent = "看它和谁来往";
    all.querySelector(".brief").replaceChildren(name, job, more);
  }

  const known = (id) => [...blocks, ...plays, ...views].some((part) => part.id === id);
  const fromHash = () => decodeURIComponent(location.hash.slice(1));
  atlas.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    event.preventDefault();
    const id = targetOf(link);
    if (link.closest(".overview, .every")) return pick(id);
    const from = link.closest(".around") && link.getBoundingClientRect();
    history.pushState(null, "", `#${id}`);
    show(id);
    if (link.closest("nav")) return;
    // The link that was followed is hidden now, so move the keyboard to the new heading.
    const heading = document.getElementById(id).querySelector("h2");
    heading.focus({ preventScroll: true });
    if (!from) heading.scrollIntoView({ block: "nearest" });
    else if (heading.getBoundingClientRect().top < 0) heading.scrollIntoView();
    travel(from);
  });
  window.addEventListener("popstate", () => show(known(fromHash()) ? fromHash() : atlas.dataset.show));

  plays.forEach((panel) => {
    const texts = [...panel.querySelectorAll("li")];
    const [back, next] = panel.querySelectorAll("button");
    let step = 1;

    function go(n, moving) {
      step = Math.min(Math.max(n, 1), texts.length);
      texts.forEach((text, i) => text.classList.toggle("now", i + 1 === step));
      panel.querySelectorAll(".step").forEach((arrow) => {
        arrow.classList.toggle("past", Number(arrow.dataset.n) < step);
        arrow.classList.toggle("now", Number(arrow.dataset.n) === step);
      });
      panel.querySelectorAll(".who").forEach((who) => {
        who.classList.toggle("now", who.dataset.steps.split(" ").includes(String(step)));
      });
      back.disabled = step === 1;
      next.disabled = step === texts.length;
      if (moving && document.activeElement.disabled) (back.disabled ? next : back).focus();
      panel.querySelector(".count").textContent = `${step} / ${texts.length}`;
      if (!moving) return;
      panel.querySelector("[role=status]").textContent = `第 ${step} 步。${texts[step - 1].textContent}`;
      const dot = panel.querySelector(".step.now .dot");
      if (still.matches || !dot) return;
      dot.classList.add("go");
      const start = `translateX(${dot.dataset.from}px)`;
      dot.animate([{ transform: start }, { transform: "none" }], { duration: 600, easing: "ease-in-out" }).onfinish = () => dot.classList.remove("go");
    }

    panel.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      const text = event.target.closest("li");
      if (button) go(step + Number(button.dataset.go), true);
      else if (text) go(texts.indexOf(text) + 1, true);
    });
    panel.addEventListener("keydown", (event) => {
      const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!move) return;
      event.preventDefault();
      go(step + move, true);
    });
    panel.querySelector(".keys").hidden = false;
    go(1, false);
  });

  show(known(fromHash()) ? fromHash() : atlas.dataset.show);
  atlas.classList.add("js");
});

// Search: every word typed must appear; titles count more than text.
const results = document.getElementById("results");
if (results && window.SEARCH) {
  const input = document.querySelector("input[name=q]");
  const count = document.getElementById("count");
  const LIMIT = 40;

  // Text nodes only, so nothing from the index or the query is read as HTML.
  function marked(parent, text, words) {
    const pattern = words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    text.split(new RegExp(`(${pattern})`, "gi")).forEach((piece, i) => {
      if (i % 2) parent.appendChild(document.createElement("mark")).textContent = piece;
      else parent.append(piece);
    });
  }

  function search() {
    const words = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    results.replaceChildren();
    if (!words.length) return void (count.textContent = "");
    const found = [];
    window.SEARCH.forEach(([url, page, title, text]) => {
      const head = title.toLowerCase();
      const body = text.toLowerCase();
      const where = page.toLowerCase();
      if (!words.every((w) => head.includes(w) || body.includes(w) || where.includes(w))) return;
      let score = 0;
      words.forEach((w) => {
        if (head === w || head.startsWith(`${w}（`)) score += 40;
        if (head.includes(w)) score += 20;
        if (where.includes(w)) score += 5;
        score += Math.min(body.split(w).length - 1, 5);
      });
      found.push({ url, page, title, text, score, at: body.indexOf(words.find((w) => body.includes(w))) });
    });
    found.sort((a, b) => b.score - a.score);
    count.textContent = found.length > LIMIT ? `${found.length} 处，列出前 ${LIMIT} 处` : `${found.length} 处`;
    found.slice(0, LIMIT).forEach(({ url, page, title, text, at }) => {
      const item = results.appendChild(document.createElement("li"));
      const link = item.appendChild(document.createElement("a"));
      link.href = url;
      marked(link, title, words);
      if (page !== title) item.appendChild(document.createElement("small")).textContent = page;
      const start = Math.max(0, at - 30);
      const snippet = item.appendChild(document.createElement("p"));
      marked(snippet, (start ? "…" : "") + text.slice(start, start + 110) + (text.length > start + 110 ? "…" : ""), words);
    });
  }

  input.value = new URLSearchParams(location.search).get("q") || "";
  input.addEventListener("input", () => {
    history.replaceState(null, "", `?q=${encodeURIComponent(input.value)}`);
    search();
  });
  input.form.addEventListener("submit", (event) => event.preventDefault());
  search();
}
