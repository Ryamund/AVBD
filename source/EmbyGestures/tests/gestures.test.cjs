'use strict';

// Run the actual manifest entry. This fixture models DOM propagation and the two native OSD paths
// checked in Emby 4.10.2.0; it does not claim Chromium rendering or media playback.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(process.argv[2] || path.join(__dirname, '..'));
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'manifest.json'), 'utf8'));
const [entry] = manifest.content_scripts[0].js;
const script = new vm.Script(fs.readFileSync(path.join(root, entry), 'utf8'), { filename: entry });
const nativeRoot = process.argv[3];
const installedInput = nativeRoot && new vm.Script(
  fs.readFileSync(path.join(nativeRoot, 'modules/common/inputmanager.js'), 'utf8'),
  { filename: 'installed-inputmanager.js' }
);

function installedOsdFunctions(source) {
  function block(start, end) {
    const first = source.indexOf(start);
    assert.notEqual(first, -1, start);
    const last = source.indexOf(end, first + start.length);
    assert.notEqual(last, -1, end);
    return source.slice(first, last);
  }
  // Run these slices of the installed module unchanged. Only its DOM and
  // player collaborators are supplied by this fixture.
  return new vm.Script('(function(fixture) {\n' +
    'const { controller, headerElement, playbackManager, focus, layout, opened } = fixture;\n' +
    'const DefaultPointerType = "mouse", _layoutmanager = { default: layout };' +
    'const _focusmanager = { default: focus }, _playbackmanager = { default: playbackManager };' +
    'const _keyboard = { default: { normalizeKeyFromEvent: e => e.key } };' +
    'const isDisplayingLocalVideo = player => !!player, focusMainOsdControls = () => {};' +
    'const VideoOsd = function() {}; const self = controller;\n' +
    block('function startOsdHideTimer(', 'var systemUIHidden') + '\n' +
    block('function shouldOsdBeShown(', 'function onTopMuteButtonClick(') + '\n' +
    block('function rewind(instance,animate)', 'function onOsdClick(') + '\n' +
    block('function onRewindInputCommand(', 'function startOsdHideTimer(') + '\n' +
    block('VideoOsd.prototype.showOsd=', ',VideoOsd.prototype.exit=') + ';\n' +
    block('VideoOsd.prototype.onWindowInputCommand=', ',VideoOsd.prototype.setLockState=') + ';\n' +
    'controller.showOsd = function(...args) { opened(); return VideoOsd.prototype.showOsd.apply(this, args); };' +
    'controller.hideOsd = VideoOsd.prototype.hideOsd;' +
    'controller.handleOsdCommand = VideoOsd.prototype.onWindowInputCommand;\n' +
    '(function() {' + block('this.boundShowOsdDefaultParams=', ',this.boundPointerEnter=') + ';' +
    block('this.boundWindowKeyDown=', '}function destroyOsdResizeObserver(') +
    ';}).call(controller);\n' +
    'var showOsdDefaultParamsTimeout;\n' + block('function clearTimeoutShowOsdDefaultParams()', 'function updateRecordingButton(') +
    'controller.requestDelayedShow = startTimeoutShowOsdDefaultParams;\n' +
    '})(installedOsdFixture);', { filename: 'installed-videoosd-functions.js' });
}

const installedOsd = nativeRoot && installedOsdFunctions(
  fs.readFileSync(path.join(nativeRoot, 'videoosd/videoosd.js'), 'utf8')
);

function installedTransportFunctions(source) {
  const first = source.indexOf('PlaybackManager.prototype.fastForward=function');
  const last = source.indexOf(',PlaybackManager.prototype.frameStepForward=', first);
  assert.ok(first >= 0 && last > first);
  return new vm.Script('(function(exports) {' +
    'const _usersettings={default:{skipForwardLength:()=>30000,skipBackLength:()=>5000}};' +
    'const PlaybackManager=function(){};' + source.slice(first, last) + ';' +
    'exports.fastForward=PlaybackManager.prototype.fastForward;' +
    'exports.rewind=PlaybackManager.prototype.rewind;' +
    '})(installedPlaybackFixture);', { filename: 'installed-playback-seek-functions.js' });
}

const installedTransport = nativeRoot && installedTransportFunctions(
  fs.readFileSync(path.join(nativeRoot, 'modules/common/playback/playbackmanager.js'), 'utf8')
);
const installedMouse = nativeRoot && new vm.Script(
  fs.readFileSync(path.join(nativeRoot, 'modules/input/mouse.js'), 'utf8'),
  { filename: 'installed-mouse.js' }
);
const nativeCursorCss = nativeRoot ? fs.readFileSync(path.join(nativeRoot, 'modules/input/mouse.css'), 'utf8') :
  '.mouseIdle,.mouseIdle button,.mouseIdle select,.mouseIdle input,.mouseIdle textarea,.mouseIdle a,.mouseIdle label{cursor:none!important}';

class Event {
  constructor(type, values = {}) {
    Object.assign(this, values);
    this.type = type;
    this.bubbles = values.bubbles ?? true;
    this.cancelable = values.cancelable ?? true;
    this.defaultPrevented = false;
    this.target = null;
    this.stopped = false;
    this.immediate = false;
    this.eventPhase = 0;
  }
  preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
  stopPropagation() { this.stopped = true; }
  stopImmediatePropagation() { this.stopped = this.immediate = true; }
}

class PointerEvent extends Event {}
class MouseEvent extends Event {}
class KeyboardEvent extends Event {}

class Node {
  constructor(parent = null) {
    this.parentNode = parent;
    this.listeners = new Map();
    this.children = [];
    parent?.children.push(this);
  }
  addEventListener(type, handler, options = {}) {
    const list = this.listeners.get(type) || [];
    const capture = options === true || Boolean(options.capture);
    if (!list.some(record => !record.removed && record.handler === handler && record.capture === capture))
      list.push({ handler, capture });
    this.listeners.set(type, list);
  }
  removeEventListener(type, handler, options = {}) {
    const capture = options === true || Boolean(options.capture);
    const list = this.listeners.get(type) || [];
    for (const record of list)
      if (record.handler === handler && record.capture === capture) record.removed = true;
    this.listeners.set(type, list.filter(record => !record.removed));
  }
  dispatchEvent(event) {
    event.target = this;
    const parents = [];
    for (let node = this; node; node = node.parentNode) parents.push(node);
    const tree = parents.at(-1);
    const outer = tree.delivering;
    tree.delivering = event;
    const deliver = (node, capture) => {
      event.currentTarget = node;
      event.eventPhase = node === event.target ? 2 : capture ? 1 : 3;
      for (const record of [...(node.listeners.get(event.type) || [])]) {
        if (event.immediate) break;
        if (!record.removed && record.capture === capture) record.handler.call(node, event);
      }
    };
    try {
      for (const node of [...parents].reverse()) {
        if (event.stopped) break;
        deliver(node, true);
      }
      for (const node of (event.bubbles ? parents : [this])) {
        if (event.stopped) break;
        deliver(node, false);
      }
      return !event.defaultPrevented;
    } finally {
      tree.delivering = outer;
      event.currentTarget = null;
      event.eventPhase = 0;
    }
  }
}

class Element extends Node {
  constructor(tag, parent, names = '') {
    super(parent);
    this.tagName = tag.toUpperCase();
    this.classes = new Set(names.split(' ').filter(Boolean));
    this.attrs = new Map();
    this.hidden = false;
    this.style = {};
    this.classList = {
      contains: name => this.classes.has(name),
      add: (...list) => list.forEach(name => this.classes.add(name)),
      remove: (...list) => list.forEach(name => this.classes.delete(name)),
      toggle: (name, yes = !this.classes.has(name)) => yes ? Boolean(this.classes.add(name)) : (this.classes.delete(name), false)
    };
  }
  setAttribute(name, value) { this.attrs.set(name, value); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }

