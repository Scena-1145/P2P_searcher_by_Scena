/* ============================================================
 * 莫奈取色（Monet / Material You 动态配色）
 *   种子色 → OKLCH 得到色相 / 彩度 → 按 M3「调色板 × 色调」规则
 *   生成 primary / secondary / tertiary / neutral / neutralVariant / error
 *   各调色板，再按浅色 / 暗色角色表落到具体色调。
 * 结果写进 <html> 的行内 CSS 变量，覆盖 style.css 里的 color-mix 兜底值。
 *   index.html 在首屏绘制前调用一次；app.js 切换深浅色时再调用。
 * 仅标准 JS，无依赖。
 * ============================================================ */
(function () {
  "use strict";

  // 浏览器不支持 AccentColor 时的兜底种子色：#39c5bb
  const FALLBACK_SEED = [57, 197, 187];

  // 颜色角色 → [调色板, 色调]（M3 tonal spot 方案）
  const ROLES = {
    light: {
      primary: ["primary", 40],
      onPrimary: ["primary", 100],
      primaryContainer: ["primary", 90],
      onPrimaryContainer: ["primary", 10],
      secondaryContainer: ["secondary", 90],
      onSecondaryContainer: ["secondary", 10],
      error: ["error", 40],
      errorContainer: ["error", 90],
      onErrorContainer: ["error", 10],
      surface: ["neutral", 99],
      surfaceContainerLowest: ["neutral", 100],
      surfaceContainerLow: ["neutral", 96],
      surfaceContainer: ["neutral", 94],
      surfaceContainerHigh: ["neutral", 92],
      surfaceContainerHighest: ["neutral", 90],
      onSurface: ["neutral", 10],
      onSurfaceVariant: ["neutralVariant", 30],
      outline: ["neutralVariant", 50],
      outlineVariant: ["neutralVariant", 80],
    },
    dark: {
      primary: ["primary", 80],
      onPrimary: ["primary", 20],
      primaryContainer: ["primary", 30],
      onPrimaryContainer: ["primary", 90],
      secondaryContainer: ["secondary", 30],
      onSecondaryContainer: ["secondary", 90],
      error: ["error", 80],
      errorContainer: ["error", 30],
      onErrorContainer: ["error", 80],
      surface: ["neutral", 6],
      surfaceContainerLowest: ["neutral", 4],
      surfaceContainerLow: ["neutral", 6],
      surfaceContainer: ["neutral", 12],
      surfaceContainerHigh: ["neutral", 17],
      surfaceContainerHighest: ["neutral", 22],
      onSurface: ["neutral", 90],
      onSurfaceVariant: ["neutralVariant", 80],
      outline: ["neutralVariant", 60],
      outlineVariant: ["neutralVariant", 30],
    },
  };

  /** 读取系统强调色（不支持 AccentColor 则用兜底 #39c5bb） */
  function readSeed() {
    if (!window.CSS || !CSS.supports || !CSS.supports("color", "AccentColor")) {
      return FALLBACK_SEED;
    }
    const root = document.documentElement;
    const prev = root.style.color;
    root.style.color = "AccentColor";
    const computed = getComputedStyle(root).color;
    root.style.color = prev;
    const parts = (computed || "").match(/[\d.]+/g);
    if (!parts || parts.length < 3) return FALLBACK_SEED;
    return [Number(parts[0]), Number(parts[1]), Number(parts[2])];
  }

  /** sRGB → OKLCH（返回亮度 L、彩度 C、色相 H） */
  function srgbToOklch(r, g, b) {
    const lin = (v) => {
      const x = v / 255;
      return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
    };
    const R = lin(r);
    const G = lin(g);
    const B = lin(b);
    const l = 0.4122214708 * R + 0.5363325363 * G + 0.0514459929 * B;
    const m = 0.2119034982 * R + 0.6806995451 * G + 0.1073969566 * B;
    const s = 0.0883024619 * R + 0.2817188376 * G + 0.6299787005 * B;
    const l_ = Math.cbrt(l);
    const m_ = Math.cbrt(m);
    const s_ = Math.cbrt(s);
    const L = 0.2104542553 * l_ + 0.793617785 * m_ - 0.0040720468 * s_;
    const a = 1.9779984951 * l_ - 2.428592205 * m_ + 0.4505937099 * s_;
    const bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.808675766 * s_;
    let H = (Math.atan2(bb, a) * 180) / Math.PI;
    if (H < 0) H += 360;
    return { L, C: Math.hypot(a, bb), H };
  }

  /** 由种子色派生 Monet 的六个调色板（色相 + 彩度） */
  function palettesFor(seed) {
    const { C, H } = srgbToOklch(seed[0], seed[1], seed[2]);
    // 种子色太灰就抬一点彩度，太艳就压一点（Monet: max(48, chroma) 的效果）
    const primaryC = Math.min(0.16, Math.max(0.08, C));
    return {
      primary: { h: H, c: primaryC },
      // secondary / tertiary 按 Monet 的套路降彩度、转色相
      secondary: { h: H, c: Math.max(0.03, primaryC * 0.35) },
      tertiary: { h: (H + 60) % 360, c: Math.max(0.05, primaryC * 0.6) },
      neutral: { h: H, c: 0.012 },
      neutralVariant: { h: H, c: 0.026 },
      error: { h: 27, c: 0.16 },
    };
  }

  /** 色调（tone 0~100）→ oklch 颜色；极亮 / 极暗端收一点彩度，避免出色域 */
  function toneColor(palette, tone) {
    // M3 的 tone 就是 CIELAB 的 L*：中性色下 OKLCH L ≈ (L* + 16) / 116
    const L = Math.min(1, Math.max(0, (tone + 16) / 116));
    let k = 1;
    if (tone >= 95) k = 0.25;
    else if (tone >= 90) k = 0.55;
    else if (tone <= 10) k = 0.35;
    else if (tone <= 20) k = 0.65;
    return `oklch(${L.toFixed(4)} ${(palette.c * k).toFixed(4)} ${palette.h.toFixed(1)})`;
  }

  /** 把莫奈配色写到 <html> 的 CSS 变量上 */
  function applyMonetTheme(theme) {
    const root = document.documentElement;
    const isDark = theme === "dark";
    const palettes = palettesFor(readSeed());
    const roles = ROLES[isDark ? "dark" : "light"];
    const value = {};
    for (const name in roles) {
      const [palette, tone] = roles[name];
      value[name] = toneColor(palettes[palette], tone);
    }

    const vars = {
      "--md-primary": value.primary,
      "--md-on-primary": value.onPrimary,
      "--md-primary-container": value.primaryContainer,
      "--md-on-primary-container": value.onPrimaryContainer,
      "--md-secondary-container": value.secondaryContainer,
      "--md-on-secondary-container": value.onSecondaryContainer,
      "--md-error": value.error,
      "--md-error-container": value.errorContainer,
      "--md-on-error-container": value.onErrorContainer,
      "--md-surface": value.surface,
      "--md-surface-container-lowest": value.surfaceContainerLowest,
      "--md-surface-container-low": value.surfaceContainerLow,
      "--md-surface-container": value.surfaceContainer,
      "--md-surface-container-high": value.surfaceContainerHigh,
      "--md-surface-container-highest": value.surfaceContainerHighest,
      "--md-on-surface": value.onSurface,
      "--md-on-surface-variant": value.onSurfaceVariant,
      "--md-outline": value.outline,
      "--md-outline-variant": value.outlineVariant,
      "--md-state-hover": `color-mix(in oklab, ${value.onSurface} 8%, transparent)`,
      "--md-state-press": `color-mix(in oklab, ${value.onSurface} 12%, transparent)`,
    };
    for (const name in vars) root.style.setProperty(name, vars[name]);
  }

  window.applyMonetTheme = applyMonetTheme;

  // 首屏立刻应用（data-theme 已由 index.html 头部脚本写好）
  applyMonetTheme(document.documentElement.getAttribute("data-theme") || "light");
})();
