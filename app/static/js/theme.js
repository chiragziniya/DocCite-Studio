// Applies the saved appearance. Loaded without `defer` so it runs before the first paint.
"use strict";

const appearance = {
  modes: ["dark", "light"],
  accents: ["violet", "emerald", "cobalt", "amber", "rose"],
  hex: /^#[0-9a-fA-F]{6}$/,

  read(name, allowed) {
    try {
      const value = window.localStorage.getItem(`openrag-${name}`);
      return allowed.includes(value) ? value : allowed[0];
    } catch {
      return allowed[0]; // storage can be blocked; the defaults still work
    }
  },

  readAccent() {
    try {
      const value = window.localStorage.getItem("openrag-accent");
      if (this.accents.includes(value)) return value;
      if (this.hex.test(value)) return value.toLowerCase();
    } catch {
      // storage can be blocked; the default still works
    }
    return this.accents[0];
  },

  set(name, value) {
    if (name === "accent") this.applyAccent(value);
    else document.documentElement.dataset[name] = value;
    try {
      window.localStorage.setItem(`openrag-${name}`, value);
    } catch {
      // Applies to this page only.
    }
  },

  applyAccent(value) {
    const root = document.documentElement;
    if (this.hex.test(value)) {
      const hex = value.toLowerCase();
      root.dataset.accent = "custom";
      root.style.setProperty("--primary", hex);
      root.style.setProperty("--primary-hover", hoverColour(hex));
      root.style.setProperty("--primary-foreground", contrastInk(hex));
      return;
    }
    root.dataset.accent = this.accents.includes(value) ? value : this.accents[0];
    root.style.removeProperty("--primary");
    root.style.removeProperty("--primary-hover");
    root.style.removeProperty("--primary-foreground");
  },
};

function channels(hex) {
  return [1, 3, 5].map((index) => Number.parseInt(hex.slice(index, index + 2), 16));
}

function toHex(values) {
  return `#${values
    .map((value) => Math.max(0, Math.min(255, Math.round(value))).toString(16).padStart(2, "0"))
    .join("")}`;
}

function luminance(hex) {
  const linear = channels(hex).map((value) => {
    const channel = value / 255;
    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
}

function contrastInk(hex) {
  return luminance(hex) > 0.4 ? "#1a1a1a" : "#fafafa";
}

function hoverColour(hex) {
  const towards = luminance(hex) > 0.55 ? 0 : 255;
  return toHex(channels(hex).map((value) => value + (towards - value) * 0.14));
}

document.documentElement.dataset.mode = appearance.read("mode", appearance.modes);
appearance.applyAccent(appearance.readAccent());