  matches(selector) {
    return selector.split(',').some(part => {
      const spec = /^([a-z\d-]+)?((?:\.[\w-]+)*)(.*)$/i.exec(part.trim());
      assert.ok(spec, 'selector outside the fixture model');
      const [, tag, classes, attributes] = spec;
      if (tag && tag.toUpperCase() !== this.tagName) return false;
      if (classes && !classes.split('.').slice(1).every(name => this.classes.has(name))) return false;
      const pattern = /\[([\w-]+)(?:="([^"]*)")?\]/g;
      assert.equal(attributes.replace(pattern, ''), '', 'attribute selector outside the fixture model');
      return [...attributes.matchAll(pattern)].every(([, name, value]) => {
        if (name === 'hidden') return this.hidden;
        return value === undefined ? this.attrs.has(name) : this.getAttribute(name) === value;
      });
    });
  }
  closest(selector) {
    for (let node = this; node instanceof Element; node = node.parentNode)
      if (node.matches(selector)) return node;
    return null;
  }
  contains(child) {
    for (let node = child; node; node = node.parentNode) if (node === this) return true;
    return false;
  }
  append(node) {
    node.remove();
    node.parentNode = this;
    this.children.push(node);
  }
  remove() {
    if (!this.parentNode) return;
    const index = this.parentNode.children.indexOf(this);
    if (index >= 0) this.parentNode.children.splice(index, 1);
    this.parentNode = null;
  }
  get parentElement() { return this.parentNode instanceof Element ? this.parentNode : null; }
  get isConnected() {
    for (let node = this; node; node = node.parentNode) if (node.isDocument) return true;
    return false;
  }
  getClientRects() { return this.isConnected && !this.closest('.hide,[hidden],[aria-hidden="true"]') ? [{}] : []; }
}

