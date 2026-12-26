// Everything here only adds to pages that are complete without it.
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const targetOf = (link) => decodeURIComponent(link.getAttribute("href").slice(1));
const fromHash = () => decodeURIComponent(location.hash.slice(1));

function mark(link, on) {
  if (on) link.setAttribute("aria-current", "true");
  else link.removeAttribute("aria-current");
}

// The overview: show what the box that was clicked does.
$$(".map").forEach((map) => {
  const boxes = $$("svg a", map);
  const panels = $$(".block", map);
  const known = (id) => panels.some((panel) => panel.id === id);

  function show(id) {
    panels.forEach((panel) => panel.classList.toggle("show", panel.id === id));
    boxes.forEach((box) => {
      const on = targetOf(box) === id;
      box.classList.toggle("on", on);
      mark(box, on);
    });
  }

  show(known(fromHash()) ? fromHash() : map.dataset.show);
  map.classList.add("js");
  if (known(fromHash())) map.scrollIntoView({ block: "center" });
  map.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    event.preventDefault();
    history.replaceState(null, "", link.getAttribute("href"));
    show(targetOf(link));
    map.querySelector(".show").scrollIntoView({ block: "nearest" });
  });
  window.addEventListener("hashchange", () => known(fromHash()) && show(fromHash()));
});

// The modules in three views, chosen by the address so that Back and shared links work.
const still = window.matchMedia("(prefers-reduced-motion: reduce)");
$$(".atlas").forEach((atlas) => {
  const views = $$(".view", atlas);
  const blocks = $$(".block", atlas);
  const plays = $$(".play", atlas);
  const all = document.getElementById("all");
  const known = (id) => [...views, ...blocks, ...plays].some((part) => part.id === id);
  let block = atlas.dataset.show;
  let play = plays[0].id;

  function show() {
    const id = known(fromHash()) ? fromHash() : atlas.dataset.show;
    if (blocks.some((part) => part.id === id)) block = id;
    if (plays.some((part) => part.id === id)) play = id;
    const view = document.getElementById(id).closest(".view").id;
    views.forEach((part) => part.classList.toggle("show", part.id === view));
    blocks.forEach((part) => part.classList.toggle("show", part.id === block));
    plays.forEach((part) => part.classList.toggle("show", part.id === play));
    $$(".views a, .chips a", atlas).forEach((link) => mark(link, [view, block, play].includes(targetOf(link))));
  }

  // The module that was clicked travels to the middle, so the eye can follow it.
  function travel(from) {
    const core = $$(".core", document.getElementById(block)).find((part) => part.getBoundingClientRect().width);
    if (still.matches || !core) return;
    const svg = core.ownerSVGElement;
    const to = core.getBoundingClientRect();
    const scale = svg.viewBox.baseVal.width / svg.getBoundingClientRect().width;
    const x = (from.left + from.width / 2 - to.left - to.width / 2) * scale;
    const y = (from.top + from.height / 2 - to.top - to.height / 2) * scale;
    core.animate([{ transform: `translate(${x}px, ${y}px)` }, { transform: "none" }], { duration: 320, easing: "ease-out" });
    [...svg.children].forEach((part) => part !== core && part.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 420 }));
  }

  // Among all modules a click lights up the ones it deals with; the link in the note opens it.
  function pick(id) {
    const near = new Set();
    all.classList.add("picked");
    $$("[data-ends]", all).forEach((line) => {
      const ends = line.dataset.ends.split(" ");
      line.classList.toggle("lit", ends.includes(id));
      if (ends.includes(id)) ends.forEach((end) => near.add(end));
    });
    $$(".whole a, .every a", all).forEach((link) => {
      const on = targetOf(link) === id;
      link.classList.toggle("on", on);
      link.classList.toggle("near", !on && near.has(targetOf(link)));
      mark(link, on);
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

  atlas.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    event.preventDefault();
    if (link.closest(".whole, .every")) return pick(targetOf(link));
    const from = link.closest(".around") && link.getBoundingClientRect();
    history.pushState(null, "", link.getAttribute("href"));
    show();
    if (link.closest("nav")) return;
    // The link that was followed is hidden now, so move the keyboard to the new heading.
    const heading = document.getElementById(block).querySelector("h2");
    heading.focus({ preventScroll: true });
    if (!from) heading.scrollIntoView({ block: "nearest" });
    else if (heading.getBoundingClientRect().top < 0) heading.scrollIntoView();
    if (from) travel(from);
  });
  window.addEventListener("popstate", show);
  show();
  atlas.classList.add("js");
});

