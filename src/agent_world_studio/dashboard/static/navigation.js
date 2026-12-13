// Preserve the position in a long scenario list when HTMX replaces the inspector.
let listScroll = 0;
let focusSelector;

document.addEventListener("htmx:beforeSwap", (event) => {
  if (event.detail.target?.id !== "inspection") return;
  const list = event.detail.target.querySelector(".scenario-list");
  listScroll = list.scrollTop;
  const active = document.activeElement;
  if (list.contains(active)) {
    focusSelector = ".scenario-list [aria-current]";
  } else if (active.closest(".tabs")) {
    focusSelector = ".tabs [aria-current]";
  } else {
    focusSelector = null;
  }
});

document.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail.target?.id !== "inspection") return;
  const inspector = document.getElementById("inspection");
  if (!inspector) return;
  inspector.querySelector(".scenario-list").scrollTop = listScroll;
  if (focusSelector) inspector.querySelector(focusSelector)?.focus({preventScroll: true});
});

document.addEventListener("keydown", (event) => {
  const row = event.target.closest(".scenario-list a");
  if (!row || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const next = event.key === "ArrowDown" ? row.nextElementSibling :
    event.key === "ArrowUp" ? row.previousElementSibling : null;
  if (next) {
    event.preventDefault();
    next.focus();
  }
});

function chooseCheck(id) {
  const select = document.querySelector("#choose-check");
  if (!select) return;
  select.value = id;
  for (const record of document.querySelectorAll("[data-record]")) {
    record.hidden = record.dataset.record !== id;
  }
  for (const button of document.querySelectorAll("[data-check]")) {
    button.setAttribute("aria-current", button.dataset.check === id);
  }
}

let reviewState;
function initializeReview() {
  const first = document.querySelector("[data-record]");
  if (first) chooseCheck(first.dataset.record);
  if (!reviewState?.poll) {
    document.querySelector(".entries [aria-current=true]")?.scrollIntoView({block: "nearest"});
  }
}

initializeReview();
document.addEventListener("change", (event) => {
  if (event.target.id === "baseline") location.assign(event.target.value);
  if (event.target.id === "choose-check") chooseCheck(event.target.value);
});

function showPanel(name) {
  const review = document.querySelector(".review");
  if (!review) return;
  review.classList.toggle("show-list", name === "list");
  review.classList.toggle("show-grade", name === "grade");
}

function toggleTools() {
  const calls = [...document.querySelectorAll(".tools details")];
  const expand = calls.some(call => !call.open);
  for (const call of calls) call.open = expand;
}

document.addEventListener("toggle", (event) => {
  if (event.target.matches(".tools details")) {
    document.querySelector("#toggle").textContent =
      document.querySelector(".tools details:not([open])") ? "Expand tools" : "Collapse tools";
  }
}, true);

function exportReport() {
  const report = document.querySelector("#failure-report");
  const rows = [...report.querySelectorAll(".line")].map(row => {
    const label = row.querySelector(".grow");
    return "## " + label.firstChild.textContent + "\n\n" + label.querySelector("small").textContent;
  });
  const content = ["# Failure report", document.querySelector(".page header p").textContent,
    report.querySelector("p").textContent, ...rows].join("\n\n");
  const download = document.createElement("a");
  download.href = URL.createObjectURL(new Blob([content], {type: "text/markdown"}));
  download.download = "failure-report.md";
  download.click();
  setTimeout(() => URL.revokeObjectURL(download.href), 1000);
}

document.addEventListener("click", (event) => {
  const target = event.target;
  for (const picker of document.querySelectorAll(".bar details[open]")) {
    if (!picker.contains(target) || target.closest("a")) picker.open = false;
  }
  if (target.closest(".theme")) {
    root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
    themePreference(root.dataset.theme);
  }
  const check = target.closest("[data-check]");
  if (check) chooseCheck(check.dataset.check);
  const action = target.closest("[data-action]")?.dataset.action;
  if (action === "keys") document.querySelector("#shortcuts").showModal();
  if (action === "close" && target.closest("dialog")) {
    event.preventDefault();
    event.stopPropagation();
    target.closest("dialog").close();
  }
  if (action === "tools") toggleTools();
  if (action === "answer") document.querySelector(".avatar.final")?.scrollIntoView({block: "start"});
  if (action === "export") exportReport();
  if (["list", "grade", "back"].includes(action)) showPanel(action);
}, true);

document.addEventListener("close", (event) => {
  if (event.target.id === "review-dialog") event.target.replaceChildren();
}, true);

document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || document.querySelector("dialog[open]")) return;
  if (event.key === "Escape") {
    document.querySelectorAll(".bar details[open]").forEach(picker => picker.open = false);
    if (document.querySelector(".trace")) showPanel("back");
    return;
  }
  if (!document.querySelector(".review") || event.target.closest("input,select,textarea,details[open]")) return;
  const key = event.key.toLowerCase();
  if (key === "/") {
    showPanel("list");
    document.querySelector("#trace-search").focus();
  } else if (key === "arrowup" || key === "arrowdown") {
    document.querySelector(key === "arrowup" ? '[data-step="-1"]' : '[data-step="1"]')?.click();
  } else if (key === "t") toggleTools();
  else if (key === "f") document.querySelector('[data-action="answer"]')?.click();
  else return;
  event.preventDefault();
});

// A polling response must not dismiss a dialog, replace a query in progress,
// or reset an expanded receipt while someone is reading it.
document.addEventListener("htmx:beforeSwap", (event) => {
  const id = event.detail.target?.id;
  if (id === "review-dialog" && !event.detail.serverResponse.includes('id="evidence"')) {
    event.detail.shouldSwap = false;
    location.assign(event.detail.xhr.responseURL);
    return;
  }
  if (id !== "workspace" && id !== "evaluation-progress") return;
  const poll = id === "evaluation-progress";
  if (poll && document.querySelector("dialog[open], .bar details[open], #trace-search:focus")) {
    event.detail.shouldSwap = false;
    return;
  }
  const review = document.querySelector(".review");
  reviewState = {
    list: document.querySelector(".entries")?.scrollTop,
    mode: review?.className,
    searching: document.activeElement?.id === "trace-search",
    poll,
    trace: document.querySelector(".trace")?.dataset.trace,
    scroll: [".thread", ".grade", "#main"].map(s => document.querySelector(s)?.scrollTop),
    opened: [...document.querySelectorAll(".review details")].map(d => d.open),
  };
});

document.addEventListener("htmx:afterSwap", (event) => {
  const id = event.detail.target?.id;
  if (id === "review-dialog") document.querySelector("#review-dialog").showModal();
  if (id === "workspace" || id === "evaluation-progress") {
    const state = reviewState;
    const review = document.querySelector(".review");
    if (state && review) {
      review.querySelector(".entries").scrollTop = state.list || 0;
      if (state.searching) showPanel("list");
      if (state.poll && state.trace && state.trace === review.querySelector(".trace")?.dataset.trace) {
        review.className = state.mode;
        review.querySelectorAll("details").forEach((d, i) => d.open = state.opened[i] ?? d.open);
      }
    }
    if (state?.poll) {
      [".thread", ".grade", "#main"].forEach((selector, i) => {
        const pane = document.querySelector(selector);
        if (pane) pane.scrollTop = state.scroll[i] || 0;
      });
    }
  }
  initializeReview();
  reviewState = null;
});
