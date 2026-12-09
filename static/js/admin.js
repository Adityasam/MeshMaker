// Product editor: drop/pick photos with previews, drag to reorder saved photos, delete a photo.
(() => {
  'use strict';
  const grid = document.getElementById('images');
  const drop = document.getElementById('drop');
  const input = document.getElementById('file-input');
  const order = document.getElementById('image-order');
  const form = document.getElementById('product-form') || document.getElementById('theme-form');
  if (!grid || !input) return;

  // ---- pending uploads (kept in a DataTransfer so several drops/picks add up) ----
  let pending = new DataTransfer();
  function showPending() {
    grid.querySelectorAll('.img-tile.pending').forEach(t => t.remove());
    [...pending.files].forEach(f => {
      const tile = document.createElement('div');
      tile.className = 'img-tile pending';
      const img = document.createElement('img');
      img.src = URL.createObjectURL(f);
      img.onload = () => URL.revokeObjectURL(img.src);
      tile.appendChild(img);
      grid.appendChild(tile);
    });
    input.files = pending.files;
    markCover();
  }
  function addFiles(files) {
    [...files].filter(f => f.type.startsWith('image/')).forEach(f => pending.items.add(f));
    showPending();
  }
  input.addEventListener('change', () => {
    // the picker replaces input.files with just the new picks; add them to what's already pending
    const picked = [...input.files].filter(f => ![...pending.files].includes(f));
    addFiles(picked);
  });
  ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', e => addFiles(e.dataTransfer.files));

  // ---- reorder saved photos ----
  function markCover() {
    grid.querySelectorAll('.cover').forEach(c => c.remove());
    const first = grid.querySelector('.img-tile');
    if (first && !first.classList.contains('pending')) {
      const c = document.createElement('span');
      c.className = 'cover';
      c.textContent = 'Cover';
      first.appendChild(c);
    }
    order.value = [...grid.querySelectorAll('.img-tile[data-id]')].map(t => t.dataset.id).join(',');
  }
  let dragged = null;
  grid.addEventListener('dragstart', e => {
    dragged = e.target.closest('.img-tile[data-id]');
    if (!dragged) return e.preventDefault();
    dragged.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
  });
  grid.addEventListener('dragover', e => {
    const over = e.target.closest('.img-tile[data-id]');
    if (!dragged || !over || over === dragged) return;
    e.preventDefault();
    const r = over.getBoundingClientRect();
    grid.insertBefore(dragged, e.clientX < r.left + r.width / 2 ? over : over.nextSibling);
  });
  grid.addEventListener('dragend', () => {
    if (dragged) dragged.classList.remove('dragging');
    dragged = null;
    markCover();
  });

  // ---- delete a saved photo right away ----
  grid.addEventListener('click', async e => {
    const b = e.target.closest('[data-del]');
    if (!b || !confirm('Delete this photo?')) return;
    const res = await fetch(b.dataset.del, { method: 'POST', headers: { 'X-CSRF-Token': window.CSRF } });
    if (res.ok) {
      b.closest('.img-tile').remove();
      markCover();
    } else {
      alert('Could not delete the photo. Refresh the page and try again.');
    }
  });

  form.addEventListener('submit', () => {
    markCover();
    const btn = form.querySelector('button.accent');
    if (btn && pending.files.length) btn.textContent = `Uploading ${pending.files.length} photo(s)…`;
  });
  markCover();
})();
