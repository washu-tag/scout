// Lets the report viewer embedded in a chat message cover this page and go back
// ({type: 'scout:viewer-fill', fill}). It answers whether the viewer now covers
// the page, so where this page's layout prevents it, the viewer can fall back to
// full screen. Only the viewer's own frame can ask, and only for itself.
(function () {
  var viewerOrigin = 'https://report-viewer.${server_hostname}';
  var filled = null;
  var observer = null;

  function restore() {
    if (observer) observer.disconnect();
    observer = null;
    filled = null;
    document.querySelectorAll('[data-scout-fill], [data-scout-fill-path]').forEach(function (n) {
      n.removeAttribute('data-scout-fill');
      n.removeAttribute('data-scout-fill-path');
    });
  }

  function covers(frame) {
    var r = frame.getBoundingClientRect();
    if (Math.abs(r.left) > 1 || Math.abs(r.top) > 1) return false;
    if (Math.abs(r.width - innerWidth) > 1 || Math.abs(r.height - innerHeight) > 1) return false;
    for (var i = 0; i <= 4; i++) {
      for (var j = 0; j <= 4; j++) {
        var x = Math.min(innerWidth - 1, (innerWidth * i) / 4);
        var y = Math.min(innerHeight - 1, (innerHeight * j) / 4);
        if (document.elementFromPoint(x, y) !== frame) return false;
      }
    }
    return true;
  }

  function fill(frame) {
    restore();
    frame.setAttribute('data-scout-fill', '');
    for (var n = frame.parentElement; n && n !== document.documentElement; n = n.parentElement) {
      n.setAttribute('data-scout-fill-path', '');
    }
    if (!covers(frame)) {
      restore();
      return false;
    }
    filled = frame;
    observer = new MutationObserver(function () {
      if (filled && !filled.isConnected) restore();
    });
    observer.observe(document.body, { childList: true, subtree: true });
    return true;
  }

  window.addEventListener('message', function (e) {
    if (e.origin !== viewerOrigin || !e.data || e.data.type !== 'scout:viewer-fill') return;
    var frame = Array.prototype.find.call(document.querySelectorAll('iframe'), function (f) {
      return f.contentWindow === e.source;
    });
    if (!frame) return;
    var now = false;
    if (e.data.fill === true) now = fill(frame);
    else if (filled === frame) restore();
    e.source.postMessage({ type: 'scout:viewer-fill', fill: now }, e.origin);
  });
})();
