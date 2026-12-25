// Locale Guard (English) - page-level CJK font and locale signal guard.
(() => {
  'use strict';
  const CJK = /(simsun|nsimsun|simhei|microsoft\s*yahei|yahei|kaiti|fangsong|dengxian|mingliu|pmingliu|jhenghei|malgun|yu\s*gothic|meiryo|ms\s*gothic|batang|gulim|dotum|stfangsong|stkaiti|stsong|songti|heiti|pingfang|hiragino|noto\s*sans\s*cjk|noto\s*serif\s*cjk|source\s*han|sarasa|wen\s*quan\s*yi|wqy|droid\s*sans\s*fallback|fz\w+|alibaba|宋体|黑体|楷体|仿宋|等线|微软雅黑)/i;
  const targetLocale = String(navigator.language || '').toLowerCase().startsWith('en-us') ? 'en-US' : 'en-GB';
  try {
    const original = FontFaceSet.prototype.check;
    FontFaceSet.prototype.check = function (font, text) {
      try { if (CJK.test(String(font))) return false; } catch (e) {}
      return original.call(this, font, text);
    };
  } catch (e) {}
  try {
    const original = FontFaceSet.prototype.load;
    FontFaceSet.prototype.load = function (font, text) {
      try {
        if (CJK.test(String(font))) return Promise.reject(new DOMException('font unavailable', 'NotFoundError'));
      } catch (e) {}
      return original.call(this, font, text);
    };
  } catch (e) {}
  const rebaseFont = (fontStr) => {
    const value = String(fontStr);
    const parts = value.split(',').map((part) => part.trim()).filter(Boolean);
    const last = parts.length ? parts[parts.length - 1].replace(/["']/g, '') : 'monospace';
    const family = CJK.test(last) ? 'monospace' : last;
    const size = (value.match(/\d+(?:\.\d+)?(?:px|pt|pc|em|rem|%)/) || ['72px'])[0];
    const style = (value.match(/\b(italic|oblique|bold|bolder|lighter)\b/) || [])[0] || '';
    return [style, size, family].filter(Boolean).join(' ');
  };
  const patchContext = (prototype) => {
    if (!prototype || !prototype.measureText) return;
    const original = prototype.measureText;
    prototype.measureText = function (text) {
      try {
        const font = String(this.font || '');
        if (CJK.test(font)) {
          const rebased = rebaseFont(font);
          if (rebased && rebased !== font) {
            const previous = this.font;
            this.font = rebased;
            const applied = this.font;
            const result = original.call(this, text);
            this.font = previous;
            if (applied && applied !== previous) return result;
          }
        }
      } catch (e) {}
      return original.call(this, text);
    };
  };
  patchContext(window.CanvasRenderingContext2D && CanvasRenderingContext2D.prototype);
  if (typeof OffscreenCanvasRenderingContext2D !== 'undefined') patchContext(OffscreenCanvasRenderingContext2D.prototype);
  try {
    const locale = targetLocale === 'en-US' ? 'en-US' : 'en-GB';
    Object.defineProperty(Navigator.prototype, 'language', { get: () => locale, configurable: true });
    Object.defineProperty(Navigator.prototype, 'languages', { get: () => Object.freeze([locale, 'en']), configurable: true });
  } catch (e) {}
  try {
    const locale = targetLocale === 'en-US' ? 'en-US' : 'en-GB';
    const original = Intl.DateTimeFormat;
    const patched = new Proxy(original, {
      apply(target, thisArg, args) {
        if (args[0] == null) args[0] = locale;
        return Reflect.apply(target, thisArg, args);
      },
      construct(target, args, newTarget) {
        if (args[0] == null) args[0] = locale;
        return Reflect.construct(target, args, newTarget);
      }
    });
    Object.defineProperty(Intl, 'DateTimeFormat', { value: patched, configurable: true, writable: true });
  } catch (e) {}
})();
