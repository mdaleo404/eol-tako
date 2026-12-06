document.documentElement.classList.replace("no-js", "js");

const THEME_KEY = "eol-tako-theme";
const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

function currentTheme() {
  const explicit = document.documentElement.dataset.theme;
  if (explicit === "light" || explicit === "dark") {
    return explicit;
  }
  return darkQuery.matches ? "dark" : "light";
}

function syncThemeToggles() {
  const dark = currentTheme() === "dark";
  document.querySelectorAll("[data-theme-toggle]").forEach((toggle) => {
    if (!(toggle instanceof HTMLButtonElement)) {
      return;
    }
    toggle.setAttribute("aria-checked", String(dark));
    toggle.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
    toggle.title = dark ? "Switch to light theme" : "Switch to dark theme";
    const label = toggle.querySelector("[data-theme-label]");
    if (label) {
      label.textContent = dark ? "Dark mode" : "Light mode";
    }
  });
}

document.querySelectorAll("[data-theme-toggle]").forEach((toggle) => {
  toggle.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {
      // Storage can be unavailable; the theme still applies for this page.
    }
    syncThemeToggles();
  });
});

darkQuery.addEventListener("change", () => {
  if (!document.documentElement.dataset.theme) {
    syncThemeToggles();
  }
});

syncThemeToggles();

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.dataset.confirm) {
    return;
  }
  if (!window.confirm(form.dataset.confirm)) {
    event.preventDefault();
  }
});

document.querySelectorAll("form[data-run]").forEach((form) => {
  form.addEventListener("submit", () => {
    const button = form.querySelector("button[type='submit']");
    if (button) {
      button.disabled = true;
      const label = button.querySelector("[data-run-label]");
      if (label) {
        label.textContent = "Running…";
      } else {
        button.textContent = "Running…";
      }
    }
  });
});

const FLASH_DELAY = 5000;

function dismissFlash(flash) {
  if (!(flash instanceof HTMLElement) || flash.classList.contains("is-leaving")) {
    return;
  }
  flash.classList.add("is-leaving");
  flash.addEventListener("transitionend", (event) => {
    if (event.target === flash) {
      flash.remove();
    }
  });
  window.setTimeout(() => flash.remove(), 400);
}

function setupFlashAutoDismiss() {
  document.querySelectorAll(".flash").forEach((flash) => {
    let timer = 0;
    const schedule = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => dismissFlash(flash), FLASH_DELAY);
    };
    const hold = () => window.clearTimeout(timer);
    flash.addEventListener("pointerenter", hold);
    flash.addEventListener("pointerleave", schedule);
    flash.addEventListener("focusin", hold);
    flash.addEventListener("focusout", schedule);
    schedule();
  });
}

document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) {
    return;
  }
  const dismiss = event.target.closest("[data-dismiss-flash]");
  if (dismiss instanceof HTMLButtonElement) {
    dismissFlash(dismiss.closest(".flash"));
    return;
  }
  const button = event.target.closest("[data-secret-toggle]");
  if (!(button instanceof HTMLButtonElement)) {
    return;
  }
  const wrapper = button.closest(".secret-field");
  const input = wrapper?.querySelector("input");
  if (!(input instanceof HTMLInputElement)) {
    return;
  }
  const reveal = input.type === "password";
  input.type = reveal ? "text" : "password";
  button.textContent = reveal ? "Hide" : "Show";
  button.setAttribute("aria-pressed", String(reveal));
});

function fuzzyScore(query, text) {
  const needle = query.toLowerCase();
  const haystack = text.toLowerCase();
  if (!needle) {
    return 0;
  }
  let matched = 0;
  let score = 0;
  let streak = 0;
  let previous = -2;
  for (let index = 0; index < haystack.length && matched < needle.length; index += 1) {
    if (haystack[index] !== needle[matched]) {
      continue;
    }
    streak = previous === index - 1 ? streak + 1 : 0;
    score += 1 + streak * 3;
    if (index === 0 || /[\s._\-/]/.test(haystack[index - 1])) {
      score += 4;
    }
    previous = index;
    matched += 1;
  }
  return matched === needle.length ? score - haystack.length * 0.02 : -1;
}

