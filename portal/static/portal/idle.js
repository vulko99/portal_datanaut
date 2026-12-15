// Reload the page once the inactivity limit has passed without mouse or
// keyboard use; the server then signs the user out (portal/idle.py).
(function () {
  var el = document.currentScript;
  var limit = parseInt(el && el.getAttribute('data-seconds'), 10);
  if (!limit) return;
  var last = Date.now();
  ['mousemove', 'mousedown', 'keydown', 'scroll', 'touchstart'].forEach(function (ev) {
    window.addEventListener(ev, function () { last = Date.now(); }, { passive: true });
  });
  setInterval(function () {
    if (Date.now() - last > (limit + 5) * 1000) { window.location.reload(); }
  }, 15000);
})();
