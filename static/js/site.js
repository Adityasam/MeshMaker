// MeshMaker storefront: cart (localStorage), drawer, animations, product page, checkout.
(() => {
  'use strict';
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const { currency, csrf, cartApi } = window.STORE;

  const money = minor => {
    const v = minor / 100;
    return `${currency} ${v.toLocaleString('en-US', { minimumFractionDigits: minor % 100 ? 2 : 0, maximumFractionDigits: 2 })}`;
  };
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ---------------- toast ----------------
  let toastTimer;
  function toast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2200);
  }

  // ---------------- cart storage ----------------
  // Only ids, colours and quantities are stored; names/prices always come fresh from the server.
  const KEY = 'pn-cart';
  const load = () => { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch (e) { return []; } };
  const save = items => { localStorage.setItem(KEY, JSON.stringify(items)); updateCount(true); };
  const count = () => load().reduce((n, i) => n + i.qty, 0);

  function updateCount(bump) {
    const el = $('#cart-count'), n = count();
    el.textContent = n;
    el.classList.toggle('has', n > 0);
    if (bump && n) { el.classList.remove('bump'); void el.offsetWidth; el.classList.add('bump'); }
  }

  function addToCart(id, color, qty, fromEl) {
    const items = load();
    const hit = items.find(i => i.id === id && i.color === color);
    if (hit) hit.qty = Math.min(50, hit.qty + qty); else items.push({ id, color, qty });
    save(items);
    if (fromEl) fly(fromEl);
    toast('Added to cart');
    if ($('#drawer').getAttribute('aria-hidden') === 'false') renderDrawer();
  }

  function fly(fromEl) {
    if (reduceMotion) return;
    const a = fromEl.getBoundingClientRect(), b = $('#cart-btn').getBoundingClientRect();
    const dot = document.createElement('div');
    dot.className = 'fly';
    document.body.appendChild(dot);
    const x0 = a.left + a.width / 2, y0 = a.top + a.height / 2, x1 = b.left + b.width / 2, y1 = b.top + b.height / 2;
    dot.animate([
      { transform: `translate(${x0 - 9}px, ${y0 - 9}px) scale(1)` },
      { transform: `translate(${(x0 + x1) / 2 - 9}px, ${Math.min(y0, y1) - 120}px) scale(1.3)`, offset: .5 },
      { transform: `translate(${x1 - 9}px, ${y1 - 9}px) scale(.4)`, opacity: .4 },
    ], { duration: 750, easing: 'cubic-bezier(.5,0,.5,1)' }).onfinish = () => dot.remove();
  }

  async function lookup(items) {
    if (!items.length) return {};
    const res = await fetch(cartApi, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ ids: [...new Set(items.map(i => i.id))] }),
    });
    return res.ok ? res.json() : {};
  }

  // ---------------- drawer ----------------
  function openDrawer() {
    document.body.classList.add('drawer-open');
    $('#drawer').setAttribute('aria-hidden', 'false');
    renderDrawer();
  }
  function closeDrawer() {
    document.body.classList.remove('drawer-open');
    $('#drawer').setAttribute('aria-hidden', 'true');
  }

  async function renderDrawer() {
    const body = $('#drawer-body'), foot = $('#drawer-foot');
    let items = load();
    if (!items.length) {
      body.innerHTML = `<div class="cart-empty"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M6 7h12l1 13H5L6 7z"/><path d="M9 7a3 3 0 0 1 6 0"/></svg><p>Your cart is empty.</p><a class="btn btn-primary" href="/shop">Browse prints</a></div>`;
      foot.hidden = true;
      return;
    }
    const info = await lookup(items);
    // drop products that were removed or deactivated
    const valid = items.filter(i => info[i.id]);
    if (valid.length !== items.length) { save(valid); items = valid; }
    let subtotal = 0;
    body.innerHTML = items.map((i, idx) => {
      const p = info[i.id];
      subtotal += p.price * i.qty;
      return `<div class="cart-line">
        <a href="${p.url}">${p.image ? `<img src="${p.image}" alt="">` : '<span class="ph"></span>'}</a>
        <div class="grow"><a class="name" href="${p.url}">${esc(p.name)}</a>
          <span class="meta">${i.color ? esc(i.color) + ' · ' : ''}${p.price_text}</span>
          <div class="qty"><button data-q="${idx}" data-d="-1" aria-label="Fewer">−</button><input value="${i.qty}" readonly aria-label="Quantity"><button data-q="${idx}" data-d="1" aria-label="More">+</button></div></div>
        <div class="right"><b>${money(p.price * i.qty)}</b><button class="remove" data-rm="${idx}">Remove</button></div>
      </div>`;
    }).join('');
    $('#drawer-subtotal').textContent = money(subtotal);
    foot.hidden = false;
  }

  $('#drawer-body').addEventListener('click', e => {
    const items = load();
    const q = e.target.closest('[data-q]'), rm = e.target.closest('[data-rm]');
    if (q) {
      const it = items[+q.dataset.q];
      it.qty = Math.max(1, Math.min(50, it.qty + +q.dataset.d));
      save(items); renderDrawer();
    } else if (rm) {
      items.splice(+rm.dataset.rm, 1);
      save(items); renderDrawer();
    }
  });
  $('#cart-btn').addEventListener('click', openDrawer);
  $('#drawer-close').addEventListener('click', closeDrawer);
  $('#drawer-backdrop').addEventListener('click', closeDrawer);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });

  // quick-add buttons on cards
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-add]');
    if (!b) return;
    e.preventDefault();
    const { id, color } = JSON.parse(b.dataset.add);
    addToCart(id, color, 1, b);
  });

  // ---------------- header / menu ----------------
  const header = $('#header');
  const onScroll = () => header.classList.toggle('scrolled', scrollY > 8);
  addEventListener('scroll', onScroll, { passive: true });
  onScroll();
  $('#menu-btn').addEventListener('click', () => {
    const open = $('#nav').classList.toggle('open');
    $('#menu-btn').setAttribute('aria-expanded', open);
  });

  // ---------------- reveal + tilt ----------------
  const reveals = $$('.reveal');
  if ('IntersectionObserver' in window && !reduceMotion) {
    const io = new IntersectionObserver(es => es.forEach(en => {
      if (en.isIntersecting) { en.target.classList.add('in'); io.unobserve(en.target); }
    }), { rootMargin: '0px 0px -8% 0px', threshold: .08 });
    reveals.forEach(el => io.observe(el));
  } else {
    reveals.forEach(el => el.classList.add('in'));
  }

  if (!reduceMotion && matchMedia('(hover: hover)').matches) {
    $$('.tilt').forEach(card => {
      card.addEventListener('pointermove', e => {
        const r = card.getBoundingClientRect();
        const x = (e.clientX - r.left) / r.width - .5, y = (e.clientY - r.top) / r.height - .5;
        card.style.transform = `perspective(900px) rotateY(${x * 7}deg) rotateX(${-y * 7}deg) translateY(-4px)`;
      });
      card.addEventListener('pointerleave', () => { card.style.transform = ''; });
    });
  }

  // count-up for hero stats
  $$('[data-count]').forEach(el => {
    const to = +el.dataset.count;
    if (!to || reduceMotion) return;
    const t0 = performance.now();
    const step = t => {
      const p = Math.min((t - t0) / 1200, 1);
      el.textContent = Math.round(to * (1 - Math.pow(1 - p, 3)));
      if (p < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });

  // ---------------- device id (one review per product per device) ----------------
  // The server sets the mm_device cookie; a copy lives in localStorage so clearing either one restores it.
  const DEV_RE = /^[0-9a-f]{32}$/;
  const devCookie = (document.cookie.match(/(?:^|; )mm_device=([0-9a-f]{32})/) || [])[1];
  let devStored = null;
  try { devStored = localStorage.getItem('mm-device'); } catch (e) {}
  const deviceId = DEV_RE.test(devStored || '') ? devStored : devCookie;
  let redrawn = false;
  if (deviceId) {
    try { localStorage.setItem('mm-device', deviceId); } catch (e) {}
    if (deviceId !== devCookie) {
      document.cookie = `mm_device=${deviceId}; max-age=${5 * 365 * 86400}; path=/; samesite=lax${location.protocol === 'https:' ? '; secure' : ''}`;
      // the page was drawn for the replaced id: redraw once so "your review" shows correctly
      if ($('#reviews')) { redrawn = true; location.reload(); }
    }
  }

  // ---------------- product reviews ----------------
  const reviewForm = $('#review-form');
  if (reviewForm && !redrawn) {
    reviewForm.elements.device.value = deviceId || '';
    reviewForm.addEventListener('submit', async e => {
      e.preventDefault();
      const err = $('#review-error'), btn = $('button', reviewForm);
      err.hidden = true;
      if (!reviewForm.elements.rating.value) { err.textContent = 'Please pick a star rating.'; err.hidden = false; return; }
      btn.disabled = true;
      try {
        const res = await fetch(reviewForm.action, { method: 'POST', body: new FormData(reviewForm), headers: { 'X-Requested-With': 'fetch' } });
        const data = await res.json();
        if (data.mine) { location.reload(); return; }   // saved (or already reviewed): show the "under review" card
        err.textContent = data.error || 'Could not send your review. Please try again.';
        err.hidden = false;
      } catch (ex) {
        err.textContent = 'Could not send your review. Check your connection and try again.';
        err.hidden = false;
      }
      btn.disabled = false;
    });
  }

  // ---------------- product page ----------------
  const main = $('#gallery-main'), img = $('#gallery-img');
  if (main && img) {
    $$('.thumbs button').forEach(b => b.addEventListener('click', () => {
      $$('.thumbs button').forEach(x => x.classList.toggle('on', x === b));
      img.style.opacity = 0;
      setTimeout(() => { img.src = b.dataset.src; img.onload = () => { img.style.opacity = 1; }; }, 150);
    }));
    if (matchMedia('(hover: hover)').matches) {
      main.addEventListener('pointermove', e => {
        const r = main.getBoundingClientRect();
        img.style.transformOrigin = `${(e.clientX - r.left) / r.width * 100}% ${(e.clientY - r.top) / r.height * 100}%`;
      });
      main.addEventListener('pointerenter', () => main.classList.add('zoom'));
      main.addEventListener('pointerleave', () => main.classList.remove('zoom'));
    }
  }
  // full-screen photo viewer: opens on the main image, at the photo currently shown
  const lb = $('#lightbox');
  if (main && img && lb && lb.showModal) {
    const track = $('.lb-track', lb), photos = $$('.lb-slide img', lb), count = photos.length;
    const thumbs = $$('.thumbs button'), counter = $('.lb-n', lb);
    let cur = 0, raf = 0;
    const go = (i, smooth = true) => {
      cur = (i + count) % count;
      track.scrollTo({ left: cur * track.clientWidth, behavior: smooth && !reduceMotion ? 'smooth' : 'instant' });
    };
    const sync = () => {
      raf = 0;
      if (!track.clientWidth) return;
      cur = Math.min(count - 1, Math.max(0, Math.round(track.scrollLeft / track.clientWidth)));
      if (counter) counter.textContent = cur + 1;
    };
    track.addEventListener('scroll', () => { if (!raf) raf = requestAnimationFrame(sync); }, { passive: true });
    const open = () => {
      photos.forEach(p => { if (!p.getAttribute('src')) p.src = p.dataset.src; });   // full-size photos load on first open
      document.documentElement.classList.add('lb-open');
      lb.showModal();
      go(Math.max(0, thumbs.findIndex(b => b.classList.contains('on'))), false);
      sync();
    };
    main.addEventListener('click', open);
    main.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
    $('.lb-close', lb).addEventListener('click', () => lb.close());
    const prev = $('.lb-prev', lb), next = $('.lb-next', lb);
    if (prev) prev.addEventListener('click', () => go(cur - 1));
    if (next) next.addEventListener('click', () => go(cur + 1));
    lb.addEventListener('keydown', e => {
      if (count > 1 && e.key === 'ArrowLeft') { e.preventDefault(); go(cur - 1); }
      if (count > 1 && e.key === 'ArrowRight') { e.preventDefault(); go(cur + 1); }
    });
    // tapping the dark area around a photo closes the viewer
    lb.addEventListener('click', e => { if (e.target === lb || e.target.classList.contains('lb-slide')) lb.close(); });
    lb.addEventListener('close', () => {
      document.documentElement.classList.remove('lb-open');
      if (thumbs[cur] && !thumbs[cur].classList.contains('on')) thumbs[cur].click();   // page shows the last photo viewed
    });
  }

  let chosenColor = $('.color-opt.on') ? $('.color-opt.on').dataset.color : '';
  $$('.color-opt').forEach(b => b.addEventListener('click', () => {
    $$('.color-opt').forEach(x => { x.classList.toggle('on', x === b); x.setAttribute('aria-checked', x === b); });
    chosenColor = b.dataset.color;
    $('#color-name').textContent = '— ' + chosenColor;
  }));
  const qty = $('#qty');
  $$('.qty [data-step]').forEach(b => b.addEventListener('click', () => {
    qty.value = Math.max(1, Math.min(+qty.max || 50, (+qty.value || 1) + +b.dataset.step));
  }));
  const addBtn = $('#add-btn');
  if (addBtn) addBtn.addEventListener('click', () => {
    addToCart(+addBtn.dataset.id, chosenColor, Math.max(1, Math.min(+qty.max || 50, +qty.value || 1)), addBtn);
  });

  // ---------------- checkout ----------------
  const form = $('#checkout-form');
  if (form) {
    (async () => {
      const items = load(), info = await lookup(items), lines = $('#summary-lines');
      const valid = items.filter(i => info[i.id]);
      if (!valid.length) {
        lines.innerHTML = '<p class="muted">Your cart is empty. <a href="/shop" style="text-decoration: underline">Browse prints</a></p>';
        $('#place-btn').disabled = true;
        return;
      }
      let subtotal = 0;
      lines.innerHTML = valid.map(i => {
        const p = info[i.id];
        subtotal += p.price * i.qty;
        return `<div class="sum-line">${p.image ? `<img src="${p.image}" alt="">` : '<span class="ph"></span>'}
          <div class="grow"><div class="name">${esc(p.name)}</div><div class="meta">${i.color ? esc(i.color) + ' · ' : ''}Qty ${i.qty}</div></div>
          <b>${money(p.price * i.qty)}</b></div>`;
      }).join('');
      const { fee, freeOver } = window.SHIPPING;
      const ship = freeOver && subtotal >= freeOver ? 0 : fee;
      $('#sum-subtotal').textContent = money(subtotal);
      $('#sum-shipping').textContent = ship ? money(ship) : 'Free';
      $('#sum-total').textContent = money(subtotal + ship);
      $('#cart-field').value = JSON.stringify(valid);
    })();
    form.addEventListener('submit', () => {
      $('#cart-field').value = JSON.stringify(load());
      $('#place-btn').disabled = true;
      $('#place-btn').textContent = 'Placing order…';
    });
  }

  // ---------------- confetti (order placed) ----------------
  const cv = $('#confetti');
  if (cv && !reduceMotion) {
    const ctx = cv.getContext('2d');
    cv.width = innerWidth; cv.height = innerHeight;
    const colors = ['#F73803', '#ff6a33', '#7a5cff', '#19b39b', '#ffd21f'];
    const bits = Array.from({ length: 140 }, () => ({
      x: innerWidth / 2 + (Math.random() - .5) * 200, y: innerHeight / 3, vx: (Math.random() - .5) * 14,
      vy: -Math.random() * 14 - 4, s: Math.random() * 8 + 4, r: Math.random() * 6, vr: (Math.random() - .5) * .3,
      c: colors[Math.random() * colors.length | 0],
    }));
    let frames = 0;
    (function draw() {
      ctx.clearRect(0, 0, cv.width, cv.height);
      bits.forEach(b => {
        b.vy += .35; b.x += b.vx; b.y += b.vy; b.r += b.vr; b.vx *= .99;
        ctx.save(); ctx.translate(b.x, b.y); ctx.rotate(b.r); ctx.fillStyle = b.c;
        ctx.fillRect(-b.s / 2, -b.s / 4, b.s, b.s / 2); ctx.restore();
      });
      if (++frames < 220) requestAnimationFrame(draw); else cv.remove();
    })();
  }

  // ---------------- theme ----------------
  const root = document.documentElement, themeBtn = $('#theme-btn'), meta = $('meta[name=theme-color]');
  function applyTheme(t, animate) {
    if (animate && !reduceMotion) {
      root.classList.add('theme-fade');
      setTimeout(() => root.classList.remove('theme-fade'), 400);
    }
    root.dataset.theme = t;
    if (meta) meta.content = t === 'dark' ? '#0e0f12' : '#f6f4ef';
    if (themeBtn) themeBtn.setAttribute('aria-label', t === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
  }
  applyTheme(root.dataset.theme || 'light', false);
  if (themeBtn) themeBtn.addEventListener('click', () => {
    const t = root.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('pn-theme', t); } catch (e) { /* private mode: still switches for this page */ }
    applyTheme(t, true);
  });
  // no saved choice yet: keep following the device setting
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', e => {
    let saved = null;
    try { saved = localStorage.getItem('pn-theme'); } catch (err) {}
    if (!saved) applyTheme(e.matches ? 'dark' : 'light', true);
  });

  // ---------------- seasonal background slideshow ----------------
  const sbg = $('.seasonal-bg');
  if (sbg) {
    const slides = $$('.sbg-img', sbg);
    const load = el => { if (el && el.dataset.bg) { el.style.backgroundImage = `url("${el.dataset.bg}")`; delete el.dataset.bg; } };
    if (slides.length > 1 && !reduceMotion) {
      let i = 0;
      const ms = Math.max(3, +sbg.dataset.interval || 8) * 1000;
      addEventListener('load', () => load(slides[1]));   // fetch the next image once the page has loaded
      setInterval(() => {
        if (document.hidden) return;
        slides[i].classList.remove('on');
        i = (i + 1) % slides.length;
        load(slides[i]);
        slides[i].classList.add('on');
        load(slides[(i + 1) % slides.length]);
      }, ms);
    }
  }

  updateCount(false);
  window.PN = { toast };
})();