function setupCombobox() {
  const input = document.querySelector("[data-combobox] input[role='combobox']");
  const list = document.getElementById(input?.getAttribute("aria-controls") || "");
  const datalist = input?.list;
  if (!(input instanceof HTMLInputElement) || !(list instanceof HTMLUListElement) || !datalist) {
    return;
  }

  const products = Array.from(datalist.options).map((option) => ({
    value: option.value,
    label: option.label || option.value,
  }));
  input.removeAttribute("list");

  let matches = [];
  let active = -1;

  const close = () => {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  };

  const setActive = (index) => {
    if (!matches.length) {
      return;
    }
    active = (index + matches.length) % matches.length;
    list.querySelectorAll("[role='option']").forEach((item, itemIndex) => {
      const selected = itemIndex === active;
      item.classList.toggle("is-active", selected);
      item.setAttribute("aria-selected", String(selected));
    });
    const current = list.querySelector(`[data-index="${active}"]`);
    if (current) {
      input.setAttribute("aria-activedescendant", current.id);
      current.scrollIntoView({ block: "nearest" });
    }
  };

  const choose = (index) => {
    const item = matches[index];
    if (!item) {
      return;
    }
    input.value = item.value;
    close();
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.focus();
  };

  const render = (query) => {
    const scored = products
      .map((product) => ({
        ...product,
        score: Math.max(fuzzyScore(query, product.label), fuzzyScore(query, product.value)),
      }))
      .filter((product) => product.score >= 0)
      .sort((left, right) => right.score - left.score || left.label.localeCompare(right.label))
      .slice(0, 8);
    matches = scored;
    list.replaceChildren();
    active = -1;
    if (!scored.length) {
      close();
      return;
    }
    scored.forEach((product, index) => {
      const item = document.createElement("li");
      item.id = `product-option-${index}`;
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", "false");
      item.dataset.index = String(index);
      const label = document.createElement("span");
      label.className = "option-label";
      label.textContent = product.label;
      item.append(label);
      if (product.label !== product.value) {
        const slug = document.createElement("span");
        slug.className = "option-slug";
        slug.textContent = product.value;
        item.append(slug);
      }
      list.append(item);
    });
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  };

  input.addEventListener("input", () => {
    const query = input.value.trim();
    if (query) {
      render(query);
    } else {
      close();
    }
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (list.hidden) {
        render(input.value.trim());
      }
      setActive(active + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive(active - 1);
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      choose(active);
    } else if (event.key === "Escape") {
      close();
    } else if (event.key === "Tab") {
      close();
    }
  });

  list.addEventListener("mousedown", (event) => {
    const item = event.target.closest("[role='option']");
    if (item) {
      event.preventDefault();
      choose(Number(item.dataset.index));
    }
  });

  input.addEventListener("focus", () => {
    if (input.value.trim()) {
      render(input.value.trim());
    }
  });

  input.addEventListener("blur", () => {
    window.setTimeout(close, 120);
  });

  document.addEventListener("click", (event) => {
    if (event.target instanceof Element && !event.target.closest("[data-combobox]")) {
      close();
    }
  });
}