function setup(options = {}) {
  let tick = 0, sequence = 0, hit, currentTime = options.currentTime ?? 100;
  const timers = new Map(), captured = new Map(), pressed = new Set();
  const seeks = [], rateChanges = [], commands = [], nativeSeeks = [], osdCommands = [];
  const states = { nativeOpens: 0, selections: 0, drags: 0, outsideClicks: 0, clicks: 0, sliders: 0,
    menu: 0, fullscreen: 0, pauseToggles: 0, focusMoves: 0, progressUpdates: 0, osdShows: 0, osdHides: 0,
    timelinePreviews: 0, popupClicks: 0 };
  const win = new Node();
  win.top = win;
  win.PointerEvent = options.legacyMouse ? undefined : PointerEvent;
  win.devicePixelRatio = 1;
  const moveType = win.PointerEvent ? 'pointermove' : 'mousemove';
  const document = new Node(win);
  document.isDocument = true;
  const html = document.documentElement = new Element('html', document);
  document.head = new Element('head', html);
  document.body = new Element('body', html);
  document.activeElement = document.body;
  document.dir = 'ltr';
  document.createElement = tag => new Element(tag);
  document.elementFromPoint = () => hit;
  const view = new Element('div', document.body, 'view');
  const bottom = new Element('div', view, 'videoOsdBottom hide videoOsdBottom-hidden');
  const main = new Element('div', bottom, 'videoOsdBottom-maincontrols');
  const center = new Element('div', bottom, 'videoOsdBottom-center-controls');
  const pauseButton = new Element('button', center, 'videoOsd-btnPause');
  const volume = new Element('input', main, 'videoOsdVolumeSlider');
  const menu = new Element('div', document.body, 'dialog hide');
  menu.setAttribute('role', 'dialog');
  const settingsMenu = new Element('div', document.body, 'actionSheet hide');
  const slider = new Element('input', main, 'videoOsdPositionSlider');
  slider.setAttribute('role', 'slider');
  const textInput = new Element('input', view);
  textInput.setAttribute('type', 'text');
  const subtitles = new Element('button', main, 'btnSubtitles');
  const settings = new Element('button', main, 'btnVideoOsdSettings');
  const subtitleItem = new Element('button', menu);
  const settingsItem = new Element('button', settingsMenu);
  const fullscreen = new Element('button', bottom);
  const text = new Element('p', document.body);
  const link = new Element('a', document.body);
  const overlayText = new Element('span', view);
  const container = new Element('div', document.body, 'htmlVideoPlayerContainer');
  const video = new Element('video', container, 'htmlvideoplayer');
  Object.assign(video, { readyState: 4, duration: 500, paused: false, currentSrc: 'fixture', videoWidth: 800, videoHeight: 450 });
  const rect = { left: 100, top: 90, width: 800, height: 450, ...options.rect };
  const rectangle = (left, top, width, height) => ({ left, top, width, height, right: left + width, bottom: top + height });
  let panelHeight = options.panelHeight ?? 82;
  const barRectangle = () => rectangle(rect.left, rect.top + rect.height - panelHeight, rect.width, panelHeight);
  container.getBoundingClientRect = video.getBoundingClientRect = () => rectangle(rect.left, rect.top, rect.width, rect.height);
  bottom.getBoundingClientRect = () => bottom.classList.contains('hide') && !/display\s*:\s*flex/i.test(bottom.style.cssText || '') ?
    rectangle(0, 0, 0, 0) : barRectangle();
  slider.getBoundingClientRect = () => rectangle(rect.left + rect.width * 0.05, barRectangle().top + panelHeight * 0.5,
    rect.width * 0.65, panelHeight * 0.15);
  volume.getBoundingClientRect = () => rectangle(rect.left + rect.width * 0.8, barRectangle().top + panelHeight * 0.5,
    rect.width * 0.1, panelHeight * 0.25);
  center.getBoundingClientRect = () => rectangle(rect.left, rect.top + rect.height * 0.45, rect.width, rect.height * 0.1);
  pauseButton.getBoundingClientRect = () => rectangle(rect.left + rect.width * 0.47, center.getBoundingClientRect().top,
    rect.width * 0.06, center.getBoundingClientRect().height);
  const containsPoint = ({ left, top, right, bottom: lower }, x, y) => x >= left && x < right && y >= top && y < lower;
  function playerHit(x, y) {
    if (!containsPoint(container.getBoundingClientRect(), x, y)) return text;
    if (hidden()) return view;
    for (const node of [slider, volume, pauseButton, main, center]) {
      const bounds = node === main ? barRectangle() : node.getBoundingClientRect();
      if (containsPoint(bounds, x, y)) return node;
    }
    return view;
  }
  function resize(next, height, scale = win.devicePixelRatio) {
    Object.assign(rect, next);
    panelHeight = height;
    win.devicePixelRatio = scale;
    win.dispatchEvent(new Event('resize'));
  }
  let rate = 1.25;
  Object.defineProperties(video, {
    currentTime: { get: () => currentTime, set: value => {
      currentTime = value;
      seeks.push(value);
      schedule(() => video.dispatchEvent(new Event('seeked', { bubbles: false })), 35);
      schedule(() => video.dispatchEvent(new Event('timeupdate', { bubbles: false })), 90);
    } },
    playbackRate: { get: () => rate, set: value => { rate = value; rateChanges.push(value); } }
  });
  const all = node => [node, ...node.children.flatMap(all)];
  document.querySelectorAll = selector => all(document.body).filter(node => {
    if (selector === '.htmlVideoPlayerContainer video.htmlvideoplayer') return node === video && video.isConnected;
    return node.matches(selector);
  });
  document.querySelector = selector => document.querySelectorAll(selector)[0] || null;
  function cursorAt(target) {
    const sheets = [nativeCursorCss, ...all(html).filter(el => el.tagName === 'STYLE').map(el => el.textContent)];
    // Minimal cascade for the simple descendant selectors and cursor declarations
    // involved here. Geometry and actual compositor rendering are out of scope.
    const matches = (node, parts) => {
      if (!(node instanceof Element) || !node.matches(parts.at(-1))) return false;
      for (let i = parts.length - 2, parent = node.parentNode; i >= 0; i--, parent = parent.parentNode) {
        while (parent instanceof Element && !parent.matches(parts[i])) parent = parent.parentNode;
        if (!(parent instanceof Element)) return false;
      }
      return true;
    };
    for (let node = target; node instanceof Element; node = node.parentNode) {
      let score = -1, cursor = 'auto';
      for (const sheet of sheets) for (const [, selector, value] of (sheet || '').matchAll(/([^{}]+)\{cursor:\s*(\w+)\s*!important\s*;?\s*\}/g)) {
        for (const part of selector.split(',')) {
          const parts = part.trim().split(/\s+/);
          const specificity = (part.match(/[.\[]/g) || []).length;
          if (specificity >= score && matches(node, parts)) { score = specificity; cursor = value; }
        }
      }
      if (score >= 0) return cursor;
    }
    return 'auto';
  }

  function lose(id) {
    const owner = captured.get(id);
    if (!owner) return;
    captured.delete(id);
    owner.dispatchEvent(new PointerEvent('lostpointercapture', { pointerId: id }));
  }
  if (options.capture !== false) {
    Element.prototype.setPointerCapture = function(id) {
      if (!pressed.has(id)) throw new Error('Inactive pointer');
      captured.set(id, this);
    };
    Element.prototype.releasePointerCapture = function(id) {
      if (captured.get(id) === this) lose(id);
    };
    Element.prototype.hasPointerCapture = function(id) { return captured.get(id) === this; };
  } else {
    for (const method of ['setPointerCapture', 'releasePointerCapture', 'hasPointerCapture'])
      delete Element.prototype[method];
  }

  function schedule(callback, delay) { const id = ++sequence; timers.set(id, { at: tick + delay, callback }); return id; }
  function interval(callback, delay) {
    const id = schedule(callback, delay);
    timers.get(id).interval = delay;
    return id;
  }
  function reveal() {
    // The existing tests use this helper for an intentional reveal, separately
    // from pending native callbacks and the raw pointer listener.
    view.dispatchEvent(new Event('wheel'));
    controller.showOsd();
  }
  function hidden() { return bottom.classList.contains('hide') || bottom.classList.contains('videoOsdBottom-hidden'); }
  view.addEventListener('video-osd-show', () => states.osdShows++);
  for (const type of ['seeked', 'timeupdate']) video.addEventListener(type, () => states.progressUpdates++);
  text.addEventListener('click', () => states.outsideClicks++);
  link.addEventListener('click', () => states.outsideClicks++);
  slider.addEventListener('pointerdown', () => states.sliders++);
  slider.addEventListener('keydown', () => states.sliders++);
  slider.addEventListener('pointermove', () => states.timelinePreviews++);
  subtitles.addEventListener('click', () => { menu.classList.remove('hide'); states.menu++; });
  settings.addEventListener('click', () => settingsMenu.classList.remove('hide'));
  for (const item of [subtitleItem, settingsItem]) item.addEventListener('click', () => states.popupClicks++);
  menu.addEventListener('keydown', () => states.menu++);
  fullscreen.addEventListener('click', () => toggleFullScreen());

  function toggleFullScreen() {
    states.fullscreen++;
    document.fullscreenElement = document.fullscreenElement ? null : html;
    document.dispatchEvent(new Event('fullscreenchange'));
  }
  view.addEventListener(options.clickPath === 'pointerup' ? 'pointerup' : 'click', e => {
    if (e.target === view) { states.clicks++; controller.showOsd(); }
  });
  view.addEventListener('dblclick', () => toggleFullScreen());
  const location = { hostname: 'localhost', port: '8096', hash: '#!/videoosd/videoosd.html' };
  const player = { id: 'htmlvideoplayer', _mediaElement: video, isLocalPlayer: true };
  function seek(direction, selected, amount) {
    assert.equal(selected ?? player, player, 'the native player owns the video element');
    nativeSeeks.push({ direction, event: win.delivering?.type, phase: win.delivering?.eventPhase,
      window: win.delivering?.currentTarget === win });
    video.currentTime = Math.max(0, Math.min(video.duration, video.currentTime + amount));
  }
  const playbackManager = {
    _currentPlayer: player,
    getCurrentPlayer: () => player,
    seekRelative: (ticks, selected) => seek(ticks < 0 ? 'rewind' : 'fastforward', selected, ticks / 1e7),
    fastForward: selected => seek('fastforward', selected, 30),
    rewind: selected => seek('rewind', selected, -5),
    playPause: () => {
      video.paused = !video.paused;
      states.pauseToggles++;
      video.dispatchEvent(new Event(video.paused ? 'pause' : 'play', { bubbles: false }));
    },
    toggleFullscreen: toggleFullScreen
  };
  const focus = { hasExclusiveFocusScope: () => !menu.classList.contains('hide') || !settingsMenu.classList.contains('hide'),
    focus() {}, getCurrentScope: () => !menu.classList.contains('hide') ? menu :
      !settingsMenu.classList.contains('hide') ? settingsMenu : view };
  const layout = { tv: false };
  let delayedShow;
  const controller = {
    view, paused: false, currentPlayer: player, osdBottomElement: bottom, currentVisibleMenu: null,
    bottomTabs: { selectedIndex: () => -1 }, nowPlayingPositionSlider: slider, nowPlayingVolumeSlider: { dragging: false },
    showOsd(timeoutMs = 4000) {
      states.nativeOpens++;
      const opening = hidden();
      this.currentVisibleMenu = 'osd';
      bottom.classList.remove('hide', 'videoOsdBottom-hidden');
      if (opening) view.dispatchEvent(new Event('video-osd-show'));
      timers.delete(this.osdHideTimeout);
      if (timeoutMs && !focus.hasExclusiveFocusScope())
        this.osdHideTimeout = schedule(() => this.boundOnOsdHideTimeout(), timeoutMs);
    },
    hideOsd() { this.currentVisibleMenu = null; bottom.classList.add('videoOsdBottom-hidden'); },
    boundOnOsdHideTimeout() {
      if (focus.hasExclusiveFocusScope()) this.showOsd();
      else if (!this.mouseOverButton && !slider.dragging) this.hideOsd();
    },
    boundShowOsdDefaultParams() { this.showOsd(); },
    requestDelayedShow() {
      timers.delete(delayedShow);
      delayedShow = schedule(() => this.boundShowOsdDefaultParams(), 150);
    },
    boundPointerMove(e) {
      if (e.pointerType === 'touch') return;
      const point = this.lastPointerMoveData;
      if (!point || Math.abs(e.screenX - point.x) >= 10 || Math.abs(e.screenY - point.y) >= 10) {
        this.lastPointerMoveData = { x: e.screenX, y: e.screenY };
        this.showOsd();
      }
    },
    handleOsdCommand(e) {
      if (e.detail.command === 'fastforward' || e.detail.command === 'rewind') e.preventDefault();
      this.showOsd();
    },
    onWindowInputCommandFn(e) {
      const { command } = e.detail;
      osdCommands.push(command);
      if (['right', 'left', 'fastforward', 'rewind'].includes(command)) this.handleOsdCommand(e);
    },
    boundWindowKeyDown(e) {
      if (focus.hasExclusiveFocusScope()) return;
      if (e.key === ' ') {
        if (!e.target.closest('button') && !e.repeat && !slider.dragging) {
          playbackManager.playPause(player);
          schedule(() => this.boundShowOsdDefaultParams(), 100);
        }
      } else if (e.ctrlKey && e.shiftKey && e.key === 'f') {
        e.preventDefault();
        playbackManager.fastForward(player);
      } else if (e.ctrlKey && e.shiftKey && e.key === 'b') {
        e.preventDefault();
        playbackManager.rewind(player);
      } else if (e.key === 'f' && !e.ctrlKey) toggleFullScreen();
    }
  };
  controller.onWindowInputCommandFn = controller.onWindowInputCommandFn.bind(controller);
  const viewManager = { currentViewController: () => controller };
  const focusScope = focus.getCurrentScope;
  function commandElement(source) {
    const scope = focusScope();
    return scope.contains(source) ? source : scope;
  }
  const dom = {
    addEventListener: (target, type, callback, opts) => target.addEventListener(type, callback, opts),
    removeEventListener: (target, type, callback, opts) => target.removeEventListener(type, callback, opts)
  };
  const fakeInput = {
    on: (target, callback, opts) => dom.addEventListener(target, 'command', callback, opts),
    off: (target, callback, opts) => dom.removeEventListener(target, 'command', callback, opts),
    trigger(command, settings) {
      const original = settings?.sourceElement || document.activeElement;
      const detail = { command, originalEvent: settings?.originalEvent, repeat: settings?.repeat, commandOptions: settings };
      // Only the DOM event is simulated. There is no manufactured post-dispatch seek.
      return commandElement(original).dispatchEvent(new Event('command', { detail }));
    }
  };
  const emby = {};
  const realm = vm.createContext({
    window: win, document, location, Element, Event, PointerEvent, MouseEvent, KeyboardEvent,
    CustomEvent: Event, performance: { now: () => tick }, Emby: emby, queueMicrotask,
    setTimeout: schedule,
    setInterval: interval,
    clearInterval(id) { timers.delete(id); },
    clearTimeout(id) { timers.delete(id); },
    Date: class extends Date { static now() { return tick; } },
    getComputedStyle: element => ({ visibility: 'visible', objectFit: element.style.objectFit || 'contain' })
  });
  win.Emby = emby;
  function load() { script.runInContext(realm); }
  load(); // Content scripts run at document start, before Emby registers its OSD.

  if (installedInput) {
    const exports = {};
    const modules = {
      exports, './../dom.js': { default: dom }, './../approuter.js': { default: {} },
      './playback/playbackmanager.js': { default: playbackManager },
      './../focusmanager.js': { default: { getCurrentScope: focusScope, moveLeft: () => true, moveRight: () => true } },
      './servicelocator.js': { appHost: {} }, './../emby-apiclient/events.js': { default: { on() {} } },
      './../layoutmanager.js': { default: { tv: false } }
    };
    realm.define = (dependencies, factory) => factory(...dependencies.map(name => {
      assert.ok(Object.hasOwn(modules, name), 'unexpected native dependency: ' + name);
      return modules[name];
    }));
    installedInput.runInContext(realm);
    assert.equal(emby.InputManager, exports.default, 'installed InputManager supplies the actual dispatcher');
  } else {
    emby.InputManager = fakeInput;
  }
  const input = emby.InputManager;
  if (installedOsd) {
    realm.installedPlaybackFixture = playbackManager;
    installedTransport.runInContext(realm);
    realm.installedOsdFixture = { controller, headerElement: new Element('header', document.body),
      playbackManager, focus, layout, opened: () => states.nativeOpens++ };
    installedOsd.runInContext(realm);
  }
  const hideOsd = controller.hideOsd;
  controller.hideOsd = function() {
    hideOsd.call(this);
    // Model the installed VideoOsd CSS transition-end removing the hidden bar
    // from layout. The native sample performs the same class check before hiding.
    schedule(() => {
      if (!bottom.classList.contains('videoOsdBottom-hidden') || bottom.classList.contains('hide')) return;
      bottom.classList.add('hide');
      view.dispatchEvent(new Event('video-osd-hide'));
    }, 288);
  };
  if (!installedOsd) controller.boundPointerMove = controller.boundPointerMove.bind(controller);
  document.addEventListener(moveType, controller.boundPointerMove);
  let nativeMouse;
  if (installedMouse) {
    const exports = {};
    const modules = {
      exports, './../dom.js': { default: dom }, './../layoutmanager.js': { default: layout },
      './../common/inputmanager.js': { default: input }, './../emby-apiclient/events.js': { default: { on() {}, trigger() {} } },
      './../common/basecomponent.js': { default: function BaseComponent() {} }, './../focusmanager.js': { default: focus }
    };
    realm.define = (dependencies, factory) => factory(...dependencies.map(name => {
      assert.ok(Object.hasOwn(modules, name), 'unexpected mouse dependency: ' + name);
      return modules[name];
    }));
    installedMouse.runInContext(realm);
    nativeMouse = exports.default;
  } else {
    let last, point, controllerTimer;
    const activeClass = 'mouseIdle';
    function observe(e) {
      if (!point) point = [e.screenX, e.screenY];
      else if (Math.abs(point[0] - e.screenX) >= 10 || Math.abs(point[1] - e.screenY) >= 10) {
        point = [e.screenX, e.screenY];
        last = tick;
        document.body.classList.remove(activeClass);
      }
    }
    nativeMouse = {
      requestMouseListening() {
        last = 0;
        controllerTimer = interval(() => { if (tick - last >= 5000) document.body.classList.add(activeClass); }, 5000);
        document.addEventListener(moveType, observe);
      },
      releaseMouseListening() {
        timers.delete(controllerTimer);
        document.removeEventListener(moveType, observe);
        document.body.classList.remove(activeClass);
      }
    };
  }
  nativeMouse.requestMouseListening('videoosd');
  emby.importModule = module => {
    switch (module) {
      case './modules/viewmanager/viewmanager.js': return Promise.resolve(viewManager);
      case './modules/common/playback/playbackmanager.js': return Promise.resolve(playbackManager);
      default: throw new Error('Unexpected Emby module: ' + module);
    }
  };
  // BaseView.onResume attaches the already-bound VideoOsd callback to window in bubble phase.
  input.on(win, controller.onWindowInputCommandFn);
  win.addEventListener('keydown', e => controller.boundWindowKeyDown(e));

  function trigger(command, settings) {
    commands.push(command);
    return input.trigger(command, settings);
  }
  win.addEventListener('keydown', e => {
    if (e.target.closest('input,button,[role="dialog"],.actionSheet')) return;
    if (e.defaultPrevented && !options.duplicateArrowCommand) return;
    let command = new Map([['MediaFastForward', 'fastforward'], ['MediaRewind', 'rewind']]).get(e.key);
    if (!options.noArrowMapping && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) {
      if (!hidden() && !e.shiftKey) { states.focusMoves++; }
      command = e.key === 'ArrowRight' ? (e.shiftKey ? 'fastforward' : 'right') : (e.shiftKey ? 'rewind' : 'left');
    }
    if (command) trigger(command, { sourceElement: e.target,
      originalEvent: e.defaultPrevented && options.duplicateArrowCommand === 'without-source' ? undefined : e, repeat: e.repeat });
  });
  async function ready() {
    video.dispatchEvent(new Event('loadedmetadata', { bubbles: false }));
    await new Promise(resolve => setImmediate(resolve));
  }

  function advance(milliseconds) {
    const end = tick + milliseconds;
    while (true) {
      const next = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) break;
      const [id, timer] = next;
      tick = timer.at;
      if (timer.interval) timer.at += timer.interval;
      else timers.delete(id);
      timer.callback();
    }
    tick = end;
  }
  function pointer(type, target, x = 300, y = 250, values = {}) {
    const { pointerId = 1 } = values;
    if (type === 'pointerdown') pressed.add(pointerId);
    hit = target;
    const event = new PointerEvent(type, {
      pointerId, pointerType: 'mouse', isPrimary: true, button: 0,
      buttons: type === 'pointerup' || type === 'click' || type === 'dblclick' ? 0 : 1,
      clientX: x, clientY: y, screenX: x, screenY: y, detail: type === 'dblclick' ? 2 : 1, ...values
    });
    const physical = ['pointermove', 'pointerup', 'pointercancel'].includes(type);
    ((physical && captured.get(pointerId)) || target).dispatchEvent(event);
    if (type === 'pointerup' || type === 'pointercancel') { pressed.delete(pointerId); lose(pointerId); }
    return event;
  }
  function choose(type, target) {
    const event = new Event(type);
    if (target.dispatchEvent(event)) states[type === 'selectstart' ? 'selections' : 'drags']++;
    return event;
  }
  function key(value, target = view, options = {}) {
    const event = new KeyboardEvent('keydown', { key: value, ...options });
    target.dispatchEvent(event);
    return event;
  }
  function keyCommand(command, target) {
    const originalEvent = new KeyboardEvent('keydown', { key: 'MediaFastForward' });
    originalEvent.target = target;
    return trigger(command, { sourceElement: target, originalEvent });
  }
  function lateMove(x, y = 250) {
    return pointer(moveType, playerHit(x, y), x, y, { buttons: 0 });
  }
  function moveTo(element, x, y) { return pointer(moveType, element, x, y, { buttons: 0 }); }
  function enterBar(x = rect.left + rect.width / 2) { return lateMove(x, rect.top + rect.height - panelHeight / 2); }
  function leaveWindow() {
    html.dispatchEvent(new Event(win.PointerEvent ? 'pointerleave' : 'mouseleave', { bubbles: false, relatedTarget: null }));
  }
  function pauseView() {
    document.removeEventListener(moveType, controller.boundPointerMove);
    input.off(win, controller.onWindowInputCommandFn);
    nativeMouse.releaseMouseListening('videoosd');
    controller.paused = true;
  }
  function resumeView() {
    controller.paused = false;
    document.addEventListener(moveType, controller.boundPointerMove);
    input.on(win, controller.onWindowInputCommandFn);
    nativeMouse.requestMouseListening('videoosd');
  }
  return { win, document, html, location, view, bottom, menu, settingsMenu, slider, textInput, subtitles, fullscreen, text, overlayText, link,
    main, center, pauseButton, volume, settings, subtitleItem, settingsItem, container,
    video, states, seeks, rateChanges, commands, input, nativeSeeks, osdCommands, controller,
    captured, load, advance, pointer, choose, key, ready, keyCommand,
    hidden, reveal, lateMove, moveTo, enterBar, cursorAt, resize, leaveWindow, pauseView, resumeView,
    lose, hint: () => all(html).find(node => node.getAttribute('aria-hidden') === 'true') };
}

