// Tells the launchpad which page this app is on while the launchpad frames it,
// so its address bar follows. Sends only this page's address, only to the launchpad.
// Opened on its own on a subdomain of the launchpad's host (a new tab from inside
// this app, which the edge doesn't redirect), the page reopens inside the launchpad.
// On any other host (a port-forward, say) it stays where it is.
(function () {
  var launchpad = 'https://${server_hostname}';
  function clean(href) {
    var url = new URL(href, window.location.href);
    if (url.origin !== window.location.origin) return null;
    if (url.searchParams.has('XNAT_CSRF')) url.searchParams.delete('XNAT_CSRF');
    return url.href;
  }
  if (window.parent === window) {
    var here = new URL(clean(window.location.href));
    if (here.hostname.endsWith('.' + new URL(launchpad).hostname)) {
      window.location.replace(
        launchpad + '/open/' + here.host + here.pathname + here.search + here.hash,
      );
    }
    return;
  }
  var last = '';
  function report() {
    var href = clean(window.location.href);
    if (href === last) return;
    last = href;
    window.parent.postMessage({ type: 'scout:location', href: href }, launchpad);
  }
  report();
  window.addEventListener('popstate', report);
  window.addEventListener('hashchange', report);
  window.setInterval(report, 500);

  // A page this script doesn't run on (XNAT's viewer, for one) can't report
  // itself, so name where a link-style navigation is going; the launchpad uses it
  // only if the frame then loads a new page. Form posts and downloads are left out.
  if (!window.navigation) return;
  window.navigation.addEventListener('navigate', function (event) {
    if (event.destination.sameDocument || event.formData || event.downloadRequest) return;
    var href = clean(event.destination.url);
    if (href) window.parent.postMessage({ type: 'scout:leaving', href: href }, launchpad);
  });
})();
// Lets the report viewer embedded in a chat message cover this page and go back.
// A viewer sends {type: 'scout:viewer-fill', id, fill}: fill true or false to
// change it, or no fill to ask whether this page can (canFill). Each answer
// carries the request's id and whether the viewer now covers the page; a viewer
// that loses the page to another is told so. Only report-viewer's own frames can
// ask, and only about themselves. A frame that loads a new page is let go.
(function () {
  var viewerOrigin = 'https://report-viewer.${server_hostname}';
  var filled = null;
  var marked = [];
  var observer = null;
  var styled = false;

  function addStyle() {
    if (styled) return;
    styled = true;
    var style = document.createElement('style');
    // An iframe can't rise above the stacking contexts it sits in, so each
    // element around it is raised too.
    style.textContent =
      'iframe[data-scout-fill] { position: fixed !important; inset: 0 !important;' +
      ' width: 100% !important; height: 100% !important; max-width: none !important;' +
      ' margin: 0 !important; border-radius: 0 !important; z-index: 2147483647 !important; }' +
      ' [data-scout-fill-path] { z-index: 2147483647 !important; }';
    document.head.appendChild(style);
  }

  function mark(frame) {
    addStyle();
    frame.setAttribute('data-scout-fill', '');
    marked.push(frame);
    for (var n = frame.parentElement; n && n !== document.documentElement; n = n.parentElement) {
      n.setAttribute('data-scout-fill-path', '');
      marked.push(n);
    }
  }

  function unmark() {
    marked.forEach(function (n) {
      n.removeAttribute('data-scout-fill');
      n.removeAttribute('data-scout-fill-path');
    });
    marked = [];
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

  // Marked and unmarked in one task, so nothing is painted in between.
  function canCover(frame) {
    mark(frame);
    var ok = covers(frame);
    unmark();
    return ok;
  }

  function tell(frame, answer) {
    if (frame.contentWindow) {
      frame.contentWindow.postMessage(
        Object.assign({ type: 'scout:viewer-fill' }, answer),
        viewerOrigin,
      );
    }
  }

  function onLoad() {
    release();
  }

  function release() {
    if (observer) observer.disconnect();
    observer = null;
    if (filled) filled.removeEventListener('load', onLoad);
    filled = null;
    unmark();
  }

  function fill(frame) {
    if (filled === frame) return true;
    if (filled) {
      var previous = filled;
      release();
      tell(previous, { fill: false });
    }
    mark(frame);
    if (!covers(frame)) {
      unmark();
      return false;
    }
    filled = frame;
    frame.addEventListener('load', onLoad);
    observer = new MutationObserver(function () {
      if (filled && !filled.isConnected) release();
    });
    observer.observe(document.body, { childList: true, subtree: true });
    return true;
  }

  function frameOf(source) {
    return Array.prototype.find.call(document.querySelectorAll('iframe'), function (f) {
      return f.contentWindow === source;
    });
  }

  window.addEventListener('message', function (e) {
    if (e.origin !== viewerOrigin) {
      return;
    }
    var data = e.data;
    if (!data || data.type !== 'scout:viewer-fill') return;
    var frame = frameOf(e.source);
    if (!frame) return;
    var answer = { id: data.id };
    if (data.fill === true) {
      answer.fill = fill(frame);
      if (!answer.fill) answer.canFill = false;
    } else if (data.fill === false) {
      if (filled === frame) release();
      answer.fill = false;
    } else {
      answer.fill = filled === frame;
      answer.canFill = filled !== null || canCover(frame);
    }
    e.source.postMessage(Object.assign({ type: 'scout:viewer-fill' }, answer), e.origin);
  });
})();
