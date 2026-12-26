(() => {
  'use strict';
  function takeSession() {
    const hash = new URLSearchParams(location.hash.slice(1));
    if (location.hash) history.replaceState(null, '', location.pathname + location.search);
    return {
      token: hash.getAll('token').length === 1 ? hash.get('token') : '',
      telegram: hash.has('tgWebAppVersion') || hash.has('tgWebAppData') || Boolean(window.TelegramWebviewProxy)
    };
  }
  const session = takeSession();
  let lang = navigator.language.startsWith('ru') ? 'ru' : 'en';
  const t = (ru, en) => lang === 'ru' ? ru : en;
  const validID = id => typeof id === 'string' && /^[a-f0-9]{32}$/.test(id);
  const positive = n => Number.isSafeInteger(n) && n > 0;
  let root, sheet, profile, mark, parentOrigin, current = 'catalog';
  let selected, days, count = 1, udp = false;
  let view = 0, dialogView = 0, pollTimer, tickTimer, pending, expired = false;


  function el(tag, name, ...children) {
    const node = document.createElement(tag);
    if (name) node.className = name;
    node.append(...children.filter(c => c != null));
    return node;
  }
  const box = (name, ...children) => el('div', name, ...children);
  const span = (text, name) => el('span', name, text);
  const paths = {
    logo: 'm2 8 10-5 10 5-10 5z M2 12l10 5 10-5 M2 16l10 5 10-5',
    catalog: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    proxies: 'M3 4h18v6H3z M3 14h18v6H3z M7 7h1 M7 17h1',
    orders: 'M5 21V3l3 2 4-2 4 2 3-2v18l-3-2-4 2-4-2z M9 10h6 M9 14h4',
    back: 'M15 6l-6 6 6 6',
    arrow: 'M4 12h16 M14 6l6 6-6 6', next: 'M9 6l6 6-6 6',
    search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0z M15 15l6 6',
    check: 'M4 12l5 5 11-11', times: 'M6 6l12 12 M18 6 6 18',
    minus: 'M5 12h14', plus: 'M5 12h14 M12 5v14',
    refresh: 'M20 5v6h-6 M20 11a8 8 0 1 0-2 7',
    copy: 'M8 8h12v13H8z M15 5V3H4v13h1',
    udp: 'M13 2 4 14h7l-1 8 10-12h-8z',
    clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M12 7v5l3 2',
    globe: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z M2 12h20 M12 2c-6 4-6 16 0 20 6-4 6-16 0-20z'
  };
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const path = document.createElementNS(svg.namespaceURI, 'path');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', paths[name]);
    svg.append(path);
    return svg;
  }
  function button(label, fn, name = '') {
    const node = el('button', name, label);
    node.type = 'button';
    node.addEventListener('click', fn);
    return node;
  }
  function control(symbol, label, fn) {
    const b = button(icon(symbol), fn, 'icon-btn');
    b.setAttribute('aria-label', label);
    return b;
  }
  function money(n) {
    return (n / 100).toLocaleString(lang === 'ru' ? 'ru-RU' : 'en-US',
      {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' ₽';
  }
  const date = n => new Date(n * 1000).toLocaleDateString(lang === 'ru' ? 'ru-RU' : 'en-GB',
    {month: 'short', day: 'numeric', year: 'numeric'});
  const term = n => n + t(' дн.', n === 1 ? ' day' : ' days');
  const iso = code => code === 'UK' ? 'GB' : code;
  function country(code) {
    try { return new Intl.DisplayNames([lang], {type:'region'}).of(iso(code)) || code; }
    catch { return code; }
  }
  function flag(code) {
    const emoji = String.fromCodePoint(...[...iso(code)].map(c => c.codePointAt(0) + 127397));
    const label = span(emoji, 'flag');
    label.setAttribute('aria-hidden', 'true');
    return label;
  }

  function brandMark() {
    const mark = box('mark', icon('logo'));
    if (!profile.logo_url) return mark;
    try {
      const url = new URL(profile.logo_url, location.origin);
      if (url.protocol !== 'https:' || url.origin !== location.origin ||
          url.username || url.password) return mark;
      const image = new Image(40,40);
      image.alt = '';
      image.referrerPolicy = 'no-referrer';
      image.onload = () => {
        mark.replaceChildren(image);
        mark.classList.add('custom-mark');
      };
      image.src = url.href;
    } catch { /* Missing or invalid images keep the standard mark. */ }
    return mark;
  }

  function applyAccent(value) {
    if (typeof value !== 'string' || !/^#[a-f0-9]{6}$/i.test(value)) return;
    // Use the higher contrast foreground even for very light and dark brand colors.
    const [r,g,b] = value.slice(1).match(/../g).map(hex=>{
      const c = parseInt(hex,16)/255;
      return c <= .04045 ? c / 12.92 : ((c+.055)/1.055)**2.4;
    });
    const darkInk = .2126*r + .7152*g + .0722*b > .179;
    const html = document.documentElement;
    html.style.setProperty('--brand',value);
    html.style.setProperty('--ink',darkInk ? '#000' : '#fff');
    html.style.setProperty('--tint',darkInk ? '#fff' : '#000');
    html.classList.add('branded');
  }

  function expire() {
    session.token = '';
    expired = true;
    ++view;
    closeSheet();
    root.setAttribute('aria-busy', 'false');
    root.replaceChildren(box('empty', icon('clock'), el('h2', '', t('Откройте магазин заново', 'Reopen the store')),
      span(t('Вернитесь в бот или на сайт магазина за новой ссылкой.', 'Return to the bot or store website for a fresh link.'))));
  }
  async function api(path, body, key) {
    if (!session.token) throw new Error('session');
    const signal = new AbortController();
    const timer = setTimeout(() => signal.abort(), 15000);
    try {
      const headers = {Authorization: 'Bearer ' + session.token, Accept: 'application/json'};
      if (body) {
        headers['Content-Type'] = 'application/json';
        headers['Idempotency-Key'] = key;
      }
      const res = await fetch('/v1/' + path, {
        method: body ? 'POST' : 'GET', headers, body: body && JSON.stringify(body),
        credentials:'omit', cache:'no-store', referrerPolicy:'no-referrer', redirect:'error', signal: signal.signal
      });
      if (res.status === 401) { expire(); throw new Error('session'); }
      const data = await res.json();
      if (!res.ok) {
        const err = new Error(data?.error || 'failed');
        err.rejected = res.status >= 400 && res.status < 500 && ![408, 425].includes(res.status);
        throw err;
      }
      if (expired) throw new Error('session');
      if (!data || typeof data !== 'object') throw new Error('response');
      return data;
    } finally { clearTimeout(timer); }
  }
  function problem(error, retry) {
    const msg = {
      insufficient_balance: t('Недостаточно средств. Обратитесь в магазин.', 'Please contact the store about available funds.'),
      product_unavailable: t('Тариф недоступен. Выберите другой срок или страну.', 'This plan is unavailable. Try another location or duration.'),
      limit: t('Превышен лимит заказа. Уменьшите количество или обратитесь в магазин.', 'Order limit exceeded. Reduce the quantity or contact the store.'),
      quote_expired: t('Цена устарела. Запросите её ещё раз.', 'The price has expired. Request a new quote.'),
      out_of_stock: t('Товар закончился. Обновите каталог.', 'Out of stock. Refresh the catalog.'),
      invalid_order: t('Проверьте параметры заказа.', 'Please check the order details.'),
      rate_limited: t('Повторите через минуту.', 'Try again in a minute.')
    }[error.message];
    const message = box('error', span(typeof msg === 'string' ? msg :
      t('Не удалось получить ответ. Попробуйте ещё раз.', 'Unable to get a response. Please try again.')));
    message.setAttribute('role','alert');
    if (retry) message.append(button(t('Повторить запрос', 'Retry'), retry, 'secondary'));
    return message;
  }
  function closeSheet() {
    ++dialogView;
    clearTimeout(pollTimer);
    clearInterval(tickTimer);
    if (sheet.open) sheet.close();
    sheet.replaceChildren();
  }
  function openSheet(title) {
    closeSheet();
    const heading = el('h2', '', title);
    heading.id = 'sheet-title';
    const body = box('sheet-body');
    sheet.append(box('row sheet-title', heading, control('times', t('Закрыть', 'Close'), closeSheet)), body);
    sheet.showModal();
    return body;
  }
  const rows = (items, empty) => items.length ? items : [box('empty', icon(current), span(empty))];
  function statusTitle(state) {
    const labels = {
      awaiting_payment: t('Ожидает оплаты', 'Awaiting payment'), processing: t('В обработке', 'Processing'),
      issued: t('Выполнен', 'Fulfilled'), review: t('На проверке', 'Under review'),
      declined: t('Отклонён', 'Declined'), expired: t('Срок истёк', 'Expired'), cancelled: t('Отменён', 'Cancelled')
    };
    return Object.hasOwn(labels, state) ? labels[state] : t('Уточняем статус', 'Checking status');
  }
  function statusBadge(state) {
    const color = state === 'issued' ? 'ok' : ['awaiting_payment','processing','review'].includes(state) ? 'wait' : '';
    return span(statusTitle(state), 'badge ' + color);
  }
  function validatedOrder(order) {
    if (!validID(order.id) || !positive(order.amount_minor) ||
        (order.currency && order.currency !== 'RUB') || typeof order.state !== 'string') throw new Error('response');
    return order;
  }
  function describe(order) {
    const p = order.selection || order;
    if (p.kind === 'rotation') return t('Ротация','Rotation') + ' · ' + rotationName(p.package_id);
    const title = p.kind === 'renew' ? t('Продление','Renewal') :
      p.kind === 'udp' ? 'UDP' : t('Статические прокси','Static proxies');
    return [title,p.country && country(p.country),positive(p.count) && p.count + ' IP',
      positive(p.days) && term(p.days),p.udp === true && 'UDP'].filter(Boolean).join(' · ');
  }
  function checkoutURL(link) {
    if (typeof link !== 'string') return null;
    try {
      const url = new URL(link);
      if (url.protocol === 'https:' && !url.username && !url.password) return url.href;
    } catch { /* No hosted checkout. */ }
    return null;
  }
  function websiteParent(origin) {
    if (window.parent === window || session.telegram || !origin) return null;
    try {
      const target = new URL(origin);
      const local = target.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(target.hostname);
      if ((!local && target.protocol !== 'https:') || origin !== target.origin) return null;
      const actual = location.ancestorOrigins?.[0];
      if (actual && actual !== target.origin) return null;
      return target.origin;
    } catch { return null; }
  }
  function orderDetails(order) {
    validatedOrder(order);
    const panel = openSheet(t('Заказ', 'Order'));
    const ticket = dialogView;
    let sent = false;
    const note = el('p','muted');
    const refresh = button(t('Обновить статус','Refresh status'), () => update(), 'secondary');
    const content = box('order-content');
    panel.append(content, note, refresh);
    let busy = false;
    async function update() {
      if (dialogView !== ticket || busy) return;
      clearTimeout(pollTimer);
      busy = refresh.disabled = true;
      try {
        const next = validatedOrder(await api('orders/' + order.id));
        if (dialogView !== ticket) return;
        if (next.id !== order.id || next.amount_minor !== order.amount_minor) throw new Error('response');
        const changed = next.state !== order.state;
        order = next;
        render();
        if (changed && current === 'orders') loadOrders(root.querySelector('main'), view, true);
      } catch {
        if (dialogView !== ticket) return;
        note.textContent = t('Не удалось обновить статус. Проверьте этот заказ позже.',
          'Could not refresh the status. Check this order again later.');
        pollTimer = setTimeout(update, 15000);
      } finally { busy = refresh.disabled = false; }
    }
    function render() {
      clearInterval(tickTimer);
      clearTimeout(pollTimer);
      const waiting = order.state === 'awaiting_payment';
      const timed = positive(order.expires_at);
      const timeLeft = () => Math.max(0, order.expires_at - Math.floor(Date.now()/1000));
      content.replaceChildren(el('strong','',describe(order)),box('row', span('№ ' + order.id, 'reference'), statusBadge(order.state)),
        box('row total', span(t('Итого','Total')), el('strong','',money(order.amount_minor))));
      note.textContent = '';
      refresh.hidden = !['awaiting_payment', 'processing', 'review'].includes(order.state);
      if (waiting) {
        const until = span('', 'countdown');
        const href = checkoutURL(order.checkout_url);
        const price = t('Оплатить ', 'Pay ') + money(order.amount_minor);
        let pay;
        if (parentOrigin && !sent) {
          pay = button(price, () => {
            if (!timed || timeLeft() === 0 || !session.token || sent) return;
            sent = true;
            window.parent.postMessage({type:'proxysoxy.checkout',order_id:order.id,
              amount_minor:order.amount_minor,currency:'RUB'},parentOrigin);
            render();
          }, 'primary');
        } else if (!parentOrigin && href) {
          pay = el('a','primary',price);
          pay.href = href;
          pay.target = '_blank';
          pay.rel = 'noopener noreferrer';
          pay.addEventListener('click', event => { if (!timed || !timeLeft()) event.preventDefault(); });
        }
        if (timed && timeLeft()) {
          if (pay) content.append(pay);
          else if (session.telegram || (!profile.origin && !parentOrigin)) {
            note.textContent = t('Заказ передан магазину. В чате бота нажмите «К оплате» или отправьте /proxy_pay. Сверьте номер и сумму до подтверждения.',
              'The store has your order. In the bot chat tap “К оплате” or send /proxy_pay. Check the order number and total before confirming.');
          } else note.textContent = t('Заказ передан магазину. Завершите оплату в магазине. Статус обновится автоматически.',
            'The store has your order. Complete payment there. The status will update automatically.');
          content.append(until);
          function tick() {
            const left = timeLeft();
            if (!left) {
              clearInterval(tickTimer);
              pay?.remove();
              until.textContent = t('Время оплаты истекло. Проверьте статус.', 'Payment time is up. Check the status.');
              return;
            }
            until.textContent = t('На оплату ', 'Time to pay ') + Math.floor(left / 60) + ':' + String(left%60).padStart(2,'0');
          }
          tick();
          tickTimer = setInterval(tick, 1000);
        } else note.textContent = t('Проверьте срок и статус заказа.', 'Check the order status and expiry.');
      } else if (order.state === 'issued') {
        content.append(button(t('Мои прокси', 'My proxies'), () => navigate('proxies'), 'primary'));
      } else if (['processing','review'].includes(order.state)) {
        note.textContent = t('Проверяем заказ. Повторно платить не нужно.', 'Checking your order. No further payment is needed.');
      }
      if (['processing','awaiting_payment'].includes(order.state)) {
        pollTimer = setTimeout(update, 6000);
      }
    }
    render();
  }

  function requestOrder(body, trigger, feedback) {
    if (pending) {
      if (!pending.busy) retryPanel();
      else feedback.replaceChildren(span(t('Получаем ответ по предыдущему заказу.','Waiting for the previous order.'),'muted'));
      return;
    }
    pending = {key: crypto.randomUUID(), body};
    submit(trigger, feedback, sheet.open ? dialogView : null, view);
  }
  function retryPanel() {
    const panel = openSheet(t('Проверка заказа','Check order'));
    const trigger = button(t('Повторить запрос', 'Retry'), () => submit(trigger,feedback,dialogView,view),'primary');
    const feedback = box('');
    panel.append(span(t('Ответ по предыдущему заказу не получен. Проверьте его перед новым заказом.',
      'The previous order has no response yet. Check it before placing another order.')),trigger,feedback);
  }
  async function submit(trigger, feedback, ticket, generation) {
    if (!pending || pending.busy) return;
    const op = pending;
    op.busy = true;
    trigger.disabled = true;
    trigger.setAttribute('aria-busy','true');
    feedback.replaceChildren();
    const active = () => view === generation && (ticket === null ? !sheet.open : ticket === dialogView);
    try {
      const order = validatedOrder(await api('orders', op.body, op.key));
      pending = null;
      if (active()) orderDetails(order);
      else if (current === 'orders') loadOrders(root.querySelector('main'), view, true);
    } catch (err) {
      if (err.rejected) pending = null;
      if (!active()) return;
      feedback.replaceChildren(problem(err, err.rejected ? null : () => submit(trigger,feedback,ticket,generation)));
    } finally {
      op.busy = false;
      trigger.disabled = false;
      trigger.removeAttribute('aria-busy');
    }
  }

  function periods(items, chosen, onChange) {
    const group = box('segments');
    for (const item of items) {
      const pick = button(item.label, () => {
        for (const b of group.children) b.setAttribute('aria-pressed',String(b===pick));
        onChange(item.value);
      });
      pick.setAttribute('aria-pressed', String(item.value === chosen));
      group.append(pick);
    }
    return group;
  }
  function countries(items, pick) {
    const list = box('countries');
    const search = el('input','');
    search.type = 'search';
    search.placeholder = t('Найти страну', 'Search countries');
    search.setAttribute('aria-label',search.placeholder);
    const total = span(items.length, 'badge');
    const size = t('Страна IP','IP location');
    function filter() {
      const query = search.value.toLowerCase().trim();
      const visible = items.filter(c => (country(c) + ' ' + c).toLowerCase().includes(query));
      total.textContent = visible.length;
      list.replaceChildren(...visible.map(code => {
        const node = button(flag(code), () => {
          pick(code);
          for (const child of list.children) child.setAttribute('aria-pressed', String(child === node));
        },'option');
        node.append(span(country(code)),icon('check'));
        node.setAttribute('aria-pressed', String(selected === code));
        return node;
      }));
      if (!visible.length) list.append(box('empty', t('Нет совпадений','No matches')));
    }
    search.addEventListener('input', filter);
    filter();
    return box('country-list',box('row desktop', el('h2','',size),total),box('search',icon('search'),search),list);
  }
  function rent(items) {
    const panel = box('panel config');
    const tariffs = code => items.filter(it => it.country === code).sort((a,b) => a.days-b.days);
    const codes = [...new Set(items.map(it => it.country))].sort((a,b) => country(a).localeCompare(country(b),lang));
    if (!codes.includes(selected)) selected = items[0].country;
    let picker;
    function select(code) {
      selected = code;
      const options = tariffs(code);
      if (!options.some(it => it.days === days)) days = options[0].days;
      let plan = options.find(it => it.days === days);
      const area = button(flag(code), () => {
        const body = openSheet(t('Страна IP', 'IP location'));
        body.append(countries(codes, next => { closeSheet(); select(next); picker.replaceWith(picker = countries(codes,select)); }));
      }, 'country-banner');
      area.append(box('place',span(t('Страна IP','IP location'),'muted'),el('strong','',country(code))),icon('next'));
      const duration = periods(options.map(it=>({value:it.days,label:term(it.days)})),days,n=>{
        days = n;
        plan = options.find(it=>it.days===n);
        recalculate(count);
      });
      const amount = el('input','');
      amount.type = 'number';
      amount.min = 1;
      amount.inputMode = 'numeric';
      amount.setAttribute('aria-label',t('Количество IP','IP quantity'));
      const minus = control('minus',t('Меньше','Decrease'),() => recalculate(count-1));
      const plus = control('plus',t('Больше','Increase'),() => recalculate(count+1));
      const quantity = box('stepper',minus,amount,plus);
      amount.addEventListener('change',()=>recalculate(Number(amount.value)));
      const limit = span('','muted');
      const toggle = button(box('mini-icon',icon('udp')),()=>{ udp = !udp; recalculate(count); },'toggle');
      toggle.setAttribute('role','switch');
      toggle.append(box('stack',el('strong','','UDP'),span(t('Для звонков и онлайн-игр','For calls and online games'),'muted')),span('','switch'));
      const total = el('strong','');
      const priceLabel = span('');
      const totalRow = box('row total',priceLabel,total);
      totalRow.setAttribute('aria-live','polite');
      const breakdown = span('','muted');
      const feedback = box('');
      const next = button(t('Перейти к заказу','Review order'),()=> {
        recalculate(Number(amount.value));
        requestOrder({kind:'purchase',country:selected,days,count,udp},next,feedback);
      }, 'primary');
      next.append(icon('arrow'));
      function recalculate(n) {
        count = Number.isSafeInteger(n) ? Math.min(Math.max(1,n),plan.max_count) : 1;
        amount.max = plan.max_count;
        amount.value = count;
        minus.disabled = count <= 1;
        plus.disabled = count >= plan.max_count;
        limit.textContent = t('До ','Up to ') + plan.max_count;
        toggle.hidden = !plan.udp;
        udp = !!plan.udp && udp;
        toggle.setAttribute('aria-checked', String(udp));
        total.textContent = money(plan.price_minor * count);
        priceLabel.textContent = udp ? t('Ориентир без UDP','Estimate before UDP') : t('Ориентировочно','Estimate');
        breakdown.textContent = t('Точная сумма будет в заказе до оплаты.', 'Review the final price before you pay.');
        feedback.replaceChildren();
      }
      recalculate(count);
      panel.replaceChildren(area,
        box('stack field', el('strong','',t('Срок аренды','Rental period')),duration),
        box('row',box('stack',el('strong','',t('Количество IP','IP quantity')),limit),quantity),
        toggle,box('summary stack',totalRow,breakdown),next,feedback);
    }
    select(selected);
    picker = countries(codes,select);
    return box('catalog-layout',box('desktop panel',picker),panel);
  }
  async function getCatalog() {
    const data = await api('catalog');
    if (!Array.isArray(data.items)) throw new Error('response');
    return data.items.filter(item => /^[A-Z]{2}$/.test(item.country) && positive(item.days) &&
      positive(item.max_count) && positive(item.price_minor) && Number.isSafeInteger(item.price_minor * item.max_count));
  }
  function rotationName(plan) {
    return plan === 'unlimited-30' ? t('Безлимит на 30 дней', 'Unlimited for 30 days') :
      plan.slice(3) + t(' ГБ',' GB');
  }
  async function rotationPlans(main,id) {
    const section = box('panel config',el('h2','',t('Ротационные прокси','Rotating proxies')));
    main.append(section);
    try {
      const result = await api('rotation/catalog');
      if (view !== id) return;
      for (const plan of result.items) {
        if (!['gb-1','gb-10','gb-50','unlimited-30'].includes(plan.package_id) || !positive(plan.price_minor)) continue;
        const feedback=box('');
        const next=button(rotationName(plan.package_id)+' · '+money(plan.price_minor),()=>
          requestOrder({kind:'rotation',package_id:plan.package_id},next,feedback),'soft');
        section.append(next,feedback);
      }
      if (!section.querySelector('button')) { section.remove(); return false; }
    } catch (e) {
      if (view===id) section.append(problem(e,()=>navigate('catalog')));
    }
    return true;
  }
  async function loadCatalog(main,id) {
    let rotating;
    if (profile.rotation === true) {
      main.replaceChildren();
      const area = box('');
      main.append(area);
      rotating = rotationPlans(main,id);
      main = area;
    }
    let items;
    try { items = await getCatalog(); }
    catch (error) { main.replaceChildren(problem(error,()=>navigate('catalog'))); return; }
    if (view !== id) return;
    if (!items.length && rotating && await rotating) { main.remove(); return; }
    const heading = box('row heading',el('h1','',t('Статические прокси','Static proxies')),
      span('HTTP + SOCKS5','protocols'));
    main.replaceChildren(heading,...(items.length ? [rent(items)] :
      [box('empty',icon('catalog'),span(t('Сейчас нет доступных тарифов.','No plans available right now.')),
        button(t('Обновить','Refresh'),()=>navigate('catalog'),'secondary'))]));
  }

  const orderPages = new WeakMap();
  function orderPager(main,id,trail,next) {
    const group = box('order-pages');
    group.setAttribute('role','group');
    group.setAttribute('aria-label', t('Страницы заказов','Order pages'));
    const alert = box('page-alert');
    const page = span(t('Стр. ','Page ') + trail.length);
    page.setAttribute('aria-live','polite');
    async function move(to) {
      if (orderPages.get(main)?.busy) return;
      alert.replaceChildren();
      try {
        await loadOrders(main,id,false,to);
        if (view === id && !sheet.open) {
          const title = main.querySelector('h1');
          title.tabIndex = -1;
          title.focus({preventScroll:true});
          window.scrollTo(0,0);
        }
      } catch (err) {
        if (view === id) alert.replaceChildren(problem(err,()=>move(to)));
      }
    }
    const back = control('back',t('Предыдущая страница','Previous page'),()=>move(trail.slice(0,-1)));
    const forward = control('next',t('Следующая страница','Next page'),()=>move([...trail,next]));
    back.disabled = trail.length===1;
    forward.disabled = !next;
    group.append(back,page,forward);
    return box('pager',group,alert);
  }

  async function loadOrders(main,id,quiet=false,trail=null) {
    // The API returns an opaque cursor, not a page number. Keep the trail per view.
    const state = orderPages.get(main) || {trail:[null], busy:false};
    if (state.busy) return;
    orderPages.set(main,state);
    state.busy = true;
    main.setAttribute('aria-busy','true');
    trail = trail || state.trail;
    const after = trail[trail.length-1];
    try {
      const {items,next} = await api(after ? 'orders?after=' + after : 'orders');
      if (view!==id) return;
      if (!Array.isArray(items) || (next != null && (!positive(next) || trail.includes(next)))) {
        throw new Error('response');
      }
      const cards = items.map(order => {
        validatedOrder(order);
        const card = button(box('row',el('strong','',describe(order)),icon('next')),async()=>{
          card.disabled = true;
          try {
            const fresh = validatedOrder(await api('orders/' + order.id));
            if (fresh.id !== order.id) throw new Error('response');
            if (view===id) orderDetails(fresh);
          } catch (err) {
            if (view===id) openSheet(t('Заказ','Order')).append(problem(err,()=>{closeSheet();card.click();}));
          } finally { card.disabled = false; }
        },'panel order-card');
        card.append(span('№ ' + order.id,'reference'),box('row',statusBadge(order.state),el('strong','price',money(order.amount_minor))));
        return card;
      });
      const contents = [pageTitle('orders')];
      const paged = trail.length>1 || next;
      if (paged && cards.length>5) contents.push(orderPager(main,id,trail,next));
      contents.push(box('cards',...rows(cards,t('Здесь появятся ваши заказы.','Your orders will appear here.'))));
      if (paged) contents.push(orderPager(main,id,trail,next));
      state.trail = trail;
      main.replaceChildren(...contents);
    } catch (err) {
      if (!quiet) throw err;
    } finally {
      state.busy = false;
      main.removeAttribute('aria-busy');
    }
  }
  function pageTitle(which) {
    return box('row heading',el('h1','',tabTitle(which)),control('refresh',t('Обновить','Refresh'),()=>navigate(which)));
  }

  async function accessory(proxy,kind) {
    const renew = kind==='renew';
    const title = renew ? t('Продлить прокси','Renew proxy') :
      proxy.udp_until ? t('Продлить UDP','Extend UDP') : t('Подключить UDP','Add UDP');
    const body = openSheet(title);
    const ticket = dialogView;
    body.append(box('location',flag(proxy.country),el('strong','',country(proxy.country))),
      span('№ ' + proxy.id, 'reference'));
    const order = {kind, proxy_ids:[proxy.id]};
    if (renew) {
      const wait = box('loading','…');
      body.append(wait);
      try {
        const items = (await getCatalog()).filter(it=>it.country === proxy.country).sort((a,b)=>a.days-b.days);
        if (dialogView!==ticket) return;
        wait.remove();
        if (!items.length) { body.append(span(t('Сейчас нет тарифов для этой страны.','No plans available for this country.'))); return; }
        order.days = items[0].days;
        body.append(span(t('Срок продления','Renewal period')),periods(items.map(it=>({value:it.days,label:term(it.days)})),
          order.days,n=>{order.days=n;}));
      } catch (err) {
        if (dialogView===ticket) wait.replaceWith(problem(err,()=>accessory(proxy,kind)));
        return;
      }
    } else {
      if (proxy.udp_until) order.udp_mode = 'extend';
      body.append(span(t('До конца срока аренды · ','For the rest of the rental · ') + date(proxy.expires_at)));
    }
    const feedback = box('');
    const next = button(t('Перейти к заказу','Review order'),()=>requestOrder({...order},next,feedback),'primary');
    body.append(next,feedback);
  }
  function proxyCard(p) {
    const rotating = p.kind === 'rotation';
    if (rotating && p.status === 'unavailable')
      return box('panel',span(t('Не удалось получить данные ротации.','Rotation details are unavailable.')),
        button(t('Обновить','Refresh'),()=>navigate('proxies'),'secondary'));
    if (!validID(p.id) || (!rotating && (!positive(p.expires_at) || !/^[A-Z]{2}$/.test(p.country)))) throw new Error('response');
    const until = p.expires_at ? t('До ', 'Until ') + date(p.expires_at) : '';
    const header = rotating ? box('row',el('strong','',rotationName(p.package_id)),
      span(p.active ? t('Активен','Active') : t('Не активен','Inactive'),'muted')) :
      box('row',box('location',flag(p.country),el('strong','',country(p.country))),span(until,'muted'));
    const card = box('panel proxy-card',header,span('№ '+p.id,'reference'));
    const formats = ['http','socks5'].filter(key=>typeof p[key]==='string' && p[key]);
    if (formats.length) {
      let mode = formats[0];
      const message = span('','muted');
      message.setAttribute('role','status');
      const access = el('code','access');
      access.tabIndex = 0;
      const display = () => {access.textContent=p[mode]; message.textContent='';};
      const protocol = periods(formats.map(k=>({value:k,label:k.toUpperCase()})),mode,k=>{mode=k;display();});
      const copy = button(icon('copy'),async()=>{
        try {
          await navigator.clipboard.writeText(p[mode]);
          message.textContent = t('Скопировано','Copied');
        } catch {
          const range = document.createRange();
          range.selectNodeContents(access);
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          message.textContent=t('Скопируйте выделенный текст.','Copy the selected text.');
        }
      },'secondary');
      copy.append(t('Скопировать','Copy'));
      display();
      card.append(protocol,access,copy,message);
    }
    const now = Math.floor(Date.now()/1000);
    if (rotating) {
      if (positive(p.expires_at)) card.append(span(until));
      if (Number.isSafeInteger(p.remaining_bytes)) {
        const gb = (p.remaining_bytes / 2**30).toLocaleString(lang,{maximumFractionDigits: 3});
        card.append(span(t('Осталось ','Remaining ') + gb + t(' ГБ',' GB')));
      }
      card.append(span(t('Страна','Country')+' · '+(p.country?country(p.country):t('Авто','Auto'))));
      if (p.editable && p.active && p.countries.length) {
        const list=el('select','');
        list.setAttribute('aria-label',t('Выберите страну','Select country'));
        for (const cc of ['', ...new Set([p.country, ...p.countries].filter(Boolean))]) {
          const option=el('option','',cc?country(cc):t('Авто','Auto'));
          option.value=cc; option.selected=cc===(p.country||'');
          list.append(option);
        }
        const feedback=box('');
        const save=button(t('Сменить страну','Change country'),async()=>{
          if (save.disabled || (list.value||null)===p.country) return;
          save.disabled=true;
          try {
            await api('rotation/'+p.id+'/country',{expected_country:p.country,country:list.value||null},crypto.randomUUID());
            if (card.isConnected) await navigate('proxies');
          } catch (err) { feedback.replaceChildren(problem(err,()=>navigate('proxies'))); }
        },'soft');
        card.append(list,save,feedback);
      }
      return card;
    }
    if (p.udp_until) card.append(span('UDP · '+ t('до ','until ') + date(p.udp_until),'muted'));
    const actions = box('actions',button(t('Продлить','Renew'),()=>accessory(p,'renew'),'soft'));
    if (p.expires_at > now && (!p.udp_until || p.udp_until < p.expires_at)) {
      actions.append(button(p.udp_until?t('Продлить UDP','Extend UDP'):t('Подключить UDP','Add UDP'),
        ()=>accessory(p,'udp'),'soft'));
    }
    card.append(actions);
    return card;
  }
  async function loadProxies(main,id) {
    const {items,static_unavailable} = await api('proxies');
    if (id!==view) return;
    const cards = items.map(proxyCard);
    if (static_unavailable) {
      cards.push(box('panel',span(t('Не удалось получить данные статики.','Static proxy details are unavailable.')),
        button(t('Обновить','Refresh'),()=>navigate('proxies'),'secondary')));
    }
    main.replaceChildren(pageTitle('proxies'),box('cards',...rows(cards,
      t('Здесь появятся выданные прокси.', 'Your proxies will appear here.'))));
  }
  function tabTitle(tab) {
    return {catalog:t('Каталог','Store'),proxies:t('Мои прокси','My proxies'),orders:t('Заказы','Orders')}[tab];
  }
  async function navigate(tab) {
    if (expired) return;
    document.documentElement.lang = lang;
    closeSheet();
    current = tab;
    const id = ++view;
    const locale = button(t('EN','RU'),()=>{lang=lang==='ru'?'en':'ru';navigate(tab);},'language');
    const brand = box('identity',mark,box('stack',el('strong','',profile.title),
      profile.buyer_label ? span(profile.buyer_label,'muted') : null));
    const top = el('header','',brand,locale);
    const nav = el('nav','');
    for (const key of ['catalog','proxies','orders']) {
      const b = button(icon(key),()=>navigate(key));
      b.append(tabTitle(key));
      if (key===tab) b.setAttribute('aria-current','page');
      nav.append(b);
    }
    const main = el('main','',box('loading','…'));
    root.replaceChildren(top,nav,main);
    try {
      await ({catalog:loadCatalog,orders:loadOrders,proxies:loadProxies})[tab](main,id);
    } catch (err) {
      if (id===view) main.replaceChildren(problem(err,()=>navigate(tab)));
    }
  }
  async function start() {
    if (!/^[!-~]{1,4096}$/.test(session.token)) { expire(); return; }
    root.setAttribute('aria-busy','true');
    try {
      profile = await api('session');
      if (positive(profile.expires_at)) {
        const ms = profile.expires_at * 1000 - Date.now();
        if (ms > 0) setTimeout(expire, Math.min(ms, 2147483647));
      }
      parentOrigin = websiteParent(profile.origin);
      lang = profile.language === 'en' ? 'en' : 'ru';
      document.title = profile.title;
      applyAccent(profile.accent);
      mark = brandMark();
      await navigate('catalog');
    } catch (err) {
      if (!expired) root.replaceChildren(problem(err,start));
    } finally { root.setAttribute('aria-busy','false'); }
  }
  document.addEventListener('DOMContentLoaded',()=>{
    window.addEventListener('pagehide',expire);
    root = document.getElementById('store');
    sheet = document.getElementById('sheet');
    sheet.addEventListener('cancel',e=>{ e.preventDefault(); closeSheet(); });
    start();
  },{once:true});
})();
