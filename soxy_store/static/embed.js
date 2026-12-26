/* The host receives a request to start checkout. Always verify it on your server. */
(() => {
  'use strict';
  function mount({target, url, token, onCheckout, title = 'Proxy store', height = 700}) {
    const host = typeof target === 'string' ? document.querySelector(target) : target;
    if (!(host instanceof Element) || typeof onCheckout !== 'function') {
      throw new TypeError('Provide a target element and onCheckout callback');
    }
    const widget = new URL(url);
    const local = widget.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(widget.hostname);
    if ((!local && widget.protocol !== 'https:') || widget.username || widget.password ||
        widget.search || widget.pathname !== '/widget/') {
      throw new TypeError('Expected an HTTPS /widget/ URL');
    }
    const hash = new URLSearchParams(widget.hash.slice(1));
    if (widget.hash && (token !== undefined || hash.size !== 1 || !hash.has('token'))) {
      throw new TypeError('Supply exactly one session token');
    }
    const secret = token ?? hash.get('token');
    if (typeof secret !== 'string' || !/^[!-~]{1,4096}$/.test(secret)) {
      throw new TypeError('Missing or invalid session token');
    }
    widget.hash = new URLSearchParams({token: secret}).toString();
    const frame = document.createElement('iframe');
    frame.title = title;
    frame.referrerPolicy = 'no-referrer';
    frame.width = '100%';
    frame.height = String(Number.isSafeInteger(height) && height > 0 ? height : 700);
    frame.style.border = '0';
    frame.style.display = 'block';
    frame.allow = 'clipboard-write';
    function receive(event) {
      if (!frame.isConnected || !frame.contentWindow || event.source !== frame.contentWindow ||
          event.origin !== widget.origin) return;
      const data = event.data;
      if (!data || data.type !== 'proxysoxy.checkout' || data.currency !== 'RUB' ||
          typeof data.order_id !== 'string' || !/^[0-9a-f]{32}$/.test(data.order_id) ||
          !Number.isSafeInteger(data.amount_minor) || data.amount_minor <= 0) return;
      onCheckout({type: data.type, order_id: data.order_id, amount_minor: data.amount_minor, currency: 'RUB'});
    }
    // Keep the session fragment out of the embedding document's markup.
    window.addEventListener('message', receive);
    host.append(frame);
    frame.contentWindow.location.replace(widget.href);
    return {destroy() {
      window.removeEventListener('message', receive);
      frame.remove();
    }};
  }
  window.ProxySoxy = Object.freeze({mount});
})();
