/* 远程网页的隔离预加载脚本接收已保存的文本，不向网页暴露桌面接口。 */
(() => {
  'use strict';
  const { ipcRenderer } = require('electron');
  // Distill 将正文和插图排成同级网格项。让 Chromium 跳过屏外项的布局，保留原网页结构。
  const articleStyle = new CSSStyleSheet();
  articleStyle.replaceSync(`@media screen {
    :where(d-article > :is(p, pre, figure, div, ul, ol, aside, table, d-code):not([data-noetis-in-view])) {
      content-visibility: auto;
      contain-intrinsic-block-size: auto 4em;
    }
  }`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, articleStyle];
  document.addEventListener('DOMContentLoaded', () => {
    const figures = document.querySelectorAll('d-article > :is(figure,div,aside,table)');
    if (!figures.length) return;
    // 图表接近视口时恢复网页原有的定位容器，使图表和弹窗能按原位置显示。
    const near = new IntersectionObserver(entries => {
      for (const {target, isIntersecting} of entries) if (isIntersecting) {
        target.setAttribute('data-noetis-in-view', '');
        near.unobserve(target);
      }
    }, {rootMargin:'240px 0px'});
    for (const figure of figures) near.observe(figure);
  }, {once:true});
  const excluded = 'script,style,noscript,template,pre,code,svg,math,mjx-container,d-math,katex-formula,.katex,.MathJax,input,textarea,select,option,canvas,[role="slider"],[translate="no"],[contenteditable],[hidden],[aria-hidden="true"]';
  const norm = value => value.replace(/[\u202a-\u202e\u2066-\u2069]/g,'').replace(/\s+/g, ' ').trim();
  const changed = new Map();
  const dirty = new Set();
  let translations = new Map(), show = true, visible = false, pending = false;
  let observer, known = new Set();
  let scanAll = false, prune = false;
  let draggingText = false, paintAfterSelection = false;
  const numbered = new Map();
  function chartTarget(label) {
    const key=norm(label);
    if(translations.has(key))return translations.get(key);
    const match=/^(.{1,60}\s)(\d+)$/.exec(key), pattern=match && numbered.get(match[1]);
    if(pattern?.count>=2)return pattern.prefix+match[2]+pattern.suffix;
  }

  function translateNode(node) {
    const item = changed.get(node);
    if (item?.value === node.data) return;
    if (item) changed.delete(node);
    const source = node.data;
    const translation = translations.get(norm(source));
    if (translation === undefined) return;
    const selection = node.ownerDocument.getSelection();
    if (draggingText || (selection?.isCollapsed === false && selection.containsNode(node, true))) {
      paintAfterSelection = true;
      return;
    }
    const content = show === 'original-first' ? source.trim() + ' / ' + translation
      : show === 'translation-first' ? translation + ' / ' + source.trim() : translation;
    const value = source.match(/^\s*/)[0] + content + source.match(/\s*$/)[0];
    if (source === value) return;
    changed.set(node, { source, translation, value, mode: show });
    node.data = value;
  }

  const labelModel = () => ({
    mode:show,
    source:node => changed.get(node)?.value === node.data ? changed.get(node).source : node.data,
    known:key => known.has(norm(key)),
    target:chartTarget,
    display:source => {
      const target = translations.get(norm(source));
      if (!show || !target) return null;
      return show === 'original-first' ? source+' / '+target : show === 'translation-first' ? target+' / '+source : target;
    },
    translate:translateNode
  });
  globalThis.noetisVisibleTexts = () => globalThis.noetisLabels?.collect() || [];

  const waiting = new Map();
  let viewport, warmTimer, lastInput = 0;
  function paintBlock(el) {
    const nodes = waiting.get(el);
    if (!nodes) return;
    waiting.delete(el);
    viewport?.unobserve(el);
    for (const node of nodes) if (node.isConnected && node.parentElement === el) translateNode(node);
  }
  function clearWaiting() {
    viewport?.disconnect();
    viewport = null;
    waiting.clear();
    clearTimeout(warmTimer);
    warmTimer = null;
  }
  function warmText() {
    if (!waiting.size || warmTimer != null) return;
    warmTimer = setTimeout(() => {
      warmTimer = null;
      if (!visible || !show || !waiting.size) return;
      if (draggingText || document.getSelection()?.isCollapsed === false) return;
      if (performance.now() - lastInput > 1200) {
        const end = performance.now() + 3;
        let count = 0;
        for (const el of waiting.keys()) {
          paintBlock(el);
          if (++count >= 24 || performance.now() >= end) break;
        }
      }
      warmText();
    }, 180);
  }
  function queueText(node) {
    if (!viewport) { translateNode(node); return; }
    if (changed.get(node)?.value === node.data || !translations.has(norm(node.data))) return;
    const el = node.parentElement;
    if (!waiting.has(el)) {
      waiting.set(el, new Set());
      viewport.observe(el);
    }
    waiting.get(el).add(node);
  }
  function recordInput() { lastInput = performance.now(); }
  for (const event of ['wheel', 'scroll', 'pointerdown', 'keydown']) {
    window.addEventListener(event, recordInput, {capture:true, passive:true});
  }
  window.addEventListener('beforeprint', () => {
    for (const el of waiting.keys()) paintBlock(el);
  });

  function scan(root) {
    const element = root.nodeType === Node.TEXT_NODE ? root.parentElement : root;
    if (!root.isConnected || !element || element.nodeType !== Node.ELEMENT_NODE || element.closest(excluded)) return;
    if (root.nodeType === Node.TEXT_NODE) {
      queueText(root);
      return;
    }
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
        return node.matches(excluded) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
      },
    });
    for (let node; (node = walk.nextNode());) queueText(node);
  }

  function paint() {
    pending = false;
    if (!visible) return;
    if (draggingText || document.getSelection()?.isCollapsed === false) {
      dirty.clear();
      scanAll = true;
      paintAfterSelection = true;
      return;
    }
    if (scanAll || prune) {
      if (scanAll) {
        clearWaiting();
        if (show && translations.size >= 512) {
          lastInput = performance.now();
          viewport = new IntersectionObserver(entries => {
            for (const entry of entries) if (entry.isIntersecting) paintBlock(entry.target);
          }, {rootMargin:'400px 0px'});
        }
      }
      for (const [node, item] of changed) {
        if (!node.isConnected || node.data !== item.value) { changed.delete(node); continue; }
        if (!scanAll || (show && item.mode === show && translations.get(norm(item.source)) === item.translation)) continue;
        changed.delete(node);
        node.data = item.source;
      }
    }
    if (show && translations.size) {
      if (scanAll) scan(document.body || document.documentElement);
      else for (const root of dirty) scan(root);
      warmText();
    }
    if (scanAll) globalThis.noetisLabels?.sync(labelModel(),visible,show);
    if (savedMarks.length && (scanAll || (prune && painted.some(item => !item.range.startContainer.isConnected)) || (dirty.size && !painted.length))) queueMarkPaint();
    dirty.clear();
    scanAll = prune = false;
  }

  function schedule(all = false) {
    scanAll ||= all;
    if (pending || !observer || !visible) return;
    pending = true;
    setTimeout(paint, 120);
  }

  // 补充标签由网页的预加载脚本按视口位置收集。

  // 互动网页的选区沿用阅读器的段落坐标，便于保存和恢复批注。
  const runIndex = new Map(), control = 'input,textarea,select,button,[contenteditable]:not([contenteditable="false"]),[role="slider"],canvas';
  let savedMarks = [], painted = [], markTimer, hadSelection = false, startedOnControl = false;
  const markNames = ['yellow','green','blue','pink'];
  function dynamicKey(node, source) {
    let index = 2166136261;
    let path = "", el = node.parentElement;
    while (el && el !== document.body) {
      let rank = 0;
      for (let p = el.previousElementSibling; p; p = p.previousElementSibling) if (p.localName === el.localName) rank++;
      path = el.localName + rank + "/" + path;
      el = el.parentElement;
    }
    for (const ch of path + source) index = Math.imul(index ^ ch.charCodeAt(0), 16777619);
    return "live-" + (index >>> 0).toString(36);
  }
  function segments(node, allowDynamic) {
    const item = changed.get(node);
    const source = item?.value === node.data ? item.source : node.data;
    const raw = norm(source);
    if (!raw) return [];
    const rows = runIndex.get(raw);
    let row = rows?.length === 1 ? rows[0] : null;
    if (!row && rows?.length) {
      // 不同段落可能包含相同的文本片段，短链接尤其常见。
      const root = node.parentElement.closest("p,li,figcaption,td,h1,h2,h3,h4") || node.parentElement;
      const match = new Set();
      const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n; (n = w.nextNode());) {
        const peers = runIndex.get(norm(changed.get(n)?.source || n.data));
        if (peers?.length === 1) match.add(peers[0][0]);
      }
      const candidates = rows.filter(r => match.has(r[0]));
      if (candidates.length === 1) row = candidates[0];
    }
    if (!row && !allowDynamic) return [];
    const key = row?.[0] || dynamicKey(node, raw), anchor = row?.[0] || "head";
    const lead = node.data.length - node.data.trimStart().length;
    const clean = source.trim(), translation = item?.translation?.trim();
    const make = (side, at, value) => ({anchor,key,side,at,value,original:source.trim(), base:row ? (side === 'en' ? row[2] + (row[1].length-row[1].trimStart().length) : row[3]) : 0});
    if (!item || item.value !== node.data || !translation) return [make('en',lead,clean)];
    if (item.mode === 'original-first') return [make('en',lead,clean),make('zh',lead+clean.length+3,translation)];
    if (item.mode === 'translation-first') return [make('zh',lead,translation),make('en',lead+translation.length+3,clean)];
    return [make('zh',lead,translation)];
  }
  function textWalker(root) {
    return document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {acceptNode(n) {
      if (n.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
      return n.matches(control+',script,style,noscript,.katex-mathml,[hidden]') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
    }});
  }
  function reportSelection() {
    if (!visible) return;
    const sel = getSelection();
    if (!sel?.rangeCount || sel.isCollapsed || startedOnControl) {
      if (hadSelection) ipcRenderer.send('noetis:guest-selection', null);
      hadSelection = false;
      return;
    }
    const range = sel.getRangeAt(0), root = range.commonAncestorContainer;
    if ((root.parentElement?.closest(control)) || document.activeElement?.matches(control)) return;
    const parts = [], walker = textWalker(root);
    let length = 0, node = root.nodeType === 3 ? root : walker.nextNode();
    while (node) {
      if (range.intersectsNode(node)) {
        const a = node === range.startContainer ? range.startOffset : 0;
        const b = node === range.endContainer ? range.endOffset : node.length;
        for (const s of segments(node, true)) {
          const lo = Math.max(a-s.at,0), hi = Math.min(b-s.at,s.value.length);
          if (hi <= lo) continue;
          const quote = s.value.slice(lo,hi);
          if (!quote.trim()) continue;
          length += quote.length;
          if (length > 24000 || parts.length >= 128) return;
          parts.push({anchor:s.anchor,key:s.key,side:s.side,start:s.base+lo,quote,
            prefix:s.value.slice(Math.max(0,lo-32),lo),suffix:s.value.slice(hi,hi+32),original:s.original.slice(0,5000),
            ...(s.anchor === "head" && s.value.length <= 24000 ? {value:s.value} : {})});
        }
      }
      node = walker.nextNode();
    }
    if (!parts.length) return;
    hadSelection = true;
    const rect = range.getBoundingClientRect();
    ipcRenderer.send('noetis:guest-selection',{parts, rect:{x:rect.x,y:rect.y,width:rect.width,height:rect.height}});
  }
  function clearGuestSelection() {
    hadSelection = false;
    getSelection()?.removeAllRanges();
  }
  window.addEventListener('pointerdown', e => {
    if (!e.isTrusted) return;
    startedOnControl = e.composedPath().some(el => el.matches?.(control));
    draggingText = !startedOnControl && e.button === 0;
    if (hadSelection) {hadSelection=false; ipcRenderer.send('noetis:guest-selection',null);}
  },true);
  window.addEventListener('pointerup', e => {
    if (!e.isTrusted || e.button !== 0) return;
    finishDrag();
    if (startedOnControl) return;
    setTimeout(reportSelection,0);
  },true);
  function resumePaint() {
    if (paintAfterSelection && !draggingText && document.getSelection()?.isCollapsed) {
      paintAfterSelection = false;
      schedule(true);
    }
    if (!draggingText && document.getSelection()?.isCollapsed) warmText();
  }
  function finishDrag() { draggingText = false; resumePaint(); }
  window.addEventListener('pointercancel', finishDrag, true);
  window.addEventListener('blur', finishDrag);
  document.addEventListener('selectionchange', resumePaint);
  window.addEventListener('keyup', e => {
    if (e.isTrusted && (e.key === "Escape" || e.key === "Shift" || (e.shiftKey && e.key.startsWith("Arrow")))) reportSelection();
  },true);
  window.addEventListener('scroll', () => {
    if (hadSelection) { hadSelection=false; ipcRenderer.send('noetis:guest-selection',null); }
  },{passive:true,capture:true});
  ipcRenderer.on('noetis:selection-clear', clearGuestSelection);
  ipcRenderer.on('noetis:selection-reveal', (_event,id) => {
    painted.find(mark => mark.id === id)?.range.startContainer.parentElement?.scrollIntoView({block:'center'});
  });
  function queueMarkPaint() {
    clearTimeout(markTimer);
    markTimer = setTimeout(paintMarks,160);
  }
  function paintMarks() {
    if (!CSS.highlights || !visible) return;
    painted = [];
    const groups = new Map(), byKey = new Map();
    for (const m of savedMarks) {
      const key = m.key || m.anchor;
      if (!byKey.has(key)) byKey.set(key,[]);
      byKey.get(key).push(m);
    }
    if (byKey.size) {
      const dynamic = savedMarks.filter(m => m.key?.startsWith("live-"));
      const w = textWalker(document.body);
      for (let n; (n=w.nextNode());) {
        const source = changed.get(n)?.source || n.data;
        const fromArticle = runIndex.get(norm(source))?.some(row => byKey.has(row[0]));
        const fromDynamic = dynamic.some(m => n.data.includes(m.quote));
        if (!fromArticle && !fromDynamic) continue;
        for (const s of segments(n,fromDynamic)) for (const m of byKey.get(s.key) || []) {
          if ((m.side || 'zh') !== s.side) continue;
          const offset = m.start - s.base;
          let lo = Math.max(0,offset), hi = Math.min(s.value.length,offset+m.quote.length);
          if (hi<=lo || s.value.slice(lo,hi)!==m.quote.slice(lo-offset,hi-offset)) {
            lo = s.value.indexOf(m.quote);
            if (lo<0) continue;
            hi = lo + m.quote.length;
          }
          const range = document.createRange();
          range.setStart(n,s.at+lo);range.setEnd(n,s.at+hi);
          const name = 'er-'+m.color+(m.style === 'underline' ? '-u' : '');
          if (!groups.has(name)) groups.set(name,new Highlight());
          groups.get(name).add(range);painted.push({id:m.id,range});
        }
      }
    }
    for (const color of markNames) for (const suffix of ['','-u']) {
      const key = 'er-'+color+suffix;
      if (groups.has(key)) CSS.highlights.set(key,groups.get(key)); else CSS.highlights.delete(key);
    }
  }
  window.addEventListener('click', e => {
    if (!e.isTrusted || startedOnControl || !visible || !getSelection()?.isCollapsed || !painted.length) return;
    const pos=document.caretPositionFromPoint(e.clientX,e.clientY);
    if (!pos) return;
    const hit=painted.find(m=>m.range.isPointInRange(pos.offsetNode,pos.offset) && [...m.range.getClientRects()].some(r=>r.left<=e.clientX&&r.right>=e.clientX&&r.top<=e.clientY&&r.bottom>=e.clientY));
    if (hit) ipcRenderer.send('noetis:guest-selection',{mark:hit.id, rect:{x:e.clientX,y:e.clientY,width:1,height:1}});
  },true);
  ipcRenderer.on('noetis:selection-marks',(_e,marks)=>{savedMarks=marks;queueMarkPaint();});

  function observePage() {
    if (!observer) return;
    if (visible) {
      observer.observe(document.body || document.documentElement, { subtree: true, childList: true, characterData: true });
      schedule(true);
    } else {
      draggingText = false;
      clearWaiting();
      observer.disconnect();
      globalThis.noetisLabels?.sync(labelModel(),false,show);
      dirty.clear();
    }
  }
  ipcRenderer.on('noetis:interactive-text', (_event, pairs, extra, runs) => {
    runIndex.clear();
    for (const row of runs || []) {
      const key = norm(row[1]);
      if (!key) continue;
      const group = runIndex.get(key) || [];
      group.push(row); runIndex.set(key, group);
    }
    // 正文片段和已保存的控件标签共用译文词典。
    const values = new Map(), conflicts = new Set();
    for (const [source, translation] of pairs) {
      const key = norm(source), value = translation.trim();
      if (!key) continue;
      if (values.has(key) && values.get(key) !== value) conflicts.add(key);
      else values.set(key, value);
    }
    known = new Set([...values.keys(), ...[...values.values()].map(norm)]);
    for (const key of conflicts) values.delete(key);
    for (const [key, value] of values) if (key === norm(value)) values.delete(key);
    translations = values;
    numbered.clear();
    for(const [source,target] of values){
      const match=/^(.{1,60}\s)(\d+)$/.exec(source);
      const digits=target.match(/\d+/g);
      if(!match || digits?.length!==1 || digits[0]!==match[2])continue;
      const [prefix,suffix]=target.split(match[2]), old=numbered.get(match[1]);
      if(!old)numbered.set(match[1],{prefix,suffix,count:1});
      else if(old.prefix===prefix && old.suffix===suffix && old.count>0)old.count++;
      else old.count=-1;
    }
    schedule(true);
  });
  ipcRenderer.on('noetis:interactive-language', (_event, translated) => {
    const next = ['original-first', 'translation-first'].includes(translated) ? translated : translated === true;
    if (next === show) return;
    if (hadSelection) ipcRenderer.send('noetis:guest-selection', null);
    clearGuestSelection();
    show = next;
    schedule(true);
  });
  ipcRenderer.on('noetis:interactive-visibility', (_event, shown) => {
    if (visible === shown) return;
    visible = shown === true;
    observePage();
  });
  window.addEventListener('DOMContentLoaded', () => {
    observer = new MutationObserver(records => {
      if (!show || !translations.size || scanAll) return;
      for (const record of records) {
        const target = record.target;
        const element = target.nodeType === Node.TEXT_NODE ? target.parentElement : target;
        if (!element || element.closest(excluded)) continue;
        if (record.type === 'characterData') {
          if (changed.get(target)?.value !== target.data) dirty.add(target);
        } else {
          for (const node of record.addedNodes) dirty.add(node);
          prune ||= record.removedNodes.length > 0;
        }
      }
      if (dirty.size || prune) schedule();
    });
    observePage();
  }, { once: true });

  // ---------- Integrated browser: selection + article DOM extraction ----------
  const webNoiseTags = new Set(['script','style','noscript','template','iframe','object','embed','canvas','svg','nav','footer','aside','form','button','input','textarea','select','option','dialog','link','meta','base']);
  const webNoiseRoles = new Set(['navigation','banner','contentinfo','complementary','dialog','menu','menubar','toolbar','search','alert']);
  const webBlockTags = new Set(['address','article','aside','blockquote','dd','details','div','dl','dt','fieldset','figcaption','figure','footer','form','h1','h2','h3','h4','h5','h6','header','hr','li','main','nav','ol','p','pre','section','table','tbody','td','tfoot','th','thead','tr','ul']);
  const webCleanInline = value => String(value || '').replace(/\u00a0/g, ' ')
    .replace(/[ \t\f\v]+/g, ' ').replace(/ *\n */g, '\n').replace(/\n{2,}/g, '\n').trim();

  function webTag(el) { return (el && el.tagName || '').toLowerCase(); }
  function webStyleHidden(el) {
    const style = el.getAttribute('style') || '';
    if (/display\s*:\s*none|visibility\s*:\s*(hidden|collapse)/i.test(style)) return true;
    try {
      const computed = getComputedStyle(el);
      if (computed.display === 'none' || computed.visibility === 'hidden' ||
          computed.visibility === 'collapse' || Number(computed.opacity) === 0) return true;
    } catch {}
    return false;
  }
  function webHidden(el) {
    if (!el || el.nodeType !== 1) return true;
    if (el.hidden || el.getAttribute('aria-hidden') === 'true' || webStyleHidden(el)) return true;
    const tag = webTag(el);
    if (webNoiseTags.has(tag)) return true;
    if (webNoiseRoles.has(String(el.getAttribute('role') || '').toLowerCase())) return true;
    return false;
  }
  function webVisible(el) {
    for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
      if (webHidden(node)) return false;
    }
    return true;
  }
  function webIsMath(el) {
    if (!el || el.nodeType !== 1) return null;
    const tag = webTag(el);
    const classes = String(el.getAttribute('class') || '').split(/\s+/);
    if (classes.includes('katex-display')) return { display: true };
    if (classes.includes('katex')) return { display: false };
    if (tag === 'mjx-container') {
      const display = String(el.getAttribute('display') || '').toLowerCase();
      return { display: display === 'true' || display === 'block' };
    }
    if (tag === 'math') {
      const display = String(el.getAttribute('display') || '').toLowerCase();
      return { display: display === 'block' || display === 'true' };
    }
    if (classes.includes('MathJax')) {
      const script = el.querySelector && el.querySelector('script[type^="math/tex"]');
      return { display: script ? /display/i.test(String(script.getAttribute('type') || '')) : false };
    }
    if (tag === 'script' && /^math\/tex/i.test(String(el.getAttribute('type') || ''))) {
      return { display: /mode\s*=\s*display/i.test(String(el.getAttribute('type') || '')) };
    }
    return null;
  }
  function webTex(el) {
    if (!el) return '';
    try {
      const script = el.querySelector && el.querySelector('script[type^="math/tex"]');
      if (script && script.textContent && script.textContent.trim()) return script.textContent.trim();
      const annotation = el.querySelector && el.querySelector('annotation[encoding="application/x-tex"], annotation[encoding="application/x-tex-mml-chtml"], annotation');
      if (annotation && annotation.textContent && annotation.textContent.trim()) return annotation.textContent.trim();
    } catch {}
    const attr = el.getAttribute && (el.getAttribute('data-mjx-tex') || el.getAttribute('data-tex'));
    if (attr) return attr.trim();
    if (webTag(el) === 'script') return String(el.textContent || '').trim();
    return '';
  }
  function webMathMarkdown(el) {
    const tex = webTex(el);
    if (!tex) return '';
    const math = webIsMath(el) || { display: false };
    return math.display ? '$$' + tex + '$$' : '$' + tex + '$';
  }
  function webInlineCode(text) {
    const value = String(text || '').replace(/\s+/g, ' ').trim();
    if (!value) return '';
    const fence = value.includes('`') ? '``' : '`';
    return fence + value + fence;
  }
  function webCodeBlock(pre) {
    const code = pre.querySelector && pre.querySelector('code');
    const raw = String((code || pre).textContent || '').replace(/\r\n?/g, '\n').replace(/^\n+|\n+$/g, '');
    if (!raw.trim()) return '';
    const match = String((code && code.getAttribute('class')) || pre.getAttribute('class') || '').match(/\blanguage-([\w+-]+)/i);
    return '```' + (match ? match[1] : '') + '\n' + raw + '\n```';
  }
  function webInline(node) {
    if (node.nodeType === 3) return String(node.nodeValue || '');
    if (node.nodeType !== 1) return '';
    const tag = webTag(node);
    if (webIsMath(node)) return webMathMarkdown(node);
    if (webNoiseTags.has(tag) || webHidden(node)) return '';
    if (String(node.getAttribute('translate') || '').toLowerCase() === 'no') return '';
    if (tag === 'br') return '\n';
    if (tag === 'code') return webInlineCode(node.textContent);
    if (tag === 'img') {
      const alt = String(node.getAttribute('alt') || '').trim();
      return alt ? '![' + alt + ']' : '';
    }
    let out = '';
    for (const child of node.childNodes) out += webInline(child);
    return out;
  }
  function webInlineChildren(node) {
    let out = '';
    for (const child of node.childNodes) out += webInline(child);
    return webCleanInline(out);
  }
  function webHasBlockChild(node) {
    for (const child of node.children || []) {
      if (webIsMath(child)) { if (webIsMath(child).display) return true; continue; }
      if (webBlockTags.has(webTag(child)) || webTag(child) === 'pre' || webTag(child) === 'table' || webTag(child) === 'figure') return true;
    }
    return false;
  }
  function webTable(table) {
    const caption = (() => {
      try {
        const cap = table.querySelector('caption');
        return cap && webVisible(cap) ? webInlineChildren(cap) : '';
      } catch { return ''; }
    })();
    let rows = [];
    try { rows = Array.from(table.querySelectorAll('tr')); } catch {}
    const cells = [];
    for (const row of rows) {
      if (!webVisible(row)) continue;
      const values = Array.from(row.children || []).filter(cell => ['th','td'].includes(webTag(cell)) && webVisible(cell))
        .map(cell => webInlineChildren(cell).replace(/\n+/g, ' ').replace(/\|/g, '\\|') || ' ');
      if (values.length) cells.push(values);
    }
    if (!cells.length) return caption;
    const width = Math.max(...cells.map(row => row.length));
    const line = row => '| ' + Array.from({length: width}, (_, i) => row[i] ?? ' ').join(' | ') + ' |';
    const output = [line(cells[0]), '| ' + Array.from({length: width}, () => '---').join(' | ') + ' |', ...cells.slice(1).map(line)];
    return (caption ? caption + '\n\n' : '') + output.join('\n');
  }
  function webFigure(figure) {
    const parts = [];
    let caption = '';
    try {
      const cap = figure.querySelector('figcaption');
      if (cap && webVisible(cap)) caption = webInlineChildren(cap);
    } catch {}
    try {
      for (const image of Array.from(figure.querySelectorAll('img'))) {
        if (!webVisible(image)) continue;
        const alt = String(image.getAttribute('alt') || '').trim();
        if (alt) parts.push('![' + alt + ']');
      }
    } catch {}
    if (caption) parts.push(caption);
    return parts.join('\n');
  }
  function webList(list, depth) {
    const ordered = webTag(list) === 'ol';
    const lines = [];
    let index = 1;
    for (const item of Array.from(list.children || [])) {
      if (webTag(item) !== 'li' || !webVisible(item)) continue;
      let inline = '';
      const nested = [];
      for (const child of item.childNodes) {
        if (child.nodeType === 1 && ['ul', 'ol'].includes(webTag(child))) nested.push(child);
        else inline += webInline(child);
      }
      const text = webCleanInline(inline).replace(/\n+/g, ' ').trim();
      const indent = '  '.repeat(depth);
      if (text) lines.push(indent + (ordered ? index + '. ' : '- ') + text);
      index += 1;
      for (const sub of nested) {
        const value = webList(sub, depth + 1);
        if (value) lines.push(value);
      }
    }
    return lines.join('\n');
  }
  function webBlocks(root) {
    const out = [];
    let buffer = '';
    const flush = () => {
      const text = webCleanInline(buffer);
      if (text) out.push(text);
      buffer = '';
    };
    function visit(node) {
      if (node.nodeType === 3) { buffer += node.nodeValue || ''; return; }
      if (node.nodeType !== 1) return;
      const tag = webTag(node);
      if (webIsMath(node)) {
        const math = webIsMath(node);
        const source = webMathMarkdown(node);
        if (source) {
          if (math.display) { flush(); out.push(source); }
          else buffer += source;
        }
        return;
      }
      if (webNoiseTags.has(tag) || webNoiseRoles.has(String(node.getAttribute('role') || '').toLowerCase())) return;
      if (node.hidden || node.getAttribute('aria-hidden') === 'true' || webStyleHidden(node)) return;
      if (tag === 'br') { buffer += '\n'; return; }
      if (tag === 'pre') { flush(); const block = webCodeBlock(node); if (block) out.push(block); return; }
      if (/^h[1-6]$/.test(tag)) {
        flush();
        const text = webInlineChildren(node).replace(/\n+/g, ' ').trim();
        if (text) out.push('#'.repeat(Number(tag[1])) + ' ' + text);
        return;
      }
      if (tag === 'table') { flush(); const table = webTable(node); if (table) out.push(table); return; }
      if (tag === 'figure') { flush(); const figure = webFigure(node); if (figure) out.push(figure); return; }
      if (tag === 'ul' || tag === 'ol') { flush(); const list = webList(node, 0); if (list) out.push(list); return; }
      if (tag === 'blockquote') {
        flush();
        const inner = webBlocks(node);
        if (inner.length) out.push(inner.map(block => block.split('\n').map(line => '> ' + line).join('\n')).join('\n\n'));
        return;
      }
      if (tag === 'header' || tag === 'main' || tag === 'article' || tag === 'section' || tag === 'div' ||
          tag === 'p' || tag === 'li' || tag === 'td' || tag === 'th' || tag === 'figcaption' ||
          tag === 'dd' || tag === 'dt' || tag === 'details' || tag === 'summary' || tag === 'center') {
        if (webHasBlockChild(node)) {
          flush();
          out.push(...webBlocks(node));
          return;
        }
        flush();
        const text = webInlineChildren(node);
        if (text) out.push(text);
        return;
      }
      // Inline element directly under the root.
      buffer += webInline(node);
    }
    for (const child of root.childNodes || []) visit(child);
    flush();
    return out;
  }
  function webPickRoot() {
    const score = el => {
      if (!el || !webVisible(el)) return 0;
      const text = String(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
      return text.length;
    };
    let best = null, bestScore = 0;
    for (const selector of ['article', 'main']) {
      for (const candidate of Array.from(document.querySelectorAll(selector))) {
        const value = score(candidate);
        if (value > bestScore) { best = candidate; bestScore = value; }
      }
    }
    const body = document.body || document.documentElement;
    if (!best || bestScore < 80) {
      const bodyScore = score(body);
      if (!best || bodyScore > bestScore) best = body;
    }
    return best;
  }
  function webCapText(text) {
    const clean = String(text || '').replace(/\u00a0/g, ' ').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
    if (typeof TextEncoder === 'undefined') return clean.slice(0, 2000000);
    const encoder = new TextEncoder();
    if (encoder.encode(clean).length <= 2000000) return clean;
    let low = 0, high = clean.length;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      if (encoder.encode(clean.slice(0, mid)).length <= 1999990) low = mid;
      else high = mid - 1;
    }
    return clean.slice(0, low).replace(/\s+\S*$/, '').trimEnd() + '\n\n...';
  }
  function webMetaDescription() {
    if (typeof document.querySelector !== 'function') return '';
    const tag = document.querySelector('meta[name="description"], meta[property="og:description"], meta[name="twitter:description"]');
    return String(tag?.getAttribute?.('content') || '').replace(/\s+/g, ' ').trim().slice(0, 1500);
  }
  globalThis.noetisExtractWebPage = () => {
    try {
      const description = webMetaDescription();
      const root = webPickRoot();
      if (!root) return { url: location.href, title: document.title || '', description, text: '' };
      const blocks = webBlocks(root);
      return { url: location.href, title: document.title || '', description, text: webCapText(blocks.join('\n\n')) };
    } catch (_) {
      return { url: location.href, title: document.title || '', description: '', text: '' };
    }
  };

  function webSelectionPayload() {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
    const range = selection.getRangeAt(0);
    const startNode = range.startContainer;
    const start = startNode && startNode.nodeType === 1 ? startNode : startNode && startNode.parentElement;
    if (!start || start.closest('input,textarea,select,option,[contenteditable="true"]')) return null;
    const quote = String(selection.toString() || '').replace(/\u00a0/g, ' ').replace(/[ \t]+\n/g, '\n')
      .replace(/\n{3,}/g, '\n\n').trim();
    if (!quote) return null;
    let rect = null;
    try { rect = range.getBoundingClientRect(); } catch {}
    if (!rect || (!rect.width && !rect.height)) {
      try { const rects = range.getClientRects(); if (rects && rects.length) rect = rects[0]; } catch {}
    }
    if (!rect || !Number.isFinite(rect.left) || !Number.isFinite(rect.top)) return null;
    let context = '';
    const flat = quote.replace(/\s+/g, ' ');
    const block = start.closest('p,li,td,th,figcaption,blockquote,h1,h2,h3,h4,h5,h6,pre,article,section,main');
    const source = block || document.body;
    if (source) {
      const body = String(source.innerText || source.textContent || '').replace(/\s+/g, ' ').trim();
      const at = body.indexOf(flat);
      context = at >= 0 ? body.slice(Math.max(0, at - 300), Math.min(body.length, at + flat.length + 300)) : body.slice(0, 1200);
    }
    return {
      quote,
      context: context.slice(0, 1600),
      rect: { x: rect.left, y: rect.top, width: rect.width, height: rect.height },
      url: location.href,
      title: document.title || '',
    };
  }
  let webSelectionSignature = '', webSelectionTimer = 0;
  function reportWebSelection() {
    const payload = webSelectionPayload();
    const signature = payload ? [payload.url, payload.quote, Math.round(payload.rect.x), Math.round(payload.rect.y),
      Math.round(payload.rect.width), Math.round(payload.rect.height)].join('\0') : '';
    if (signature === webSelectionSignature) return;
    webSelectionSignature = signature;
    ipcRenderer.send('noetis:web-selection', payload);
  }
  function scheduleWebSelection(delay) {
    clearTimeout(webSelectionTimer);
    webSelectionTimer = setTimeout(reportWebSelection, delay);
  }
  document.addEventListener('selectionchange', () => scheduleWebSelection(50));
  window.addEventListener('mouseup', () => scheduleWebSelection(10), true);
  window.addEventListener('keyup', event => {
    if (event.shiftKey || ['Shift', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) {
      scheduleWebSelection(10);
    }
  }, true);
  window.addEventListener('scroll', () => {
    if (!webSelectionSignature) return;
    clearTimeout(webSelectionTimer);
    webSelectionSignature = '';
    ipcRenderer.send('noetis:web-selection', null);
  }, { passive: true, capture: true });

})();
