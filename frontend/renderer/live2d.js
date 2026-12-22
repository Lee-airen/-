/* ============================================================
 * 小星 Live2D 形象模块（方案 B）
 * ------------------------------------------------------------
 * 双模式自动降级：
 *   mode = "live2d"   检测到 vendor/ 里的 pixi 库 + models/xiaoxing/*.model3.json
 *                     → 真 Live2D 模型：眨眼、口型、头部旋转、视线、表情切换
 *   mode = "portrait" 任一前置条件缺失
 *                     → 立绘模式：呼吸浮动、鼠标视差（伪转头）、说话脉动、状态光晕
 *
 * 状态机：idle | thinking | talking | expression:<name>
 * 驱动源：MutationObserver 监听 #messages（app.js 零改动）
 * ============================================================ */
(function () {
  'use strict';

  var DEFAULT_CONFIG = {
    modelRoot: '../models/xiaoxing',
    modelFile: 'xiaoxing.model3.json',
    vendor: {
      pixi: './vendor/pixi.min.js',
      cubismCore: './vendor/live2dcubismcore.min.js',
      live2d: './vendor/pixi-live2d-display/cubism4.min.js'
    },
    portrait: {
      base: './assets/xiaoxing-base.png',
      expressions: './assets/xiaoxing-expressions.png',
      expressionGrid: { cols: 3, rows: 2 },
      expressionMap: { neutral: 0, smile: 1, talk: 2, surprise: 3, sad: 4, wink: 5 }
    },
    motion: {
      breathAmp: 0.012,      // 呼吸缩放幅度
      breathPeriod: 3800,    // 一次呼吸周期 ms
      parallaxMax: 12,       // 鼠标视差最大位移 px
      talkPulse: 0.020,      // 说话时额外脉动
      smoothing: 0.08        // 视差缓动系数
    },
    sizeRatio: 0.36,         // 形象宽度占窗口宽度比例
    minWidth: 180,
    maxWidth: 420
  };

  var S = {
    cfg: null, mode: 'portrait', phase: 'idle',
    inner: null, glow: null, status: null,
    img: null, canvasEl: null, exprEl: null,
    model: null, app: null,
    raf: 0, t0: 0,
    pointer: { x: 0, y: 0 }, eased: { x: 0, y: 0 },
    lastBotCount: 0, lastBotText: '', speakingUntil: 0,
    mood: 'calm', talkTimer: 0
  };

  // 情绪系统 mood → 立绘表情贴图（6 格：neutral/smile/talk/surprise/sad/wink）
  var MOOD_EXPRESSION = {
    calm: 'neutral',
    happy: 'smile',
    gentle: 'smile',
    playful: 'wink',
    shy: 'surprise',
    worried: 'sad',
    tired: 'sad',
    upset: 'neutral'
  };

  // 纯函数：心情 → 表情名；未知心情按平静处理
  function expressionForMood(mood) {
    return MOOD_EXPRESSION[mood] || 'neutral';
  }

  // 纯函数：表情名 → 贴图网格位置（百分比，供 background-position 使用）
  function expressionPosition(name, grid, expressionMap) {
    var cols = (grid && grid.cols) || 3;
    var rows = (grid && grid.rows) || 2;
    var map = expressionMap || {};
    var index = Object.prototype.hasOwnProperty.call(map, name) ? map[name] : 0;
    var col = index % cols;
    var row = Math.floor(index / cols) % rows;
    return {
      x: cols > 1 ? (col * 100) / (cols - 1) : 50,
      y: rows > 1 ? (row * 100) / (rows - 1) : 50
    };
  }

  function el(id) { return document.getElementById(id); }
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  /* ---------- 配置加载 ---------- */
  function loadConfig(done) {
    fetch('./avatar-config.json', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) { S.cfg = merge(DEFAULT_CONFIG, j || {}); done(); })
      .catch(function () { S.cfg = merge(DEFAULT_CONFIG, {}); done(); });
  }

  function merge(base, over) {
    var out = {};
    Object.keys(base).forEach(function (k) {
      var b = base[k], o = over[k];
      out[k] = (b && typeof b === 'object' && !Array.isArray(b))
        ? merge(b, (o && typeof o === 'object' && !Array.isArray(o)) ? o : {})
        : (o === undefined ? b : o);
    });
    Object.keys(over).forEach(function (k) { if (!(k in out)) out[k] = over[k]; });
    return out;
  }

  /* ---------- 布局 ---------- */
  function layout() {
    var w = window.innerWidth;
    var width = clamp(w * S.cfg.sizeRatio, S.cfg.minWidth, S.cfg.maxWidth);
    S.inner.style.width = width + 'px';
    S.inner.style.height = (width * 1.5) + 'px';
  }

  /* ---------- 立绘模式动画 ---------- */
  function tickPortrait(now) {
    var m = S.cfg.motion;
    var t = now - S.t0;
    var breath = Math.sin((t / m.breathPeriod) * Math.PI * 2);
    var scale = 1 + breath * m.breathAmp;

    // 说话脉动：talking 状态下叠加一个高频小幅缩放
    if (S.phase === 'talking' && now < S.speakingUntil) {
      scale += Math.sin(t / 90) * m.talkPulse;
    }

    // 视差缓动（伪转头）
    S.eased.x += (S.pointer.x - S.eased.x) * m.smoothing;
    S.eased.y += (S.pointer.y - S.eased.y) * m.smoothing;

    var dx = S.eased.x * m.parallaxMax;
    var dy = S.eased.y * m.parallaxMax * 0.6;
    var rot = S.eased.x * 1.6;

    if (S.img) {
      S.img.style.transform =
        'translate3d(' + dx.toFixed(2) + 'px,' + dy.toFixed(2) + 'px,0) ' +
        'rotate(' + rot.toFixed(2) + 'deg) scale(' + scale.toFixed(4) + ')';
    }
    if (S.glow) {
      var pulse = S.phase === 'thinking'
        ? 0.55 + 0.45 * Math.sin(t / 260)
        : (S.phase === 'talking' ? 0.75 : 0.25);
      S.glow.style.opacity = pulse.toFixed(3);
    }
    S.raf = requestAnimationFrame(tickPortrait);
  }

  /* ---------- 状态 ---------- */
  function setPhase(p, label) {
    S.phase = p;
    if (S.status) S.status.textContent = label || PHASE_LABEL[p] || '待机';
    if (S.inner) S.inner.setAttribute('data-phase', p);
    if (p === 'talking') {
      S.speakingUntil = performance.now() + 2600;
      // 说话结束后把立绘表情从“张嘴”切回当前心情
      clearTimeout(S.talkTimer);
      S.talkTimer = setTimeout(function () { refreshPortraitExpression(); }, 2640);
    }
    refreshPortraitExpression();
  }
  var PHASE_LABEL = { idle: '待机', thinking: '思考中', talking: '说话中' };

  /* ---------- 立绘表情（情绪 → 表情贴图） ---------- */
  function isTalkingNow() {
    return S.phase === 'talking' && performance.now() < S.speakingUntil;
  }

  // 当前该显示哪张表情：说话中优先“张嘴”，否则跟随心情
  function currentExpressionName() {
    if (S.phase && S.phase.indexOf('expression:') === 0) {
      return S.phase.slice('expression:'.length);
    }
    if (isTalkingNow()) return 'talk';
    return expressionForMood(S.mood);
  }

  function applyPortraitExpression(name) {
    if (!S.exprEl || !S.cfg) return;
    var p = expressionPosition(name, S.cfg.portrait.expressionGrid, S.cfg.portrait.expressionMap);
    S.exprEl.style.backgroundPosition = p.x + '% ' + p.y + '%';
    // neutral 时露出完整立绘底图；其余表情淡入胸像贴图
    var visible = Boolean(name) && name !== 'neutral';
    S.exprEl.classList.toggle('is-visible', visible);
    S.exprEl.dataset.expression = name || 'neutral';
  }

  function refreshPortraitExpression() {
    if (S.mode !== 'portrait') return;
    applyPortraitExpression(currentExpressionName());
  }

  // 由 app.js 在情绪元数据更新时调用
  function setMood(mood) {
    S.mood = (typeof mood === 'string' && mood) ? mood : 'calm';
    if (S.mode === 'live2d' && S.model) {
      var name = expressionForMood(S.mood);
      if (name !== 'neutral') setExpression(name);
    }
    refreshPortraitExpression();
  }

  /* ---------- 检测并加载真 Live2D 模型 ---------- */
  function tryLoadScript(src, cb) {
    var s = document.createElement('script');
    s.src = src; s.async = false;
    s.onload = function () { cb(true); };
    s.onerror = function () { cb(false); };
    document.head.appendChild(s);
  }

  function probeLive2D(cb) {
    // 先探测模型是否存在：没有 moc3 模型时直接走立绘模式，
    // 不再每次启动都白加载 pixi / cubism 运行时（约 780KB）。
    fetch(S.cfg.modelRoot + '/' + S.cfg.modelFile, { method: 'GET' })
      .then(function (r) { return r.ok; })
      .catch(function () { return false; })
      .then(function (hasModel) {
        if (!hasModel) return cb(false);
        tryLoadScript(S.cfg.vendor.pixi, function (okPixi) {
          if (!okPixi || !window.PIXI) return cb(false);
          // Cubism 4 Core 必须在 pixi-live2d-display 之前加载
          tryLoadScript(S.cfg.vendor.cubismCore, function (okCore) {
            if (!okCore || !window.Live2DCubismCore) return cb(false);
            tryLoadScript(S.cfg.vendor.live2d, function (okL2d) {
              if (!okL2d || !window.PIXI || !window.PIXI.live2d) return cb(false);
              cb(true);
            });
          });
        });
      });
  }

  function startLive2D() {
    S.mode = 'live2d';
    console.info('[小星] 形象模式: live2d（已加载 moc3 模型）');
    S.canvasEl.classList.remove('hidden');
    S.img.classList.add('hidden');

    var Live2DModel = window.PIXI.live2d.Live2DModel;
    var width = parseFloat(S.inner.style.width) || 300;

    Live2DModel.from(S.cfg.modelRoot + '/' + S.cfg.modelFile, {
      autoInteract: false
    }).then(function (model) {
      S.app = new window.PIXI.Application({
        view: S.canvasEl,
        width: width,
        height: width * 1.5,
        backgroundAlpha: 0,
        antialias: true
      });
      S.model = model;
      var s = Math.min(S.app.renderer.width / model.width, S.app.renderer.height / model.height) * 0.95;
      model.scale.set(s);
      model.x = (S.app.renderer.width - model.width * s) / 2;
      model.y = (S.app.renderer.height - model.height * s) * 0.98;
      S.app.stage.addChild(model);

      // 头部旋转 + 视线跟随鼠标
      S.canvasEl.addEventListener('pointermove', function (e) {
        var r = S.canvasEl.getBoundingClientRect();
        var nx = ((e.clientX - r.left) / r.width) * 2 - 1;
        var ny = ((e.clientY - r.top) / r.height) * 2 - 1;
        model.internalModel.motionManager;
        if (model.internalModel.coreModel.setParameterValueById) {
          model.internalModel.coreModel.setParameterValueById('ParamAngleX', nx * 30);
          model.internalModel.coreModel.setParameterValueById('ParamAngleY', ny * 20);
          model.internalModel.coreModel.setParameterValueById('ParamAngleZ', nx * -12);
          model.internalModel.coreModel.setParameterValueById('ParamEyeBallX', nx);
          model.internalModel.coreModel.setParameterValueById('ParamEyeBallY', ny);
        }
      });

      // 口型：由 talking 状态驱动 ParamMouthOpenY
      (function mouthLoop() {
        requestAnimationFrame(mouthLoop);
        if (!S.model || !S.model.internalModel.coreModel.setParameterValueById) return;
        var core = S.model.internalModel.coreModel;
        if (S.phase === 'talking' && performance.now() < S.speakingUntil) {
          var v = 0.35 + 0.35 * Math.sin(performance.now() / 80);
          core.setParameterValueById('ParamMouthOpenY', v);
        } else {
          core.setParameterValueById('ParamMouthOpenY', 0);
        }
      })();

      setPhase('idle');
    }).catch(function () {
      // 模型加载失败 → 回落立绘模式
      S.mode = 'portrait';
      S.canvasEl.classList.add('hidden');
      S.img.classList.remove('hidden');
      startPortrait();
    });
  }

  function startPortrait() {
    console.info('[小星] 形象模式: portrait（立绘兜底，未检测到 moc3 模型）');
    S.img.src = S.cfg.portrait.base;
    S.t0 = performance.now();
    cancelAnimationFrame(S.raf);
    S.raf = requestAnimationFrame(tickPortrait);
    setPhase('idle');
    refreshPortraitExpression();
  }

  /* ---------- 表情切换 ----------
   * Live2D 模式走 setExpression；
   * 立绘模式直接切 6 格表情贴图（淡入覆盖底图），2 秒后回到当前心情。
   */
  function setExpression(name) {
    if (S.mode === 'live2d' && S.model && S.model.internalModel.motionManager) {
      var mm = S.model.internalModel.motionManager;
      if (mm.expressions && mm.expressions[name]) {
        mm.expressionManager && mm.expressionManager.setExpression(name);
      }
    }
    setPhase('expression:' + name, '表情 · ' + name);
    setTimeout(function () { if (S.phase.indexOf('expression') === 0) setPhase('idle'); }, 2000);
  }

  /* ---------- 对话状态判定（纯函数，便于单测） ----------
   * 返回 { count: 新的机器人消息计数, action: 'thinking'|'talking'|'idle'|null }
   * 关键：消息数下降（如点了"清空对话"）必须把计数器重置，
   *      否则之后新回复永远满足不了 botMsgs > prev，形象会卡在待机。
   */
  function diffChatState(prevCount, botMsgs, hasTyping, lastText, prevText) {
    if (hasTyping) return { count: prevCount, action: 'thinking' };
    if (botMsgs < prevCount) return { count: botMsgs, action: 'idle' };
    if (botMsgs > prevCount) return { count: botMsgs, action: 'talking' };

    // 流式输出：消息条数不变，但最后一条的文本在往长里长 → 仍然在说话
    if (typeof lastText === 'string' && lastText !== prevText) {
      return { count: prevCount, action: 'talking' };
    }
    return { count: prevCount, action: null };
  }

  /* ---------- 由对话 DOM 驱动状态（app.js 零改动） ---------- */
  function bindChat() {
    var box = el('messages');
    if (!box) return;
    var obs = new MutationObserver(function () {
      var typing = box.querySelector('.typing, #typing-indicator');
      var bots = box.querySelectorAll('.message.bot');
      var botMsgs = bots.length;
      var lastText = bots.length ? (bots[bots.length - 1].textContent || '') : '';

      var d = diffChatState(S.lastBotCount, botMsgs, !!typing, lastText, S.lastBotText);
      S.lastBotCount = d.count;
      S.lastBotText = lastText;

      if (d.action === 'thinking') { setPhase('thinking'); return; }
      if (d.action === 'idle') { setPhase('idle'); return; }

      if (d.action === 'talking') {
        var last = box.querySelectorAll('.message.bot');
        var txt = last.length ? last[last.length - 1].textContent : '';
        // 长回复说话更久：按字符数估算，最短 1.2s 最长 8s
        S.speakingUntil = performance.now() + clamp(txt.length * 55, 1200, 8000);
        setPhase('talking');
        // 表情由情绪系统（setMood）和“说话中”状态共同决定，不再按关键词猜表情
        return;
      }

      // 没有变化：兜底，防止思考状态卡死
      if (S.phase === 'thinking' && !typing) setPhase('idle');
    });
    obs.observe(box, { childList: true, subtree: true });
  }

  /* ---------- 鼠标视差 ---------- */
  function bindPointer() {
    window.addEventListener('pointermove', function (e) {
      S.pointer.x = (e.clientX / window.innerWidth) * 2 - 1;
      S.pointer.y = (e.clientY / window.innerHeight) * 2 - 1;
    });
  }

  /* ---------- 启动 ---------- */
  function boot() {
    S.inner = el('avatar-inner');
    S.glow = el('avatar-glow');
    S.status = el('avatar-status');
    S.img = el('avatar-portrait');
    S.canvasEl = el('avatar-canvas');
    S.exprEl = el('avatar-expression');
    if (!S.inner) return;

    loadConfig(function () {
      layout();
      window.addEventListener('resize', layout);
      bindPointer();
      bindChat();

      var btn = el('btn-avatar-toggle');
      if (btn) btn.addEventListener('click', function () {
        document.getElementById('avatar-stage').classList.toggle('collapsed');
      });

      probeLive2D(function (ok) {
        if (ok) startLive2D(); else startPortrait();
      });
    });
  }

  if (typeof window !== 'undefined') {
    window.XiaoXingAvatar = {
      setPhase: setPhase,
      setExpression: setExpression,
      setMood: setMood,
      mode: function () { return S.mode; }
    };
  }

  // 单测环境：只导出纯函数，不启动 DOM 逻辑
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { diffChatState: diffChatState, expressionForMood: expressionForMood, expressionPosition: expressionPosition };
  } else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
  }
})();