function drag(f, from = 300, to = 460, end = f.view) {
  f.pointer('pointerdown', f.view, from);
  f.pointer('pointermove', end, to);
  f.pointer('pointerup', end, to);
}
function click(f, target = f.view, x = 300) {
  f.pointer('pointerdown', target, x);
  f.pointer('pointerup', target, x);
  f.pointer('click', target, x);
}

test('01 single horizontal drag previews target and performs one seek on release', () => {
  const f = setup();
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 460);
  assert.deepEqual(f.seeks, []);
  assert.match(f.hint().textContent, /2:16.*\+36/);
  f.pointer('pointerup', f.view, 460);
  assert.deepEqual(f.seeks, [136]);
  assert.equal(f.captured.size, 0);
  f.advance(550);
  assert.equal(f.hint().hidden, true);
});

test('02 fast consecutive drags keep separate start times and no extra click actions', () => {
  const f = setup();
  drag(f);
  f.pointer('click', f.view, 460);
  drag(f, 460, 300);
  f.pointer('click', f.view, 300);
  assert.deepEqual(f.seeks, [136, 100]);
  assert.equal(f.states.clicks, 0);
  assert.equal(f.captured.size, 0);
});

test('03 capture remains on the video surface when the drag exits its bounds', () => {
  const f = setup();
  f.pointer('pointerdown', f.view);
  assert.equal(f.captured.get(1), f.view, 'a valid press owns pointer capture');
  const moved = f.pointer('pointermove', f.text, 990);
  assert.equal(moved.target, f.view);
  assert.equal(moved.defaultPrevented, true);
  f.pointer('pointerup', f.text, 990);
  assert.equal(f.captured.size, 0);
  assert.equal(f.seeks.length, 1);
});