function setupCyclePicker() {
  const input = document.getElementById("cycle");
  const select = document.getElementById("cycle-select");
  const product = document.getElementById("product");
  const preview = document.getElementById("cycle-preview");
  const label = document.querySelector('label[for="cycle"]');
  if (!(input instanceof HTMLInputElement) || !(select instanceof HTMLSelectElement) || !(product instanceof HTMLInputElement)) {
    return;
  }

  let controller = null;
  let cycles = [];
  // The browser fires a second, native change when the product input blurs
  // after a suggestion was chosen. Ignore repeats so that change cannot hide
  // and disable the cycle select while its dropdown is opening.
  let requestedValue = null;

  const productName = (value) => {
    const option = Array.from(document.querySelectorAll("#products option")).find((item) => item.value === value);
    return option?.label || value;
  };

  const showInput = () => {
    input.hidden = false;
    select.hidden = true;
    select.disabled = true;
    if (label instanceof HTMLLabelElement) {
      label.htmlFor = "cycle";
    }
  };

  const updatePreview = () => {
    if (!preview) {
      return;
    }
    const selected = cycles.find((cycle) => cycle.cycle === select.value);
    if (!select.value) {
      preview.textContent = product.value ? `Tracks every cycle of ${productName(product.value)}.` : "";
    } else if (selected) {
      preview.textContent = selected.is_eol
        ? `${selected.cycle} is already end of life.`
        : selected.eol
          ? `${selected.cycle} reaches end of life on ${selected.eol}.`
          : `${selected.cycle} has no announced end-of-life date.`;
    } else {
      preview.textContent = "";
    }
  };

  const load = async () => {
    const value = product.value.trim();
    if (value === requestedValue) {
      return;
    }
    requestedValue = value;
    if (!value) {
      cycles = [];
      showInput();
      updatePreview();
      return;
    }
    if (controller) {
      controller.abort();
    }
    controller = new AbortController();
    if (preview) {
      preview.textContent = "Loading cycles…";
    }
    showInput();
    try {
      const response = await fetch(`/api/products/${encodeURIComponent(value)}/cycles`, {
        signal: controller.signal,
        headers: { Accept: "application/json" },
      });
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data.error || `HTTP ${response.status}`);
      }
      cycles = Array.isArray(data.cycles) ? data.cycles : [];
      const current = input.value.trim();
      const selectable = cycles.filter((cycle) => !cycle.is_eol);
      select.replaceChildren(new Option("All cycles", ""));
      selectable.forEach((cycle) => {
        const label = cycle.eol ? `${cycle.cycle} · EOL ${cycle.eol}` : `${cycle.cycle} · EOL unknown`;
        select.add(new Option(label, cycle.cycle));
      });
      if (current) {
        const currentCycle = cycles.find((cycle) => cycle.cycle === current);
        if (currentCycle && currentCycle.is_eol) {
          const option = new Option(`${current} · EOL reached (current)`, current);
          option.disabled = true;
          select.add(option);
        } else if (!selectable.some((cycle) => cycle.cycle === current)) {
          select.add(new Option(`${current} · not in current data`, current));
        }
      }
      select.value = current;
      input.hidden = true;
      select.hidden = false;
      select.disabled = false;
      if (label instanceof HTMLLabelElement) {
        label.htmlFor = "cycle-select";
      }
      updatePreview();
    } catch (error) {
      if (error.name === "AbortError") {
        return;
      }
      requestedValue = null;
      cycles = [];
      showInput();
      if (preview) {
        preview.textContent = "Could not load cycles; type the exact cycle instead.";
      }
    }
  };

  product.addEventListener("change", load);
  select.addEventListener("change", () => {
    input.value = select.value;
    updatePreview();
  });

  if (product.value.trim()) {
    load();
  }
}

function setupChannelForm() {
  const select = document.getElementById("channel-type");
  const sections = document.querySelectorAll(".recipe-fields");
  if (!(select instanceof HTMLSelectElement) || !sections.length) {
    return;
  }
  const sync = () => {
    sections.forEach((section) => {
      const active = section.dataset.recipe === select.value;
      section.classList.toggle("is-active", active);
      section.querySelectorAll("[data-required]").forEach((field) => {
        if (field instanceof HTMLInputElement || field instanceof HTMLSelectElement || field instanceof HTMLTextAreaElement) {
          field.required = active;
        }
      });
    });
  };
  select.addEventListener("change", sync);
  sync();
}

function setupTableFilter() {
  document.querySelectorAll("[data-filter]").forEach((input) => {
    if (!(input instanceof HTMLInputElement)) {
      return;
    }
    const table = document.querySelector(`[data-filter-table="${input.dataset.filter}"]`);
    if (!(table instanceof HTMLTableElement)) {
      return;
    }
    const empty = table.querySelector("[data-filter-empty]");
    const rows = Array.from(table.querySelectorAll("tbody tr")).filter((row) => row !== empty);

    const apply = () => {
      const query = input.value.trim().toLowerCase();
      let visible = 0;
      rows.forEach((row) => {
        const match = !query || (row.textContent || "").toLowerCase().includes(query);
        row.hidden = !match;
        if (match) {
          visible += 1;
        }
      });
      if (empty instanceof HTMLElement) {
        empty.hidden = visible > 0 || !query;
      }
    };

    input.addEventListener("input", apply);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && input.value) {
        input.value = "";
        apply();
      }
    });
  });
}

setupCombobox();
setupCyclePicker();
setupChannelForm();
setupTableFilter();
setupFlashAutoDismiss();
