// Item search, chart hover, and keeping every page live without a reload.

const POLL_MS = 15000;
// Countdowns ("ends in 2d 3h") move without any data changing, so redraw now and then.
const FORCE_REDRAW_MS = 5 * 60 * 1000;

function setUpItemSearch() {
  const list = document.getElementById("item-options");
  if (!list) return;
  let timer;
  document.querySelectorAll("[data-item-search]").forEach((input) => {
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const query = input.value.trim();
        if (query.length < 2) return;
        const response = await fetch(`/api/items?q=${encodeURIComponent(query)}`);
        if (!response.ok) return;
        const items = await response.json();
        list.replaceChildren(
          ...items.map((item) => {
            const option = document.createElement("option");
            option.value = item.name;
            option.label = item.category;
            return option;
          }),
        );
      }, 150);
    });
  });
}

function setUpChart(wrap) {
  const svg = wrap.querySelector("svg");
  const hit = wrap.querySelector(".hit");
  const cross = wrap.querySelector(".cross");
  const tooltip = wrap.querySelector(".tooltip");
  const rows = JSON.parse(wrap.querySelector("script").textContent);

  const nearest = (x) =>
    rows.reduce((best, row) => (Math.abs(row.x - x) < Math.abs(best.x - x) ? row : best));

  hit.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const scale = svg.viewBox.baseVal.width / box.width;
    const row = nearest((event.clientX - box.left) * scale);

    cross.removeAttribute("hidden");
    cross.setAttribute("x1", row.x);
    cross.setAttribute("x2", row.x);

    tooltip.replaceChildren();
    const heading = document.createElement("b");
    heading.textContent = row.day;
    tooltip.append(heading);
    row.lines.forEach((text) => {
      const line = document.createElement("div");
      line.textContent = text;
      tooltip.append(line);
    });

    tooltip.hidden = false;
    const left = row.x / scale;
    const flip = left + tooltip.offsetWidth + 16 > box.width;
    tooltip.style.left = `${flip ? left - tooltip.offsetWidth - 10 : left + 10}px`;
  });

  hit.addEventListener("pointerleave", () => {
    cross.setAttribute("hidden", "");
    tooltip.hidden = true;
  });
}

function setUpPage() {
  setUpItemSearch();
  document.querySelectorAll("[data-chart]").forEach(setUpChart);
}

// Redrawing must never cost the operator what they are doing on the page.
const activity = { editing: false, hovering: false };
// A form holding unsaved work. One that saves on each click never does.
const EDITED_FORM = "main form:not([data-autosave])";

function isBusy() {
  const focused = document.activeElement;
  return (
    activity.editing ||
    activity.hovering ||
    // A section the page itself opened is no sign of anyone reading it; one opened by hand is.
    document.querySelector("main details[open]:not([data-keeps-live])") !== null ||
    (focused !== null && focused.closest(EDITED_FORM) !== null)
  );
}

async function redraw() {
  const response = await fetch(location.href, { headers: { "X-Live": "1" } });
  if (!response.ok) return false;
  const fresh = new DOMParser().parseFromString(await response.text(), "text/html");
  const main = fresh.querySelector("main");
  if (!main) return false;
  document.querySelector("main").replaceChildren(...main.childNodes);
  setUpPage();
  return true;
}

function showStatus(text) {
  const status = document.getElementById("live-status");
  if (status) status.textContent = text;
}

async function fetchLive() {
  try {
    const response = await fetch("/api/live");
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

async function keepCurrent(data, state) {
  if (state.shown === null) state.shown = data.version;
  const stale = Date.now() - state.lastRedraw > FORCE_REDRAW_MS;
  if (data.version === state.shown && !stale) {
    showStatus("Live");
    return;
  }
  if (isBusy()) {
    showStatus(activity.editing ? "Live · paused while you edit" : "Live · update waiting");
    return;
  }
  if (await redraw()) {
    state.shown = data.version;
    state.lastRedraw = Date.now();
    showStatus("Live");
  }
}

// Opening a listing marks its row at once, as the server will on the next redraw, so a run
// of links opened in new tabs shows each one as it goes rather than one poll later.
function markOpened(event) {
  if (event.type === "auxclick" && event.button !== 1) return;
  const link = event.target.closest('a[href^="/listings/"][href$="/open"]');
  if (!link) return;
  const row = link.closest("tr");
  if (row) row.classList.add("visited");
  if (link.nextElementSibling?.classList.contains("visited-mark")) return;
  const mark = document.createElement("span");
  mark.className = "visited-mark";
  mark.title = "You opened this listing";
  mark.textContent = "✓ seen";
  link.after(" ", mark);
}

// A checkbox in a `data-autosave` form saves as it is clicked, without a page load. One that
// could not be saved goes back to what the server still has.
async function autosave(event) {
  const box = event.target;
  const form = box.closest("form[data-autosave]");
  if (!form) return;
  const body = new URLSearchParams(new FormData(form));
  box.disabled = true;
  let saved = false;
  try {
    // The answer is a redirect to a page already on screen, so it is not followed.
    const response = await fetch(form.action, { method: "POST", body, redirect: "manual" });
    saved = response.ok || response.type === "opaqueredirect";
  } catch (error) {
    // Offline, usually. The page says "Not saved" below; the reason goes to the console.
    console.warn("Autosave failed:", error);
  }
  box.disabled = false;
  if (!saved) {
    box.checked = !box.checked;
    showStatus("Not saved");
  }
}

function setUpLive() {
  // A flash message belongs to the action that caused it, not to every redraw after it.
  const url = new URL(location.href);
  if (url.searchParams.has("message") || url.searchParams.has("error")) {
    url.searchParams.delete("message");
    url.searchParams.delete("error");
    history.replaceState(null, "", url);
  }

  document.addEventListener("input", (event) => {
    if (event.target.closest(EDITED_FORM)) activity.editing = true;
  });
  document.addEventListener("change", autosave);
  document.addEventListener("pointerover", (event) => {
    activity.hovering = event.target.closest("[data-chart]") !== null;
  });
  document.addEventListener("click", markOpened);
  document.addEventListener("auxclick", markOpened);

  const state = { shown: null, lastRedraw: Date.now() };

  const poll = async () => {
    if (document.hidden) return;
    const data = await fetchLive();
    if (!data) {
      showStatus("Offline");
      return;
    }
    await keepCurrent(data, state);
  };

  poll();
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) poll();
  });
}

setUpPage();
setUpLive();