test('04 a canceled pointer and lost capture leave no pending seek or capture', () => {
  const f = setup();
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 460);
  f.pointer('pointercancel', f.view, 460);
  f.pointer('pointerup', f.view, 470);
  f.advance(550);
  assert.deepEqual(f.seeks, []);
  assert.equal(f.captured.size, 0);
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 460);
  f.lose(1);
  f.pointer('pointerup', f.view, 470);
  assert.deepEqual(f.seeks, []);
  drag(f);
  assert.deepEqual(f.seeks, [136]);
});

test('05 browser selection and element drag defaults are canceled only for the owned gesture', () => {
  const f = setup();
  f.choose('selectstart', f.text);
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.text, 950);
  const defaults = {
    selectstart: f.choose('selectstart', f.text).defaultPrevented,
    dragstart: f.choose('dragstart', f.link).defaultPrevented
  };
  assert.deepEqual(defaults, { selectstart: true, dragstart: true }, 'drag must not select outside text or lift a link');
  f.pointer('pointerup', f.text, 950);
  f.choose('selectstart', f.text);
  f.choose('dragstart', f.link);
  assert.equal(f.states.selections, 2);
  assert.equal(f.states.drags, 1);
});

test('06 external clicks, overlay text and letterboxing stay outside gesture scope', () => {
  const f = setup({ rect: { width: 1000 } });
  click(f, f.link);
  f.pointer('pointerdown', f.overlayText, 370);
  f.pointer('pointermove', f.overlayText, 530);
  f.pointer('pointerup', f.overlayText, 530);
  f.pointer('pointerdown', f.view, 150); // Element bounds include 100px side bars in this fixture.
  f.pointer('pointermove', f.view, 250);
  f.pointer('pointerup', f.view, 250);
  assert.equal(f.states.outsideClicks, 1);
  assert.deepEqual(f.seeks, []);
});

test('07 returning to the starting point and clamped seeks do not write time', () => {
  const f = setup();
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 460);
  f.pointer('pointerup', f.view, 300);
  assert.deepEqual(f.seeks, []);
  const end = setup({ currentTime: 500 });
  drag(end);
  assert.deepEqual(end.seeks, []);
});

test('08 a hidden OSD stays hidden during drag, hold-sized jitter and a release tail', async () => {
  const f = setup();
  await f.ready();
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 304); // Native OSD opens even on its first 4px event.
  assert.equal(f.hidden(), true, 'pre-threshold motion must not wake the native OSD');
  f.pointer('pointermove', f.view, 460);
  f.pointer('pointerup', f.view, 460);
  f.pointer('pointermove', f.view, 462);
  assert.equal(f.hidden(), true);
  assert.deepEqual(f.seeks, [136]);
  f.enterBar(510);
  assert.equal(f.hidden(), false, 'ordinary motion into the controls may still open them');
});

test('09 seek shortcut uses Emby skip settings and keeps a previously hidden OSD hidden', async () => {
  const f = setup();
  await f.ready();
  f.key('ArrowRight');
  assert.equal(f.hidden(), true, 'native command dispatch must not show the OSD for a seek');
  f.key('MediaFastForward');
  f.key('ArrowLeft');
  f.key('MediaRewind');
  f.key('f', f.view, { ctrlKey: true, shiftKey: true });
  assert.deepEqual(f.seeks, [130, 160, 155, 150, 180]);
  assert.equal(f.hidden(), true);
  assert.equal(f.states.nativeOpens, 0);
});

test('10 a visible OSD, timeline and subtitle menu keep native control ownership', async () => {
  const f = setup();
  await f.ready();
  f.reveal();
  drag(f);
  assert.equal(f.hidden(), false, 'owned drag must not force the existing OSD closed');
  assert.deepEqual(f.seeks, [136]);
  f.pointer('pointerdown', f.slider);
  f.pointer('pointerup', f.slider);
  f.key('ArrowLeft', f.slider);
  click(f, f.subtitles);
  f.key('ArrowRight', f.menu);
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 460);
  f.pointer('pointerup', f.view, 460);
  assert.equal(f.states.sliders, 2);
  assert.equal(f.states.menu, 2);
  assert.deepEqual(f.seeks, [136], 'visible controls and an open menu are never taken over');
});

test('11 a recognized double click seeks once in each direction without native fullscreen', () => {
  const f = setup();
  click(f, f.view, 690);
  f.advance(120);
  click(f, f.view, 695);
  f.pointer('dblclick', f.view, 695);
  assert.deepEqual(f.seeks, [110]);
  click(f, f.view, 290);
  f.advance(110);
  click(f, f.view, 293);
  f.pointer('dblclick', f.view, 293);
  f.advance(550);
  assert.deepEqual(f.seeks, [110, 100]);
  assert.equal(f.states.fullscreen, 0);
  assert.equal(f.states.nativeOpens, 0);
});

test('12 hold raises rate and releases or cancels back to the saved rate', () => {
  const f = setup();
  f.pointer('pointerdown', f.view);
  f.advance(510);
  assert.equal(f.video.playbackRate, 2);
  assert.equal(f.hint().textContent, '2×');
  f.pointer('pointerup', f.view);
  assert.equal(f.video.playbackRate, 1.25);
  f.pointer('pointerdown', f.view);
  f.advance(510);
  f.pointer('pointercancel', f.view);
  assert.deepEqual(f.rateChanges, [2, 1.25, 2, 1.25]);
  assert.deepEqual(f.seeks, []);
});

test('13 Emby fullscreen key and button pass through and gestures work in fullscreen', () => {
  const f = setup();
  f.key('f');
  assert.equal(f.document.fullscreenElement, f.html);
  drag(f);
  assert.equal(f.hint().parentNode, f.document.fullscreenElement);
  f.reveal();
  click(f, f.fullscreen);
  assert.equal(f.document.fullscreenElement, null);
  assert.equal(f.states.fullscreen, 2);
  assert.deepEqual(f.seeks, [136]);
});

