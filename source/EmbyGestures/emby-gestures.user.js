// ==UserScript==
// @name         AVBD · Emby 播放手势
// @namespace    local.avbd.emby
// @version      1.0.5
// @match        http://127.0.0.1/web/*
// @match        http://localhost/web/*
// @match        http://192.168.1.11/web/*
// @run-at       document-start
// @noframes
// @grant        none
// ==/UserScript==
(() => {
  'use strict';
  if (window !== window.top || location.port !== '8096' ||
      !['127.0.0.1', 'localhost', '192.168.1.11'].includes(location.hostname)) return;

  const installed = Symbol.for('local.avbd.emby.gestures');
  if (window[installed]) return;
  window[installed] = true;

  const popup = 'dialog[open],[role="dialog"],[role="menu"],.dialog,.actionSheet';
  const blocked = 'button,a,input,select,textarea,[contenteditable],[role="button"],[role="textbox"],' +
    '[role="slider"],.videoOsdBottom,.videoOsdHeader,.videoosd-tabsslider,.videoosd-tabcontainers,' +
    '.skipIntroContainer,.upNextContainer,.skinHeader,.mainDrawer,' + popup;
  const nativeControls = 'button,a,input,select,textarea,[role="button"],[role="slider"]';
  const playerControls = '.videoOsdBottom,.videoosd-tabsslider,.videoosd-tabcontainers,.skipIntroContainer,.upNextContainer';
  const localPlayback = 'avbd-emby-local-playback';
  const overControls = 'avbd-emby-over-controls';
  const threshold = 12;
  const doubleDelay = 300;
  const replayed = new WeakSet();
  const wrappedOsdListeners = new WeakSet();
  const wrappedMouseListeners = new WeakSet();
  const handledKeys = new WeakSet();
  let active, tap, release, hint, fade;
  let nativePlayback, loadingPlayback;
  let quietSeek, forwardedArrow;
  let hoveredOsd, cursorStyle, layoutRevision = 0;

  function onPlaybackPage() {
    return /^#!?\/videoosd\/videoosd\.html(?:[?&]|$)/i.test(location.hash);
  }

  function hasPicture(video) {
    return video?.isConnected && video.readyState >= 1 && video.videoWidth > 0 &&
      video.videoHeight > 0;
  }

  function hasVideo(video) {
    return hasPicture(video) && Number.isFinite(video.duration) && video.duration > 0;
  }

  function currentVideo() {
    if (!onPlaybackPage()) return;
    const video = document.querySelector('.htmlVideoPlayerContainer video.htmlvideoplayer');
    if (hasVideo(video) && video.getClientRects().length) return video;
  }

  function visible(element) {
    return element?.getClientRects().length && !element.closest('.hide,[hidden],[aria-hidden="true"]') &&
      getComputedStyle(element).visibility !== 'hidden';
  }

  function playerOsd() {
    for (const bottom of document.querySelectorAll('.videoOsdBottom')) {
      const view = bottom.closest('.view');
      if (visible(view)) return { bottom, view };
    }
  }

  function popupOpen() {
    return Array.from(document.querySelectorAll(popup)).some(visible);
  }

  function onSurface(target, video, view) {
    // The blank OSD view and the HTML video are siblings. A descendant of the
    // OSD view may be text, a chapter, or a control even when it overlaps video.
    return target instanceof Element && !target.closest(blocked) &&
      (target === video || target === video.parentElement || target === view);
  }

  function pictureBounds(video) {
    const bounds = video.getBoundingClientRect();
    if (['fill', 'cover'].includes(video.style.objectFit)) return bounds;
    // Emby's auto aspect ratio letterboxes within the 100%-sized video element.
    const scale = Math.min(bounds.width / video.videoWidth, bounds.height / video.videoHeight);
    const width = video.videoWidth * scale;
    const height = video.videoHeight * scale;
    const left = bounds.left + (bounds.width - width) / 2;
    const top = bounds.top + (bounds.height - height) / 2;
    return { left, top, width, height, right: left + width, bottom: top + height };
  }

  function inBounds(bounds, x, y) {
    return bounds.width > 0 && bounds.height > 0 && x >= bounds.left && x < bounds.right &&
      y >= bounds.top && y < bounds.bottom;
  }

  function sameMedia(gesture) {
    return onPlaybackPage() && hasVideo(gesture.video) && gesture.video.currentSrc === gesture.source;
  }

  function osdHidden(osd) {
    return !visible(osd.bottom) || osd.bottom.classList.contains('videoOsdBottom-hidden');
  }

  function osdSnapshot(video, osd) {
    return osd && { video, osd, source: video.currentSrc, hidden: osdHidden(osd) };
  }

  function hiddenSeekPending(seek) {
    return seek && performance.now() < seek.until && sameMedia(seek) &&
      seek.osd.bottom.isConnected && osdHidden(seek.osd);
  }

  function nativeControlBusy(controller) {
    return popupOpen() || document.activeElement?.closest(blocked) ||
      controller?.nowPlayingPositionSlider?.dragging || controller?.nowPlayingVolumeSlider?.dragging;
  }

  function preserveOsd(snapshot, pointer) {
    const controller = nativePlayback?.views.currentViewController();
    if (!snapshot?.hidden || !sameMedia(snapshot) || !osdHidden(snapshot.osd) ||
        controller?.view !== snapshot.osd.view || controller.currentPlayer?._mediaElement !== snapshot.video ||
        nativeControlBusy(controller)) return;

    const atRelease = pointer?.pointerType !== 'touch' &&
      Number.isFinite(pointer?.screenX) && Number.isFinite(pointer?.screenY);
    // Emby measures from its last delivered screen coordinates. Our owned drag
    // never reached that listener, so teach it where the pointer actually stopped.
    if (atRelease) controller.lastPointerMoveData = { x: pointer.screenX, y: pointer.screenY };
    quietSeek = { ...snapshot, point: controller.lastPointerMoveData, until: performance.now() + 260 };
  }

  function enableNativeCursor() {
    if (!cursorStyle) {
      // Emby's mouse.js still owns mouseIdle, including its native idle timer.
      const idle = `body.mouseIdle.${localPlayback}`;
      const scopes = [`${idle}.${overControls}`, ...popup.split(',').map(selector => `${idle} ${selector}`)];
      const nativeIdleTargets = ['', ' button', ' select', ' input', ' textarea', ' a', ' label'];
      cursorStyle = document.createElement('style');
      cursorStyle.textContent = scopes.flatMap(scope => nativeIdleTargets.map(tag => scope + tag)).join(',') +
        '{cursor:auto!important}';
      document.head.append(cursorStyle);
    }
    if (!document.body.classList.contains(localPlayback)) document.body.classList.add(localPlayback);
  }

  function leaveOsdControls(restartTimer) {
    if (!hoveredOsd) return;
    const controller = hoveredOsd;
    hoveredOsd = null;
    document.body?.classList.remove(overControls);
    controller.mouseOverButton = null;
    if (restartTimer && !controller.paused && controller.currentVisibleMenu === 'osd' && !popupOpen() &&
        !controller.nowPlayingPositionSlider?.dragging && !controller.nowPlayingVolumeSlider?.dragging) {
      // With the controls already open, showOsd resumes Emby's normal hide timer.
      controller.showOsd();
    }
  }

  function resetOsdMouse() {
    leaveOsdControls(false);
    document.body?.classList.remove(localPlayback);
  }

  function nativeBarBounds(bottom, viewport, video, cached) {
    const rendered = bottom.getBoundingClientRect();
    if (rendered.height > 0 || !bottom.classList.contains('hide')) return rendered;
    const key = [layoutRevision, window.devicePixelRatio, window.visualViewport?.scale, video.currentSrc,
      viewport.left, viewport.top, viewport.width, viewport.height].join('|');
    if (cached.key === key) return cached.bounds;

    // Emby uses display:none after the native hide transition. Measure its own
    // responsive box without a paint, focus change, or a new hit-testing element.
    const originalStyle = bottom.style.cssText;
    try {
      bottom.style.cssText = `${originalStyle || ''};display:flex!important;visibility:hidden!important;pointer-events:none!important`;
      cached.bounds = bottom.getBoundingClientRect();
      if (cached.bounds.height > 0) cached.key = key;
      return cached.bounds;
    } finally {
      bottom.style.cssText = originalStyle;
    }
  }

  function hitsOsdControls(event, video, osd, cached) {
    const target = event.target;
    if (!(target instanceof Element)) return false;
    const { view, bottom } = osd;
    const control = target.closest(nativeControls);
    if (control) {
      const header = control.closest('.videoOsdHeader');
      const headerControl = header && !header.classList.contains('videoOsdHeader-hidden');
      const playerControl = view.contains(control) && control.closest(playerControls) &&
        (!bottom.contains(control) || !osdHidden(osd));
      if ((headerControl || playerControl) && visible(control)) return true;
    }

    // A fixed center-controls wrapper spans the picture. Only its actual buttons
    // count above. Use the real bottom bar footprint for the blank video surface.
    if (!bottom.contains(target) && !onSurface(target, video, view)) return false;
    const viewport = video.parentElement.getBoundingClientRect();
    const { clientX: x, clientY: y } = event;
    return inBounds(viewport, x, y) && inBounds(nativeBarBounds(bottom, viewport, video, cached), x, y);
  }

  function localMouseVideo(controller) {
    const player = controller.currentPlayer;
    const video = player?._mediaElement;
    if (player?.isLocalPlayer && hasPicture(video) && video.matches('video.htmlvideoplayer') &&
        video.parentElement?.matches('.htmlVideoPlayerContainer')) return video;
  }

  function attachOsdMouse(controller, osd) {
    const original = controller.boundPointerMove;
    if (typeof original !== 'function' || controller.osdBottomElement !== osd.bottom || typeof controller.showOsd !== 'function' ||
        !Object.getOwnPropertyDescriptor(controller, 'boundPointerMove')?.writable) return;
    if (localMouseVideo(controller)) enableNativeCursor();
    if (wrappedMouseListeners.has(original)) return;

    const cache = {};
    const wrapped = event => {
      if (controller.paused || !onPlaybackPage() || nativePlayback.views.currentViewController() !== controller ||
          !osd.view.isConnected || !osd.bottom.isConnected) return;
      const video = localMouseVideo(controller);
      if (!video) {
        resetOsdMouse();
        return original(event);
      }
      if (event.pointerType && event.pointerType !== 'mouse') return original(event);

      enableNativeCursor();
      if (!hitsOsdControls(event, video, osd, cache)) {
        leaveOsdControls(true);
        return;
      }
      if (hoveredOsd !== controller || osdHidden(osd)) {
        if (popupOpen()) return;
        leaveOsdControls(false);
        quietSeek = null;
        hoveredOsd = controller;
        document.body.classList.add(overControls);
        controller.lastPointerMoveData = { x: event.screenX || 0, y: event.screenY || 0 };
        // Emby's zero timeout keeps an entered bar open. Leaving returns to its
        // normal timer, and every DOM pointer event still reaches other listeners.
        controller.showOsd(0);
      }
      controller.mouseOverButton = true;
    };
    const type = window.PointerEvent ? 'pointermove' : 'mousemove';
    controller.boundPointerMove = wrapped;
    document.removeEventListener(type, original);
    document.addEventListener(type, wrapped, { passive: true });
    wrappedMouseListeners.add(wrapped);
  }

  function clock(seconds) {
    const n = Math.floor(Math.max(0, seconds));
    return [Math.floor(n / 3600), Math.floor(n / 60) % 60, n % 60]
      .slice(n >= 3600 ? 0 : 1).map((v, i) => i ? String(v).padStart(2, '0') : v).join(':');
  }

  function show(text) {
    if (!hint) {
      hint = document.createElement('div');
      hint.setAttribute('aria-hidden', 'true');
      hint.style.cssText = 'position:fixed;top:40%;left:50%;transform:translate(-50%,-50%);' +
        'pointer-events:none;z-index:2147483646;background:rgba(0,0,0,.8);color:white;' +
        'padding:.5em 1em;border-radius:.5em;font:600 20px/1.35 system-ui;font-variant-numeric:tabular-nums';
    }
    const parent = document.fullscreenElement || document.body;
    if (hint.parentNode !== parent) parent.append(hint);
    hint.textContent = text;
    hint.hidden = false;
    clearTimeout(fade);
  }

  function hide() {
    clearTimeout(fade);
    if (hint) hint.hidden = true;
  }
  function hideSoon() { clearTimeout(fade); fade = setTimeout(hide, 540); }
  function stop(event) {
    if (event.cancelable) event.preventDefault();
    event.stopImmediatePropagation();
  }

  function targetTime(gesture, delta) {
    const time = Math.max(0, Math.min(gesture.video.duration, gesture.start + delta));
    const change = Math.round(time - gesture.start);
    show(clock(time) + '   ' + (change >= 0 ? '+' : '−') + Math.abs(change) + ' 秒');
    return time;
  }

  function commit(gesture, delta, event) {
    const time = targetTime(gesture, delta);
    if (Math.abs(time - gesture.start) > .001 && Math.abs(time - gesture.video.currentTime) > .001) {
      preserveOsd(gesture.osdAtStart, event);
      gesture.video.currentTime = time;
    }
    hideSoon();
  }

  function dragOffset(gesture, x) {
    return (x - gesture.x) / gesture.width * Math.min(180, gesture.video.duration);
  }

  function motion(gesture, event) {
    const dx = Math.abs(event.clientX - gesture.x), dy = Math.abs(event.clientY - gesture.y);
    if (Math.max(dx, dy) < threshold) return 'tap';
    return dy > dx * .85 ? 'vertical' : 'drag';
  }

  function finish(gesture) {
    active = null; // Release can dispatch lostpointercapture for this same pointer.
    clearTimeout(gesture.timer);
    if (gesture.mode === 'hold' && gesture.video.playbackRate === 2) gesture.video.playbackRate = gesture.rate;
    if (gesture.origin.hasPointerCapture?.(gesture.id)) gesture.origin.releasePointerCapture(gesture.id);
  }

  function flushTap(replay) {
    if (!tap) return;
    const old = tap;
    tap = null;
    clearTimeout(old.timer);
    if (!replay || !old.target.isConnected || !sameMedia(old)) return;
    for (const event of old.events) {
      replayed.add(event);
      old.target.dispatchEvent(event);
    }
  }

  function cancel() {
    if (active) finish(active);
    flushTap(false);
    release = null;
    quietSeek = null;
    hide();
  }

  function rememberRelease(gesture, event, hit) {
    const now = performance.now();
    release = { video: gesture.video, view: gesture.view, origin: gesture.origin, hit,
      id: gesture.id, x: event.clientX, y: event.clientY, until: now + 450, motionUntil: now + 180 };
  }

  function nearRelease(event) {
    return release && (event.pointerId == null || event.pointerId === release.id) &&
      Math.hypot(event.clientX - release.x, event.clientY - release.y) <= 6;
  }

  function on(type, handler) {
    window.addEventListener(type, handler, { capture: true, passive: false });
  }

  on('pointerdown', event => {
    quietSeek = null;
    if (event.button !== 0 || !event.isPrimary) return;
    if (active) {
      if (active.id !== event.pointerId) return;
      cancel();
    }
    release = null;
    const video = currentVideo();
    const osd = video && playerOsd();
    const view = osd?.view;
    if (!video || !onSurface(event.target, video, view) || popupOpen()) { flushTap(true); return; }
    const bounds = pictureBounds(video);
    if (!inBounds(bounds, event.clientX, event.clientY)) { flushTap(true); return; }
    prepareNativeShortcuts();

    const gesture = active = { video, view, source: video.currentSrc, origin: event.target,
      osdAtStart: osdSnapshot(video, osd),
      id: event.pointerId, type: event.pointerType, x: event.clientX, y: event.clientY,
      start: video.currentTime, width: bounds.width,
      side: event.clientX < bounds.left + bounds.width / 2 ? -1 : 1, mode: 'tap' };
    // Prevent the compatible mousedown from starting a selection or HTML drag.
    if (event.cancelable) event.preventDefault();
    try { gesture.origin.setPointerCapture?.(gesture.id); }
    catch { /* A detached target or unsupported capture can still use window listeners. */ }
    gesture.timer = setTimeout(() => {
      if (active !== gesture || !sameMedia(gesture) || video.paused) return;
      flushTap(true);
      gesture.mode = 'hold';
      gesture.rate = video.playbackRate;
      video.playbackRate = 2;
      show('2×');
    }, 500);
  });

  on('pointermove', event => {
    const gesture = active;
    if (!gesture) {
      // Ignore brief residual motion at the release point. Regular motion and controls still reach Emby.
      if (release?.id === event.pointerId && performance.now() < release.motionUntil) {
        if (nearRelease(event) && onSurface(event.target, release.video, release.view) &&
            inBounds(pictureBounds(release.video), event.clientX, event.clientY)) stop(event);
        else release.motionUntil = 0;
      }
      return;
    }
    if (event.pointerId !== gesture.id) return;
    if (!sameMedia(gesture) || (gesture.type === 'mouse' && (event.buttons & 1) === 0)) { cancel(); return; }
    if (gesture.mode === 'tap') {
      const state = motion(gesture, event);
      if (state === 'vertical') { finish(gesture); return; }
      if (state === 'drag') {
        clearTimeout(gesture.timer);
        gesture.mode = 'drag';
        flushTap(true);
      }
    }
    // Emby watches pointermove on document, including the first pre-threshold move.
    stop(event);
    if (gesture.mode === 'drag') targetTime(gesture, dragOffset(gesture, event.clientX));
  });

  for (const type of ['selectstart', 'dragstart']) on(type, event => {
    if (active && (event.pointerId == null || event.pointerId === active.id)) stop(event);
  });
  on('touchmove', event => { if (active?.mode === 'drag' && event.touches.length === 1) stop(event); });
  on('contextmenu', event => {
    if (active && (active.mode === 'hold' || active.type === 'touch')) stop(event);
  });

  on('pointerup', event => {
    if (replayed.has(event)) return;
    const gesture = active;
    if (!gesture || event.pointerId !== gesture.id) return;
    const valid = sameMedia(gesture);
    const state = gesture.mode === 'tap' ? motion(gesture, event) : gesture.mode;
    // Pointer capture retargets pointerup; hit-test to distinguish an actual tap on video.
    const hit = document.elementFromPoint(event.clientX, event.clientY);
    finish(gesture);
    if (!valid || state !== 'tap' || !onSurface(hit, gesture.video, gesture.view) ||
        !inBounds(pictureBounds(gesture.video), event.clientX, event.clientY)) {
      stop(event);
      rememberRelease(gesture, event, hit);
      if (valid && state === 'drag') commit(gesture, dragOffset(gesture, event.clientX), event);
      else hideSoon();
      return;
    }

    stop(event);
    if (tap && tap.video === gesture.video && tap.source === gesture.source && tap.side === gesture.side &&
        tap.type === gesture.type && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) <= 35) {
      flushTap(false);
      commit(gesture, gesture.side * 10, event);
      rememberRelease(gesture, event, hit);
    } else {
      flushTap(true);
      tap = { video: gesture.video, source: gesture.source, target: hit, side: gesture.side, type: gesture.type,
        x: event.clientX, y: event.clientY, events: [new PointerEvent('pointerup', event)],
        timer: setTimeout(() => flushTap(true), doubleDelay) };
    }
  });

  function isGestureClick(event) {
    return event.detail > 0 && nearRelease(event) && performance.now() < release.until &&
      (event.target === release.origin || event.target === release.hit ||
        (event.target instanceof Element && release.hit &&
          event.target.contains(release.origin) && event.target.contains(release.hit)));
  }

  on('click', event => {
    if (replayed.has(event) || event.detail === 0) return;
    if (isGestureClick(event)) { stop(event); return; }
    if (tap?.target === event.target) {
      stop(event);
      tap.events.push(event instanceof PointerEvent ? new PointerEvent('click', event) : new MouseEvent('click', event));
    }
  });
  on('dblclick', event => { if (isGestureClick(event)) stop(event); });

  function keyboardTransport(command) {
    if (command === 'fastforward' || command === 'rewind') return command;
    if (command === 'left' || command === 'right')
      return (command === 'right') !== (document.dir === 'rtl') ? 'fastforward' : 'rewind';
  }

  function hiddenShortcut(controller, playback, target, sourceTarget) {
    const video = currentVideo();
    const osd = video && playerOsd();
    if (!osd || osd.view !== controller?.view || !osdHidden(osd) || nativeControlBusy(controller)) return;

    const eligible = target => (target === document.body || target === document.documentElement ||
      onSurface(target, video, osd.view)) && !target.closest(blocked);
    if (!eligible(target) || !eligible(sourceTarget)) return;

    const player = playback.getCurrentPlayer();
    if (player?.id !== 'htmlvideoplayer' || player !== controller.currentPlayer ||
        player._mediaElement !== video) return;
    return { player, snapshot: osdSnapshot(video, osd) };
  }

  function handleHiddenShortcut(event, controller, playback) {
    const action = keyboardTransport(event.detail?.command);
    if (!action || !event.cancelable) return false;
    const source = event.detail.originalEvent;
    const seenKey = source instanceof KeyboardEvent && handledKeys.has(source);
    const forwardedAgain = source == null && forwardedArrow?.action === action &&
      forwardedArrow.view === controller.view && handledKeys.has(forwardedArrow.key) &&
      hiddenShortcut(controller, playback, event.target, forwardedArrow.key.target);
    if (seenKey || forwardedAgain) {
      event.preventDefault();
      return true;
    }
    if (!(source instanceof KeyboardEvent) || source.isComposing) return false;
    const seek = hiddenShortcut(controller, playback, event.target, source.target);
    if (!seek) return false;

    handledKeys.add(source);
    if (!event.defaultPrevented) {
      event.preventDefault();
      preserveOsd(seek.snapshot);
      if (action === 'fastforward') playback.fastForward(seek.player);
      else playback.rewind(seek.player);
    }
    return true;
  }

  function attachOsdListener(input) {
    const { views, playback } = nativePlayback;
    const controller = views.currentViewController();
    const osd = playerOsd();
    if (!controller || controller.paused || controller.view !== osd?.view) return;
    attachOsdMouse(controller, osd);
    const listener = controller?.onWindowInputCommandFn;
    if (typeof listener !== 'function' || wrappedOsdListeners.has(listener) ||
        !Object.getOwnPropertyDescriptor(controller, 'onWindowInputCommandFn')?.writable) return;

    const showOsd = controller.showOsd;
    if (typeof showOsd === 'function') controller.showOsd = function(...args) {
      // The native delayed callback resolves this method at execution time.
      // Suppress only a transient reopen of the same, previously hidden OSD.
      if (quietSeek?.osd.view === this.view && hiddenSeekPending(quietSeek) && !nativeControlBusy(this)) return;
      return showOsd.apply(this, args);
    };

    const wrapped = event => {
      if (window.Emby?.InputManager !== input || !handleHiddenShortcut(event, controller, playback)) listener(event);
    };
    // BaseView uses this same callback on resume and pause. Replace that one
    // window listener, leaving siblings and the entire DOM event path intact.
    input.on(window, wrapped);
    input.off(window, listener);
    controller.onWindowInputCommandFn = wrapped;
    wrappedOsdListeners.add(wrapped);
  }

  function prepareNativeShortcuts() {
    if (!onPlaybackPage()) return;
    const emby = window.Emby;
    const input = emby?.InputManager;
    if (typeof input?.on !== 'function' || typeof input?.off !== 'function') return;
    if (nativePlayback) { attachOsdListener(input); return; }
    if (loadingPlayback || typeof emby.importModule !== 'function') return;

    loadingPlayback = Promise.resolve().then(() => Promise.all([
      emby.importModule('./modules/viewmanager/viewmanager.js'),
      emby.importModule('./modules/common/playback/playbackmanager.js')
    ])).then(([views, playback]) => {
      if (typeof views?.currentViewController !== 'function' || typeof playback?.getCurrentPlayer !== 'function' ||
          typeof playback.fastForward !== 'function' || typeof playback.rewind !== 'function') return;
      nativePlayback = { views, playback };
      if (window.Emby?.InputManager === input && onPlaybackPage()) attachOsdListener(input);
    }).catch(() => { /* Leave Emby's listener in place if the native modules are unavailable. */ });
  }

  on('DOMContentLoaded', prepareNativeShortcuts);
  on('loadedmetadata', event => {
    if (event.target instanceof Element && event.target.matches('video.htmlvideoplayer')) prepareNativeShortcuts();
  });
  on('command', event => {
    const command = event.detail?.command;
    if (keyboardTransport(command)) prepareNativeShortcuts();
    else if (['play', 'pause', 'playpause', 'select', 'settings', 'subtitles', 'menu', 'togglefullscreen'].includes(command))
      quietSeek = null;
  });
  on('keydown', event => {
    const key = event.key;
    const arrow = key === 'ArrowLeft' || key === 'ArrowRight';
    const direct = event.ctrlKey && event.shiftKey && /^[bf]$/i.test(key);
    if (!arrow && !direct && key !== 'MediaFastForward' && key !== 'MediaRewind') { quietSeek = null; return; }
    if (event.defaultPrevented || event.isComposing || event.altKey || event.metaKey || (arrow && event.ctrlKey)) return;
    prepareNativeShortcuts();
    if (!nativePlayback) return;
    const { views, playback } = nativePlayback;
    const controller = views.currentViewController();
    const seek = hiddenShortcut(controller, playback, event.target, event.target);
    if (!seek) return;
    if (direct) { preserveOsd(seek.snapshot); return; }

    const input = window.Emby?.InputManager;
    if (!arrow || typeof input?.trigger !== 'function' || !wrappedOsdListeners.has(controller.onWindowInputCommandFn)) return;
    const command = key === 'ArrowRight' ? (event.shiftKey ? 'fastforward' : 'right') :
      (event.shiftKey ? 'rewind' : 'left');
    const forwarding = { key: event, action: keyboardTransport(command), view: controller.view };
    forwardedArrow = forwarding;
    // A synchronous native re-emission can omit originalEvent. Scope that
    // deduplication to the current physical key's dispatch.
    queueMicrotask(() => { if (forwardedArrow === forwarding) forwardedArrow = null; });
    input.trigger(command, { sourceElement: event.target, originalEvent: event, repeat: event.repeat });
    if (handledKeys.has(event)) event.preventDefault();
  });
  for (const type of ['pointermove', 'mousemove']) on(type, event => {
    if (!quietSeek) return;
    const controller = nativePlayback?.views.currentViewController();
    // The regional listener clears a seek guard on entry into actual controls.
    // Ordinary picture movement must not let a queued native show callback through.
    if ((!event.pointerType || event.pointerType === 'mouse') &&
        wrappedMouseListeners.has(controller?.boundPointerMove) && controller.view === quietSeek.osd.view &&
        localMouseVideo(controller) === quietSeek.video && hiddenSeekPending(quietSeek)) return;
    const point = quietSeek.point;
    if (!hiddenSeekPending(quietSeek) || !point || !onSurface(event.target, quietSeek.video, quietSeek.osd.view) ||
        Math.abs(point.x - event.screenX) >= 10 || Math.abs(point.y - event.screenY) >= 10) quietSeek = null;
  });
  for (const type of ['wheel', 'fullscreenchange']) on(type, () => { quietSeek = null; });
  for (const type of ['resize', 'fullscreenchange', 'video-osd-hide']) on(type, () => { layoutRevision++; });
  on(window.PointerEvent ? 'pointerleave' : 'mouseleave', event => {
    if (event.target === document.documentElement) leaveOsdControls(true);
  });
  on('hashchange', () => {
    cancel();
    resetOsdMouse();
    if (!nativePlayback) loadingPlayback = null;
    prepareNativeShortcuts();
  });

  on('pointercancel', event => { if (active?.id === event.pointerId) cancel(); });
  on('lostpointercapture', event => {
    if (active?.id === event.pointerId && event.target === active.origin &&
        !active.origin.hasPointerCapture?.(active.id)) cancel();
  });
  on('blur', event => {
    if (event.target === window) { cancel(); leaveOsdControls(true); }
  });
  on('pagehide', () => { cancel(); resetOsdMouse(); });
  on('emptied', event => { if (event.target === active?.video || event.target === tap?.video) cancel(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) cancel(); });
})();