// One flow, step by step: the step being read stands out in the drawing and in the list.
$$(".play").forEach((panel) => {
  const list = panel.querySelector("ol");
  const texts = $$("li", list);
  const [back, next] = $$("button", panel);
  let step = 1;

  function go(n, moving = true) {
    step = Math.min(Math.max(n, 1), texts.length);
    texts.forEach((text, i) => text.classList.toggle("now", i + 1 === step));
    $$(".step", panel).forEach((arrow) => {
      arrow.classList.toggle("past", Number(arrow.dataset.n) < step);
      arrow.classList.toggle("now", Number(arrow.dataset.n) === step);
    });
    $$(".who", panel).forEach((who) => who.classList.toggle("now", who.dataset.steps.split(" ").includes(String(step))));
    back.disabled = step === 1;
    next.disabled = step === texts.length;
    panel.querySelector(".count").textContent = `${step} / ${texts.length}`;
    if (!moving) return;
    // A button that has just been disabled drops the keyboard.
    if (document.activeElement.disabled) (back.disabled ? next : back).focus();
    texts[step - 1].scrollIntoView({ block: "nearest" });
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
    const arrow = event.target.closest(".step");
    if (button) go(step + Number(button.dataset.go));
    else if (text) go(texts.indexOf(text) + 1);
    else if (arrow) {
      list.focus({ preventScroll: true });
      go(Number(arrow.dataset.n));
    }
  });
  panel.addEventListener("keydown", (event) => {
    const move = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[event.key];
    if (!move || event.ctrlKey || event.metaKey || event.altKey) return;
    event.preventDefault();
    go(step + move);
  });
  // The arrow keys work once the list has the keyboard, by Tab or by a click on a step.
  list.tabIndex = 0;
  panel.querySelector(".keys").hidden = false;
  go(1, false);
});

// The list beside a long text follows the reading, and opens only the chapter being read.
$$(".with-side").forEach((page) => {
  const side = page.querySelector(".side");
  const links = $$('a[href^="#"]', side);
  if (!links.length) return;
  const heads = links.map((link) => document.getElementById(targetOf(link)));
  let waiting = false;

  function follow() {
    waiting = false;
    let now = heads.findLastIndex((head) => head.getBoundingClientRect().top < 120);
    if (innerHeight + scrollY >= document.documentElement.scrollHeight - 4) now = heads.length - 1;
    links.forEach((link, i) => mark(link, i === now));
    $$(".long .side > ul > li").forEach((item) => item.classList.toggle("open", item.contains(links[now])));
    if (now < 0) return;
    const [link, frame] = [links[now].getBoundingClientRect(), side.getBoundingClientRect()];
    if (link.top < frame.top || link.bottom > frame.bottom) side.scrollTop += link.top - frame.top - frame.height / 2;
  }

  page.classList.add("js");
  follow();
  window.addEventListener("scroll", () => {
    if (!waiting) requestAnimationFrame(follow);
    waiting = true;
  }, { passive: true });
  const fold = page.querySelector(".side-fold");
  fold.addEventListener("click", (event) => event.target.closest("a") && (fold.open = false));
});

// Commands have a button that copies them; a click on a path or an interface copies it too.
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // Browsers may not allow it on pages opened from a file.
    const area = document.body.appendChild(document.createElement("textarea"));
    area.value = text;
    area.select();
    document.execCommand("copy");
    area.remove();
  }
}
$$("main pre").forEach((pre) => {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "复制";
  button.addEventListener("click", async () => {
    await copy(pre.querySelector("code").textContent);
    button.textContent = "已复制";
    setTimeout(() => (button.textContent = "复制"), 1400);
  });
  pre.append(button);
});
$$("main code").filter((code) => !code.closest("pre, a")).forEach((code) => {
  code.title = "点一下复制";
  code.addEventListener("click", async () => {
    if (getSelection().toString()) return;
    await copy(code.textContent);
    code.classList.add("copied");
    setTimeout(() => code.classList.remove("copied"), 1400);
  });
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.target.closest("input")) return;
  event.preventDefault();
  document.querySelector("input[name=q]").focus();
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
    count.textContent = !found.length ? "没找到。换个词，或少写几个词再试。" : found.length > LIMIT ? `找到 ${found.length} 处，列出前 ${LIMIT} 处` : `找到 ${found.length} 处`;
    found.slice(0, LIMIT).forEach(({ url, page, title, text, at }) => {
      const item = results.appendChild(document.createElement("li"));
      const link = item.appendChild(document.createElement("a"));
      link.href = url;
      marked(link, title, words);
      if (page !== title) item.appendChild(document.createElement("small")).textContent = page;
      const start = Math.max(0, at - 30);
      const snippet = item.appendChild(document.createElement("p"));
      marked(snippet, (start ? "……" : "") + text.slice(start, start + 110) + (text.length > start + 110 ? "……" : ""), words);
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