test('14 repeated initialization and route changes do not retain listeners or an old drag', () => {
  const f = setup();
  const count = f.win.listeners.get('pointerdown').length;
  f.load();
  assert.equal(f.win.listeners.get('pointerdown').length, count, 'reinjection leaves exactly one handler');
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.view, 460);
  f.location.hash = '#!/home';
  f.win.dispatchEvent(new Event('hashchange'));
  f.pointer('pointerup', f.view, 460);
  assert.equal(f.captured.size, 0);
  assert.deepEqual(f.seeks, []);
  f.location.hash = '#!/videoosd/videoosd.html?item=2';
  f.win.dispatchEvent(new Event('hashchange'));
  drag(f);
  assert.deepEqual(f.seeks, [136]);
});

test('15 a single click follows the native click or pointerup path exactly once', () => {
  for (const clickPath of ['click', 'pointerup']) {
    const f = setup({ clickPath });
    click(f);
    assert.equal(f.states.clicks, 0);
    f.advance(315);
    assert.equal(f.states.clicks, 1);
    assert.deepEqual(f.seeks, []);
  }
});

test('16 a fresh outside press clears any gesture click suppression and can select text', () => {
  const f = setup();
  drag(f, 300, 990, f.text);
  f.pointer('click', f.text, 990);
  assert.equal(f.states.outsideClicks, 0, 'the completed drag must not become an outside click');
  click(f, f.text, 990);
  assert.equal(f.states.outsideClicks, 1);
  assert.equal(f.choose('selectstart', f.text).defaultPrevented, false);
});

test('17 unavailable pointer capture still protects the active drag and cancels on blur', () => {
  const f = setup({ capture: false });
  f.pointer('pointerdown', f.view);
  f.pointer('pointermove', f.text, 990);
  assert.equal(f.choose('selectstart', f.text).defaultPrevented, true);
  f.win.dispatchEvent(new Event('blur'));
  f.pointer('pointerup', f.text, 990);
  assert.deepEqual(f.seeks, []);
  assert.equal(f.choose('selectstart', f.text).defaultPrevented, false);
});

test('18 manifest and userscript metadata point at the same local playback build', () => {
  const declaration = manifest.content_scripts[0];
  const metadata = fs.readFileSync(path.join(root, entry), 'utf8');
  assert.equal(declaration.run_at, 'document_start');
  assert.deepEqual(declaration.include_globs, ['http://*:8096/web/*']);
  assert.deepEqual(declaration.matches, [...metadata.matchAll(/^\/\/ @match\s+(.+)$/gm)].map(row => row[1].trim()));
  assert.equal(/^\/\/ @version\s+(.+)$/m.exec(metadata)[1].trim(), manifest.version);
  assert.equal(entry, 'emby-gestures.user.js');
});

test('19 commands keep native dispatch when a popup owns focus or native input is unavailable', async () => {
  const dialog = setup();
  await dialog.ready();
  dialog.menu.classList.remove('hide');
  dialog.document.activeElement = dialog.menu;
  dialog.key('ArrowRight');
  assert.deepEqual(dialog.commands, ['right'], 'an open popup prevents conversion to a transport command');
  assert.deepEqual(dialog.seeks, []);

  const unavailable = setup();
  delete unavailable.win.Emby.InputManager;
  await unavailable.ready();
  unavailable.key('ArrowRight');
  assert.deepEqual(unavailable.commands, ['right'], 'unknown native integration leaves the original command alone');
  assert.deepEqual(unavailable.seeks, []);
});

test('20 another pointer does not cancel the owned drag and stale lost-capture is ignored', () => {
  const f = setup();
  f.pointer('pointerdown', f.view);
  f.pointer('pointerdown', f.text, 850, 300, { pointerId: 2, isPrimary: false, pointerType: 'touch' });
  f.pointer('pointercancel', f.text, 850, 300, { pointerId: 2, isPrimary: false, pointerType: 'touch' });
  f.view.dispatchEvent(new PointerEvent('lostpointercapture', { pointerId: 1 }));
  f.pointer('pointermove', f.view, 460);
  f.pointer('pointerup', f.view, 460);
  assert.deepEqual(f.seeks, [136]);
  assert.equal(f.captured.size, 0);
});

test('21 hidden transport commands reach native listeners and seek inside window bubbling', async () => {
  const f = setup();
  await f.ready();
  const observers = [];
  const observe = stage => e => observers.push([stage, e.detail.command, e.eventPhase]);
  f.input.on(f.win, observe('capture'), { capture: true });
  f.input.on(f.view, observe('target'));
  f.input.on(f.document, observe('document'));
  f.input.on(f.win, observe('window'));
  f.key('MediaFastForward');
  f.key('MediaRewind');
  assert.deepEqual(observers, ['fastforward', 'rewind'].flatMap(command =>
    [['capture', command, 1], ['target', command, 2], ['document', command, 3], ['window', command, 3]]),
  'all native InputManager registrations must receive the original command');
  assert.deepEqual(f.seeks, [130, 125]);
  assert.deepEqual(f.nativeSeeks.map(({ event, phase, window }) => [event, phase, window]),
    [['command', 3, true], ['command', 3, true]], 'seek must happen in the native OSD command listener');
  assert.equal(f.hidden(), true);
});

test('22 visible OSD receives its original commands with controls still visible', async () => {
  const f = setup();
  await f.ready();
  f.key('MediaFastForward'); // Use the wrapped controller first.
  f.reveal();
  f.key('MediaFastForward');
  f.key('ArrowLeft');
  assert.deepEqual(f.osdCommands, ['fastforward', 'left']);
  assert.deepEqual(f.seeks, [130], 'the extension must leave visible controls to Emby');
  assert.equal(f.hidden(), false);
});

test('23 seek commands focused in a timeline, input or subtitle menu remain with native listeners', async () => {
  const f = setup();
  await f.ready();
  f.key('MediaFastForward');
  const controls = [];
  for (const [target, name] of [[f.slider, 'timeline'], [f.textInput, 'input'], [f.menu, 'subtitles']]) {
    if (target === f.menu) f.menu.classList.remove('hide');
    f.document.activeElement = target;
    f.input.on(target, e => {
      controls.push([name, e.detail.command, e.eventPhase]);
      e.preventDefault();
      e.stopPropagation();
    });
    f.keyCommand('fastforward', target);
  }
  assert.deepEqual(controls, ['timeline', 'input', 'subtitles'].map(name => [name, 'fastforward', 2]));
  assert.deepEqual(f.seeks, [130]);
  assert.equal(f.hidden(), true);
});

test('24 a command handled by an earlier native listener is not repeated or used to open the OSD', async () => {
  const f = setup();
  await f.ready();
  f.input.on(f.view, e => {
    assert.equal(e.detail.command, 'rewind');
    f.video.currentTime -= 4;
    e.preventDefault();
  });
  f.key('MediaRewind');
  assert.deepEqual(f.seeks, [96]);
  assert.deepEqual(f.osdCommands, []);
  assert.equal(f.hidden(), true);
});

test('25 unknown player identity uses the original OSD listener without seeking the wrong player', async () => {
  const f = setup();
  await f.ready();
  f.controller.currentPlayer = { id: 'cast' };
  f.key('MediaFastForward');
  assert.deepEqual(f.osdCommands, ['fastforward']);
  assert.deepEqual(f.seeks, []);
});

test('26 BaseView pause and resume keep the replacement listener removable and unique', async () => {
  const f = setup();
  await f.ready();
  const listener = f.controller.onWindowInputCommandFn;
  f.key('MediaFastForward');

  // BaseView removes this exact bound callback on pause and reuses it on resume.
  f.controller.paused = true;
  f.input.off(f.win, listener);
  f.location.hash = '#!/home';
  f.win.dispatchEvent(new Event('hashchange'));
  assert.equal(f.win.listeners.get('command').filter(record => !record.capture).length, 0);
  f.key('ArrowRight');
  assert.deepEqual(f.seeks, [130]);

  f.controller.paused = false;
  f.input.on(f.win, listener);
  f.location.hash = '#!/videoosd/videoosd.html?item=2';
  f.win.dispatchEvent(new Event('hashchange'));
  f.key('MediaRewind');
  assert.equal(f.win.listeners.get('command').filter(record => !record.capture).length, 1);
  assert.deepEqual(f.seeks, [130, 125]);
  assert.equal(f.hidden(), true);
});

