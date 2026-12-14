// Opening animation: sloppy SLOP, then the stamp. Runs only with JS and without
// prefers-reduced-motion; any scroll, wheel, key or tap jumps to the final state.
(function () {
  if (!window.matchMedia || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  var root = document.documentElement;
  var DURATION = 1400; // ms, keep in step with style.css
  var events = ['wheel', 'scroll', 'keydown', 'pointerdown', 'touchstart'];
  var timer;

  function finish() {
    clearTimeout(timer);
    root.classList.remove('intro');
    events.forEach(function (e) { removeEventListener(e, finish, true); });
  }

  root.classList.add('intro');
  timer = setTimeout(finish, DURATION);
  events.forEach(function (e) { addEventListener(e, finish, { capture: true, passive: true }); });
})();
