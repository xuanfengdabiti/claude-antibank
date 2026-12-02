// Locale Guard (UK) — 页面级字体伪装 v1.0.3
//
// 目标：让「页面脚本的字体探测」看不到中文字体，但**屏幕上中文照常显示**。
//
// v1.0.2 的 bug：用 @font-face 把中文字体族名指向一个不存在的本地字体，
// 导致页面一旦使用 "Microsoft YaHei"/"SimSun" 等族名就整段变成十六进制方框（豆腐块）。
// v1.0.3 删掉了这段注入 —— canvas 的 measureText 补丁已经足够让检测归零（CDP 实测 sc/tc 全空）。
//
// 只影响页面 JS 的探测结果，不修改系统字体、不影响渲染。

(() => {
  'use strict';

  const CJK = /(simsun|nsimsun|simhei|microsoft\s*yahei|yahei|kaiti|fangsong|dengxian|mingliu|pmingliu|jhenghei|malgun|yu\s*gothic|meiryo|ms\s*gothic|batang|gulim|dotum|stfangsong|stkaiti|stsong|songti|heiti|pingfang|hiragino|noto\s*sans\s*cjk|noto\s*serif\s*cjk|source\s*han|sarasa|wqy|droid\s*sans\s*fallback|fz\w+|alibaba|宋体|黑体|楷体|仿宋|等线|微软雅黑)/i;

  // ---------- 1) FontFaceSet.check ----------
  try {
    const orig = FontFaceSet.prototype.check;
    FontFaceSet.prototype.check = function (font, text) {
      try { if (CJK.test(String(font))) return false; } catch (e) {}
      return orig.call(this, font, text);
    };
  } catch (e) {}

  // ---------- 2) FontFaceSet.load ----------
  try {
    const origLoad = FontFaceSet.prototype.load;
    FontFaceSet.prototype.load = function (font, text) {
      try {
        if (CJK.test(String(font))) {
          return Promise.reject(new DOMException('font unavailable', 'NotFoundError'));
        }
      } catch (e) {}
      return origLoad.call(this, font, text);
    };
  } catch (e) {}

  // ---------- 3) canvas.measureText：换成检测方自己的基线字体 ----------
  // '72px "SimSun", monospace' -> '72px monospace'
  // 注意不能只删族名：'72px SimSun' 删完剩 '72px' 是非法值，赋值会被忽略，
  // 量到的仍是中文字体。必须「保留字号/字重 + 取字体栈里最后一个（检测方的基线）族」。
  const rebaseFont = (fontStr) => {
    const f = String(fontStr);
    const parts = f.split(',').map((p) => p.trim()).filter(Boolean);
    const last = parts.length ? parts[parts.length - 1].replace(/["']/g, '') : 'monospace';
    const family = CJK.test(last) ? 'monospace' : last;
    const size = (f.match(/\d+(?:\.\d+)?(?:px|pt|pc|em|rem|%)/) || ['72px'])[0];
    const style = (f.match(/\b(italic|oblique|bold|bolder|lighter)\b/) || [])[0] || '';
    return [style, size, family].filter(Boolean).join(' ');
  };

  const patchCtx = (proto) => {
    if (!proto || !proto.measureText) return;
    const orig = proto.measureText;
    proto.measureText = function (text) {
      try {
        const f = String(this.font || '');
        if (CJK.test(f)) {
          const rebased = rebaseFont(f);
          if (rebased && rebased !== f) {
            const prev = this.font;
            this.font = rebased;
            const applied = this.font;
            const r = orig.call(this, text);
            this.font = prev;
            if (applied && applied !== prev) return r;
          }
        }
      } catch (e) {}
      return orig.call(this, text);
    };
  };
  patchCtx(window.CanvasRenderingContext2D && CanvasRenderingContext2D.prototype);
  if (typeof OffscreenCanvasRenderingContext2D !== 'undefined') {
    patchCtx(OffscreenCanvasRenderingContext2D.prototype);
  }

  // ---------- 4) 语言 ----------
  try {
    Object.defineProperty(Navigator.prototype, 'language', { get: () => 'en-GB', configurable: true });
    Object.defineProperty(Navigator.prototype, 'languages', {
      get: () => Object.freeze(['en-GB', 'en']),
      configurable: true
    });
  } catch (e) {}
})();