test('27 hidden mouse forward rebases native movement to the release point', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(300);
  f.controller.hideOsd();
  const shows = f.states.nativeOpens;
  drag(f, 300, 460);
  f.advance(480); // past 1.0.3's extension-only 180ms post-release filter
  f.lateMove(463);
  assert.deepEqual(f.seeks, [136]);
  assert.equal(f.states.progressUpdates, 2);
  assert.equal(f.states.nativeOpens, shows);
  assert.equal(f.hidden(), true);
  f.enterBar(475); // A genuine new move into the playback controls still wakes the OSD.
  assert.equal(f.hidden(), false);
});

test('28 hidden mouse rewind protects the native mousemove fallback too', async () => {
  const f = setup({ legacyMouse: true });
  await f.ready();
  f.lateMove(460);
  f.controller.hideOsd();
  const shows = f.states.nativeOpens;
  drag(f, 460, 300);
  f.advance(320);
  f.lateMove(297);
  assert.deepEqual(f.seeks, [64]);
  assert.equal(f.hidden(), true);
  assert.equal(f.states.nativeOpens, shows);
});

test('29 hidden right key seeks even without an Emby key-to-command mapping', async () => {
  const f = setup({ noArrowMapping: true });
  await f.ready();
  const observed = [];
  f.input.on(f.document, e => observed.push([e.detail.command, e.eventPhase]));
  const pressed = f.key('ArrowRight');
  assert.deepEqual(observed, [['right', 3]]);
  assert.equal(pressed.defaultPrevented, true);
  assert.deepEqual(f.seeks, [130]);
  assert.equal(f.hidden(), true);
});

test('30 hidden left key uses Emby rewind and its own configured step', async () => {
  const f = setup({ noArrowMapping: true });
  await f.ready();
  f.key('ArrowLeft');
  assert.deepEqual(f.seeks, [95]);
  assert.equal(f.hidden(), true);
});

test('31 Shift arrows preserve transport commands without repeating a native delivery', async () => {
  const f = setup({ duplicateArrowCommand: true });
  await f.ready();
  f.key('ArrowLeft', f.view, { shiftKey: true });
  f.key('ArrowRight', f.view, { shiftKey: true });
  assert.deepEqual(f.seeks, [95, 125]);
  assert.equal(f.hidden(), true);
});

test('32 rapid arrows issue exactly one Seek per physical event despite native re-emission', async () => {
  const f = setup({ duplicateArrowCommand: 'without-source' });
  await f.ready();
  const timer = f.controller.osdHideTimeout;
  for (const key of ['ArrowRight', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'ArrowLeft'])
    f.key(key, f.view, { repeat: true });
  assert.deepEqual(f.seeks, [130, 160, 155, 185, 180]);
  assert.equal(f.hidden(), true);
  assert.equal(f.controller.osdHideTimeout, timer);
});

test('33 a pending native OSD callback cannot reopen the bar after either seek path', async () => {
  for (const via of ['mouse', 'keyboard']) {
    const f = setup();
    await f.ready();
    f.controller.requestDelayedShow();
    if (via === 'mouse') drag(f);
    else f.key('ArrowRight');
    f.advance(200);
    assert.deepEqual(f.seeks, [via === 'mouse' ? 136 : 130]);
    assert.equal(f.states.progressUpdates, 2);
    assert.equal(f.states.nativeOpens, 0);
    assert.equal(f.hidden(), true);
    assert.equal(f.controller.osdHideTimeout, undefined);
  }
});

test('34 a visible OSD keeps native arrow navigation and automatic hiding', async () => {
  const f = setup();
  await f.ready();
  f.reveal();
  const first = f.controller.osdHideTimeout;
  assert.equal(f.key('ArrowRight').defaultPrevented, false);
  assert.equal(f.states.focusMoves, 1);
  assert.deepEqual(f.osdCommands, ['right']);
  assert.notEqual(f.controller.osdHideTimeout, first);
  assert.equal(f.hidden(), false);
  f.advance(4001);
  assert.equal(f.hidden(), true);
  assert.deepEqual(f.seeks, []);
});

test('35 subtitle and settings menus end a hidden seek guard and retain native focus', async () => {
  for (const item of ['menu', 'settingsMenu']) {
    const f = setup();
    await f.ready();
    f.key('ArrowRight');
    f[item].classList.remove('hide');
    f.document.activeElement = f[item];
    assert.equal(f.key('ArrowLeft', f[item]).defaultPrevented, false);
    f.controller.requestDelayedShow();
    f.advance(151);
    assert.equal(f.hidden(), false);
    assert.equal(f[item].classList.contains('hide'), false);
    assert.deepEqual(f.seeks, [130]);
  }
});

test('36 intentional timeline use ends the guard and follows native slider events', async () => {
  const f = setup();
  await f.ready();
  f.key('ArrowRight');
  f.document.activeElement = f.slider;
  f.slider.dragging = true;
  f.pointer('pointerdown', f.slider);
  f.controller.requestDelayedShow();
  assert.equal(f.key('ArrowLeft', f.slider).defaultPrevented, false);
  f.advance(151);
  assert.equal(f.hidden(), false);
  assert.equal(f.states.sliders, 2);
  assert.deepEqual(f.seeks, [130]);
});

test('37 pause, resume and fullscreen retain their native behavior after a hidden seek', async () => {
  const f = setup();
  await f.ready();
  f.key('ArrowRight');
  f.key(' ');
  f.advance(101);
  assert.equal(f.video.paused, true);
  assert.equal(f.hidden(), false);
  f.key(' ');
  f.key('f');
  assert.equal(f.video.paused, false);
  assert.equal(f.states.pauseToggles, 2);
  assert.equal(f.document.fullscreenElement, f.html);
  drag(f);
  assert.equal(f.hint().parentNode, f.html);
  assert.deepEqual(f.seeks, [130, 166]);
});

test('38 native keyboard ownership is unchanged in a text input and outside the player', async () => {
  const f = setup();
  await f.ready();
  for (const target of [f.textInput, f.text]) {
    f.document.activeElement = target;
    assert.equal(f.key('ArrowRight', target).defaultPrevented, false);
    assert.equal(f.key('ArrowLeft', target, { shiftKey: true }).defaultPrevented, false);
  }
  assert.deepEqual(f.seeks, []);
});

test('39 repeated mouse seeks keep a previously hidden OSD hidden across delayed movement', async () => {
  const f = setup();
  await f.ready();
  drag(f, 300, 460);
  drag(f, 460, 300);
  drag(f, 300, 420);
  f.advance(450);
  f.lateMove(422);
  assert.deepEqual(f.seeks, [136, 100, 127]);
  assert.equal(f.hidden(), true);
  assert.equal(f.controller.osdHideTimeout, undefined);
});

test('40 the seek guard expires and later native show requests behave normally', async () => {
  const f = setup();
  await f.ready();
  f.key('ArrowRight');
  f.advance(270);
  f.controller.requestDelayedShow();
  f.advance(151);
  assert.deepEqual(f.seeks, [130]);
  assert.equal(f.hidden(), false);
  assert.equal(f.states.nativeOpens, 1);
});

test('41 central picture motion leaves the native OSD hidden', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(420, 300);
  f.lateMove(520, 320);
  assert.equal(f.hidden(), true);
  assert.equal(f.states.osdShows, 0);
  assert.equal(f.controller.osdHideTimeout, undefined);
  const live = setup();
  live.video.duration = Infinity;
  await live.ready();
  live.lateMove(490, 290);
  assert.equal(live.hidden(), true);
});

test('42 motion along the top does not show the bottom bar', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(360, 98);
  f.lateMove(630, 112);
  assert.equal(f.hidden(), true);
  assert.equal(f.states.nativeOpens, 0);
});

test('43 left and right picture areas do not wake the OSD in the mousemove fallback', async () => {
  const f = setup({ legacyMouse: true });
  await f.ready();
  f.lateMove(106, 280);
  f.lateMove(894, 290);
  assert.equal(f.hidden(), true);
  assert.equal(f.states.osdShows, 0);
});

