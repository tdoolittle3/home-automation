// Input: keyboard + mouse (pointer lock) on desktop, virtual stick + drag-look
// + buttons on touch. Everything is folded into one small state object that
// the game loop reads each frame — main.js never touches DOM events.

const STICK_RADIUS = 50; // px of thumb travel for full speed
const MOUSE_SENS = 0.0022; // rad per px
const TOUCH_SENS = 0.005;

export function createControls({ canvas, onToggleFly, onStart }) {
  const state = {
    move: { x: 0, z: 0 }, // strafe right +, forward + ; magnitude ≤ 1
    lookDX: 0, // accumulated since last read
    lookDY: 0,
    up: false, // jump / ascend
    down: false, // descend (fly)
    sprint: false,
    fire: false, // trigger held (left mouse / SHOOT)
    active: false, // started (pointer locked on desktop, tapped on touch)
  };
  let jumpQueued = false; // set on press, consumed by the next grounded step
  let fireQueued = false; // same idea: a click between two frames still shoots
  let mouseFire = false;

  const touch = matchMedia('(pointer: coarse)').matches || 'ontouchstart' in window;
  const keys = new Set();
  const $ = (id) => document.getElementById(id);

  // ---- start overlay ----
  const start = $('start');
  if (touch) {
    $('start-help-desktop').hidden = true;
    $('start-help-touch').hidden = false;
  }
  start.addEventListener('click', () => {
    if (touch) {
      state.active = true;
      start.hidden = true;
      $('touch').hidden = false;
      // Best effort: fullscreen + landscape. Both are refused silently on
      // browsers that don't allow them (iOS Safari), which is fine.
      document.documentElement.requestFullscreen?.().then(
        () => screen.orientation?.lock?.('landscape').catch(() => {}),
        () => {},
      );
    } else {
      canvas.requestPointerLock?.();
    }
    onStart?.();
  });

  // ---- desktop ----
  document.addEventListener('pointerlockchange', () => {
    state.active = document.pointerLockElement === canvas;
    start.hidden = state.active;
    if (!state.active) {
      keys.clear();
      mouseFire = false;
    }
  });
  // Left button shoots, but only once the mouse is locked: the click that
  // starts the game (and locks it) doesn't fire.
  document.addEventListener('mousedown', (e) => {
    if (document.pointerLockElement !== canvas || e.button !== 0) return;
    mouseFire = true;
    fireQueued = true;
  });
  document.addEventListener('mouseup', (e) => {
    if (e.button === 0) mouseFire = false;
  });
  document.addEventListener('mousemove', (e) => {
    if (document.pointerLockElement !== canvas) return;
    state.lookDX += e.movementX * MOUSE_SENS;
    state.lookDY += e.movementY * MOUSE_SENS;
  });
  window.addEventListener('keydown', (e) => {
    if (e.code === 'KeyF' && !e.repeat) onToggleFly?.();
    if (e.code === 'Space' && !e.repeat) jumpQueued = true;
    keys.add(e.code);
    if (e.code === 'Space') e.preventDefault();
  });
  window.addEventListener('keyup', (e) => keys.delete(e.code));
  window.addEventListener('blur', () => keys.clear());

  // ---- touch ----
  const stick = $('stick');
  const knob = $('knob');
  let stickId = null;
  let stickOrigin = null;
  let stickVec = { x: 0, z: 0 };
  let lookId = null;
  let lookLast = null;

  function setKnob(dx, dy) {
    knob.style.transform = `translate(${dx}px, ${dy}px)`;
  }

  window.addEventListener(
    'pointerdown',
    (e) => {
      if (e.pointerType !== 'touch' || !state.active) return;
      if (e.target.closest && e.target.closest('#buttons, #btn-shoot')) return;
      if (e.clientX < window.innerWidth * 0.45 && stickId === null) {
        stickId = e.pointerId;
        stickOrigin = { x: e.clientX, y: e.clientY };
        stick.style.opacity = '1';
      } else if (lookId === null) {
        lookId = e.pointerId;
        lookLast = { x: e.clientX, y: e.clientY };
      }
    },
    { passive: true },
  );
  window.addEventListener(
    'pointermove',
    (e) => {
      if (e.pointerId === stickId) {
        let dx = e.clientX - stickOrigin.x;
        let dy = e.clientY - stickOrigin.y;
        const len = Math.hypot(dx, dy);
        if (len > STICK_RADIUS) {
          dx = (dx / len) * STICK_RADIUS;
          dy = (dy / len) * STICK_RADIUS;
        }
        setKnob(dx, dy);
        stickVec = { x: dx / STICK_RADIUS, z: -dy / STICK_RADIUS };
      } else if (e.pointerId === lookId) {
        state.lookDX += (e.clientX - lookLast.x) * TOUCH_SENS;
        state.lookDY += (e.clientY - lookLast.y) * TOUCH_SENS;
        lookLast = { x: e.clientX, y: e.clientY };
      }
    },
    { passive: true },
  );
  const release = (e) => {
    if (e.pointerId === stickId) {
      stickId = null;
      stickVec = { x: 0, z: 0 };
      setKnob(0, 0);
      stick.style.opacity = '';
    } else if (e.pointerId === lookId) {
      lookId = null;
    }
  };
  window.addEventListener('pointerup', release);
  window.addEventListener('pointercancel', release);

  // Hold-to-act buttons. Pointer capture keeps the press alive if the thumb
  // slides off the button.
  // SHOOT works the same way: hold = auto-fire (main.js sets the rate).
  const hold = { up: false, down: false, fire: false };
  for (const [id, key] of [['btn-up', 'up'], ['btn-down', 'down'], ['btn-shoot', 'fire']]) {
    const b = $(id);
    b.addEventListener('pointerdown', (e) => {
      try {
        b.setPointerCapture(e.pointerId);
      } catch {} // synthetic events (tests) have no capturable pointer
      hold[key] = true;
      if (key === 'up') jumpQueued = true;
      if (key === 'fire') fireQueued = true;
      b.classList.add('held');
    });
    const off = () => {
      hold[key] = false;
      b.classList.remove('held');
    };
    b.addEventListener('pointerup', off);
    b.addEventListener('pointercancel', off);
    b.addEventListener('lostpointercapture', off);
  }
  $('btn-fly').addEventListener('click', () => onToggleFly?.());

  // ---- per-frame read ----
  function read() {
    let x = 0;
    let z = 0;
    if (keys.has('KeyW') || keys.has('ArrowUp')) z += 1;
    if (keys.has('KeyS') || keys.has('ArrowDown')) z -= 1;
    if (keys.has('KeyD') || keys.has('ArrowRight')) x += 1;
    if (keys.has('KeyA') || keys.has('ArrowLeft')) x -= 1;
    if (x || z) {
      const len = Math.hypot(x, z);
      x /= len;
      z /= len;
    }
    x += stickVec.x;
    z += stickVec.z;
    const len = Math.hypot(x, z);
    if (len > 1) {
      x /= len;
      z /= len;
    }
    state.move.x = x;
    state.move.z = z;
    state.up = keys.has('Space') || hold.up;
    state.down = keys.has('ShiftLeft') || keys.has('ShiftRight') || keys.has('KeyC') || hold.down;
    state.sprint = keys.has('ShiftLeft') || keys.has('ShiftRight');
    state.fire = mouseFire || hold.fire;
    return state;
  }

  function consumeJump() {
    const j = jumpQueued;
    jumpQueued = false;
    return j;
  }

  function consumeFire() {
    const f = fireQueued;
    fireQueued = false;
    return f;
  }

  function consumeLook() {
    const d = { dx: state.lookDX, dy: state.lookDY };
    state.lookDX = 0;
    state.lookDY = 0;
    return d;
  }

  // Reflect fly/walk in the touch buttons.
  function setFlyUI(fly) {
    $('btn-fly').classList.toggle('on', fly);
    $('btn-fly').textContent = fly ? 'WALK' : 'FLY';
    $('btn-up').textContent = fly ? '▲' : 'JUMP';
    $('btn-down').hidden = !fly;
  }

  return { state, read, consumeLook, consumeJump, consumeFire, setFlyUI, touch };
}