test('44 hidden bar geometry wakes controls and preserves native timeline input', async () => {
  const f = setup();
  await f.ready();
  const children = f.view.children.length;
  const originalStyle = f.bottom.style.cssText;
  f.enterBar();
  assert.equal(f.hidden(), false);
  assert.equal(f.view.children.length, children, 'the wake area adds no hit-testing overlay');
  assert.equal(f.bottom.style.cssText || '', originalStyle || '', 'measurement leaves no style behind');
  const sliderMove = f.lateMove(510, 504);
  assert.equal(sliderMove.target, f.slider);
  assert.equal(sliderMove.defaultPrevented, false);
  f.pointer('pointerdown', f.slider, 510, 504);
  f.pointer('pointerup', f.slider, 510, 504);
  assert.equal(f.states.timelinePreviews, 1);
  assert.equal(f.states.sliders, 1);
  assert.deepEqual(f.seeks, []);
});

test('45 actual play and volume controls retain OSD hover ownership', async () => {
  const f = setup();
  await f.ready();
  f.enterBar();
  assert.equal(f.lateMove(500, 310).target, f.pauseButton);
  f.advance(4050);
  assert.equal(f.hidden(), false);
  assert.equal(f.lateMove(775, 503).target, f.volume);
  assert.equal(f.hidden(), false);
  assert.equal(f.states.osdShows, 1);
});

test('46 subtitle menu keeps native pointer actions and a visible cursor', async () => {
  const f = setup();
  await f.ready();
  f.enterBar();
  click(f, f.subtitles, 735);
  f.moveTo(f.subtitleItem, 549, 319);
  f.advance(10001);
  assert.equal(f.menu.classList.contains('hide'), false);
  assert.equal(f.cursorAt(f.subtitleItem), 'auto');
  click(f, f.subtitleItem, 549);
  assert.equal(f.states.popupClicks, 1);
  assert.deepEqual(f.seeks, []);
});

test('47 leaving controls restarts native hiding even after their earlier timer elapsed', async () => {
  const f = setup();
  await f.ready();
  f.enterBar();
  f.moveTo(f.pauseButton, 500, 310);
  f.advance(4050);
  assert.equal(f.hidden(), false);
  f.lateMove(290, 290);
  f.advance(3900);
  assert.equal(f.hidden(), false);
  f.lateMove(320, 280);
  f.advance(101);
  assert.equal(f.hidden(), true);
});

test('48 rapid enter and leave cycles make one native show transition', async () => {
  const f = setup();
  await f.ready();
  for (let i = 0; i < 5; i++) {
    f.enterBar(550 + i);
    f.advance(40);
    f.lateMove(350, 250);
    f.advance(40);
  }
  assert.equal(f.states.osdShows, 1);
  assert.equal(f.hidden(), false);
  f.advance(4001);
  assert.equal(f.hidden(), true);
});

test('49 an outside element at the same screen height keeps its own pointer events', async () => {
  const f = setup();
  await f.ready();
  let seen = 0;
  f.text.addEventListener('pointermove', () => seen++);
  f.moveTo(f.text, 520, 520);
  assert.equal(seen, 1);
  assert.equal(f.hidden(), true);
  assert.equal(f.states.nativeOpens, 0);
});

test('50 Emby hides the idle cursor independently of the OSD', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(415, 270);
  assert.equal(f.cursorAt(f.view), 'auto');
  f.advance(5001);
  assert.equal(f.cursorAt(f.view), 'none');
  f.lateMove(450, 270);
  assert.equal(f.cursorAt(f.view), 'auto');
  assert.equal(f.hidden(), true);
});

test('51 entering the bar restores the cursor below Emby mouse movement threshold', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(500, 457); // The modeled native bar starts at y=458.
  f.advance(5001);
  assert.equal(f.cursorAt(f.view), 'none');
  f.lateMove(500, 459);
  assert.equal(f.hidden(), false);
  assert.equal(f.cursorAt(f.slider), 'auto');
  f.lateMove(430, 380);
  f.advance(10000);
  assert.equal(f.cursorAt(f.view), 'none');
  assert.equal(f.hidden(), true);
});

test('52 native bar positions work in windowed and fullscreen modes', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(520, 265);
  assert.equal(f.hidden(), true);
  f.enterBar();
  assert.equal(f.hidden(), false);
  f.controller.hideOsd();
  f.key('f');
  f.resize({ left: 0, top: 0, width: 1920, height: 1080 }, 118);
  f.lateMove(960, 730);
  assert.equal(f.hidden(), true);
  f.enterBar();
  assert.equal(f.hidden(), false);
  assert.equal(f.document.fullscreenElement, f.html);
});

test('53 zoom and adaptive bar sizing refresh hidden wake geometry', async () => {
  const f = setup({ panelHeight: 70 });
  await f.ready();
  f.lateMove(480, 445);
  assert.equal(f.hidden(), true);
  f.enterBar();
  f.controller.hideOsd();
  f.advance(300);
  assert.equal(f.bottom.classList.contains('hide'), true);
  f.resize({ width: 690, height: 490 }, 146, 1.5);
  f.lateMove(480, 410);
  assert.equal(f.hidden(), true);
  f.lateMove(480, 443); // Inside the enlarged bar, outside the original height.
  assert.equal(f.hidden(), false);
});

test('54 directional and Shift arrows seek while picture motion leaves the OSD hidden', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(410, 250);
  f.key('ArrowRight');
  f.key('ArrowLeft');
  f.key('ArrowRight', f.view, { shiftKey: true });
  f.key('ArrowLeft', f.view, { shiftKey: true });
  assert.deepEqual(f.seeks, [130, 125, 155, 150]);
  assert.equal(f.hidden(), true);
});

test('55 native and mouse seeks do not restart the OSD in the picture', async () => {
  const f = setup();
  await f.ready();
  drag(f);
  f.key('ArrowLeft');
  f.lateMove(510, 290);
  drag(f, 440, 360);
  f.controller.requestDelayedShow();
  f.lateMove(480, 255);
  f.advance(300);
  f.lateMove(520, 270);
  assert.deepEqual(f.seeks, [136, 131, 113]);
  assert.equal(f.states.osdShows, 0);
  assert.equal(f.controller.osdHideTimeout, undefined);
});

test('56 double click and long press keep their independent in-picture inputs', async () => {
  const f = setup();
  await f.ready();
  f.lateMove(610, 230);
  click(f, f.view, 680);
  click(f, f.view, 680);
  f.pointer('pointerdown', f.view);
  f.advance(510);
  assert.equal(f.video.playbackRate, 2);
  f.pointer('pointerup', f.view);
  assert.equal(f.video.playbackRate, 1.25);
  assert.deepEqual(f.seeks, [110]);
  assert.equal(f.hidden(), true);
});

test('57 settings and subtitles stay open during ordinary motion outside their dialogs', async () => {
  for (const [button, panel, item] of [['subtitles', 'menu', 'subtitleItem'], ['settings', 'settingsMenu', 'settingsItem']]) {
    const f = setup();
    await f.ready();
    f.enterBar();
    click(f, f[button], 725);
    f.lateMove(400, 330);
    f.advance(10001);
    assert.equal(f[panel].classList.contains('hide'), false);
    assert.equal(f.cursorAt(f[item]), 'auto');
    click(f, f[item]);
    assert.equal(f.states.popupClicks, 1);
  }
});

test('58 reinitialization and native pause/resume retain one OSD and one cursor listener', async () => {
  const f = setup();
  await f.ready();
  f.load();
  await f.ready();
  assert.equal(f.document.listeners.get('pointermove').length, 2);
  assert.equal(f.document.head.children.filter(node => node.tagName === 'STYLE').length, 1);
  f.pauseView();
  assert.equal(f.document.listeners.get('pointermove').length, 0);
  f.resumeView();
  await f.ready();
  assert.equal(f.document.listeners.get('pointermove').length, 2);
  f.lateMove(390, 260);
  assert.equal(f.hidden(), true);
  f.enterBar();
  f.leaveWindow();
  f.advance(4001);
  assert.equal(f.hidden(), true);
});
