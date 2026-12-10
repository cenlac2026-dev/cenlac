/* Estadísticas de dosis: entregadas, devueltas por motivo y vencidas.
   Lee los datos agrupados de #ed-datos (estadisticas_dosis.py) y dibuja cifras, gráfico comparativo
   (barras o líneas), devoluciones por motivo y tablas por servicio y por tipo de preparación. */
(function () {
  const fuente = document.getElementById('ed-datos');
  if (!fuente) return;
  const D = JSON.parse(fuente.textContent);
  const $ = s => document.querySelector(s);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const pad = n => String(n).padStart(2, '0');
  const SERV = D.servicios, SIN_MOT = 'Sin motivo cargado';
  const aFecha = t => { const [y, m, d] = t.split('-').map(Number); return new Date(y, m - 1, d); };
  const HOY = aFecha(D.hoy), Y = HOY.getFullYear(), M = HOY.getMonth();
  const off = f => Math.round((f - HOY) / 864e5);
  const fechaDe = d => { const f = new Date(HOY); f.setDate(f.getDate() + d); return f; };
  const mesIni = (y, m) => off(new Date(y, m, 1));
  const mesNom = (y, m) => { const t = new Date(y, m, 1).toLocaleDateString('es-AR', {month: 'long'}); return t[0].toUpperCase() + t.slice(1); };
  const fCorta = d => fechaDe(d).toLocaleDateString('es-AR', {weekday: 'short', day: 'numeric', month: 'numeric'});
  // [dia, servicio, tipo, estado u/d/v, motivo, cantidad, ml de las dosis, ml devueltos o vencidos]
  const regs = D.filas.map(([dia, s, t, est, mot, n, mlDosis, mlEv]) => ({d: off(aFecha(dia)), s, t, est, mot, n, mlDosis, mlEv}));
  const PER = [['hoy', 'Hoy', 0, 0], ['7', 'Últimos 7 días', -6, 0], ['mes', 'Este mes', mesIni(Y, M), 0],
    ['ant', mesNom(Y, M - 1), mesIni(Y, M - 1), mesIni(Y, M) - 1], ['anio', 'Año ' + Y, mesIni(Y, 0), 0]];
  const SER = [['ent', 'Entregadas', '#3a9a68'], ['d', 'Devueltas', '#2a73b8'], ['v', 'Vencidas sin entregar', '#c9832a']];
  let per = 'mes', serv = '', modo = 'barras', ver = {ent: true, d: true, v: true}, cubos = [];

  const num = v => Math.round(v).toLocaleString('es-AR');
  const fMl = v => (Math.round(v * 10) / 10).toLocaleString('es-AR') + ' ml';
  const fVol = v => v >= 10000 ? (Math.round(v / 100) / 10).toLocaleString('es-AR') + ' L' : fMl(v);
  const pc = (n, t) => t ? (n / t * 100).toLocaleString('es-AR', {maximumFractionDigits: 1}) + ' %' : '—';
  const valor = (o, k) => k === 'ent' ? o.ent : o[k];
  function sumar(rs) {
    const o = {u: 0, d: 0, v: 0, mlEnt: 0, mlD: 0, mlV: 0};
    rs.forEach(r => { o[r.est] += r.n; if (r.est === 'v') o.mlV += r.mlEv; else { o.mlEnt += r.mlDosis; if (r.est === 'd') o.mlD += r.mlEv; } });
    o.ent = o.u + o.d; return o;
  }
  function motivoTop(rs) {
    const c = {}; rs.forEach(r => { if (r.est === 'd' && r.mot) c[r.mot] = (c[r.mot] || 0) + r.n; });
    const e = Object.entries(c).sort((a, b) => b[1] - a[1])[0]; return e ? `${esc(e[0])} (${e[1]})` : '—';
  }
  function tabla(rs, clave, titulo, nombre) {
    const g = {}; rs.forEach(r => (g[r[clave]] = g[r[clave]] || []).push(r));
    const filas = Object.entries(g).map(([k, v]) => [k, sumar(v), v]).filter(f => f[1].ent + f[1].v).sort((a, b) => b[1].ent - a[1].ent);
    const maxP = Math.max(.0001, ...filas.map(f => f[1].ent ? f[1].d / f[1].ent : 0));
    return `<table><thead><tr><th>${titulo}</th><th class="num">Entregadas</th><th class="num">Devueltas</th><th class="num">% devolución</th><th class="num">Vencidas</th><th>Motivo más frecuente</th></tr></thead><tbody>`
      + (filas.length ? filas.map(([k, o, v]) => `<tr><td><b>${esc(nombre(k))}</b></td><td class="num">${num(o.ent)}<small>${fVol(o.mlEnt)}</small></td>
        <td class="num">${num(o.d)}<small>${fVol(o.mlD)}</small></td>
        <td class="num">${pc(o.d, o.ent)}<span class="ed-pbar" aria-hidden="true"><i style="width:${(o.ent ? o.d / o.ent : 0) / maxP * 100}%"></i></span></td>
        <td class="num">${num(o.v)}<small>${fVol(o.mlV)}</small></td><td>${motivoTop(v)}</td></tr>`).join('')
        : '<tr><td colspan="6" class="vacio">Sin dosis registradas en este período.</td></tr>') + '</tbody></table>';
  }
  const pasoLindo = max => { const crudo = max / 4, p = 10 ** Math.floor(Math.log10(crudo)); return [1, 2, 5, 10].map(m => m * p).find(s => s >= crudo); };
  const topeRed = (x, y, w, base, r) => `M${x} ${base}V${y + r}Q${x} ${y} ${x + r} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${base}Z`;
  function grafico(bk) {
    const ser = SER.filter(x => ver[x[0]]);
    if (!ser.length) return '<p class="vacio">Elegí al menos una serie para comparar.</p>';
    const W = Math.max(300, $('#ed-graf').clientWidth || 760), H = W < 520 ? 230 : 280, L = 46, R = 10, T = 12, B = 30, ih = H - T - B, iw = W - L - R;
    const max = Math.max(1, ...bk.flatMap(x => ser.map(([k]) => valor(x.o, k)))), paso = Math.max(1, pasoLindo(max)), tope = Math.ceil(max / paso) * paso;
    const bw = iw / bk.length, y = v => T + ih - v / tope * ih, cx = i => L + i * bw + bw / 2, cada = Math.ceil(bk.length / Math.max(4, Math.floor(iw / 56)));
    const lineas = modo === 'lineas' && per !== 'hoy';
    let s = '';
    for (let v = 0; v <= tope; v += paso) s += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="${v ? '#eee9f7' : '#cfc6e6'}"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${v.toLocaleString('es-AR')}</text>`;
    if (lineas) ser.forEach(([k, , col]) => {
      s += `<path d="${bk.map((b, i) => (i ? 'L' : 'M') + cx(i) + ' ' + y(valor(b.o, k))).join('')}" stroke="${col}" stroke-width="2" fill="none" stroke-linejoin="round"/>`;
      if (bk.length <= 40) bk.forEach((b, i) => { s += `<circle cx="${cx(i)}" cy="${y(valor(b.o, k))}" r="4" fill="${col}" stroke="#fff" stroke-width="2"/>`; });
    });
    else {
      const gw = Math.min(bw * .8, 26 * ser.length), w = Math.max(2, gw / ser.length - 2);
      bk.forEach((b, i) => ser.forEach(([k, , col], j) => { const v = valor(b.o, k); if (!v) return;
        const x = cx(i) - gw / 2 + j * (w + 2), top = y(v), r = Math.min(4, w / 2, T + ih - top);
        s += `<path d="${topeRed(x, top, w, T + ih, r)}" fill="${col}"/>`; }));
    }
    bk.forEach((b, i) => { if (i % cada === 0) s += `<text x="${cx(i)}" y="${H - 10}" text-anchor="middle">${esc(b.lab)}</text>`;
      s += `<rect class="ed-hit" data-i="${i}" x="${L + i * bw}" y="${T}" width="${bw}" height="${ih}"/>`; });
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Comparación de ${ser.map(x => x[1].toLowerCase()).join(', ')} en ${lineas ? 'líneas' : 'barras'}">${s}</svg><div class="ed-tip" id="ed-tip" hidden></div>`;
  }
  function leyenda() {
    const unDia = per === 'hoy';
    $('#ed-ley').innerHTML = `<div class="ed-chips" role="group" aria-label="Tipo de gráfico">${[['barras', '▮▮ Barras'], ['lineas', '〰 Líneas']].map(([k, t]) =>
        `<button type="button" class="ed-chip${(unDia ? 'barras' : modo) === k ? ' on' : ''}" data-modo="${k}"${k === 'lineas' && unDia ? ' disabled title="Con un solo día se comparan los servicios en barras"' : ''}>${t}</button>`).join('')}</div>`
      + `<div class="ed-chips" role="group" aria-label="Series a comparar">${SER.map(([k, t, col]) => `<button type="button" class="ed-serie${ver[k] ? ' on' : ''}" data-ver="${k}" aria-pressed="${ver[k]}"><i style="background:${col}"></i>${t}</button>`).join('')}</div>`;
  }
  function pintar() {
    const [, perNom, a, b] = PER.find(x => x[0] === per);
    $('#ed-per').innerHTML = PER.map(([k, t]) => `<button type="button" class="ed-chip${per === k ? ' on' : ''}" data-per="${k}">${t}</button>`).join('');
    $('#ed-serv').innerHTML = [['', 'Todos los servicios'], ...Object.entries(SERV)].map(([k, t]) => `<button type="button" class="ed-chip${serv === k ? ' on' : ''}" data-serv="${k}">${t}</button>`).join('');
    const rs = regs.filter(r => r.d >= a && r.d <= b && (!serv || r.s === serv)), o = sumar(rs);
    $('#ed-cif').innerHTML = `<div class="cifra ed-k-e"><span>${num(o.ent)}</span>Dosis entregadas<small>${fVol(o.mlEnt)}</small></div>`
      + `<div class="cifra ed-k-u"><span>${num(o.u)}</span>Usadas<small>${pc(o.u, o.ent)} de las entregadas · ${fVol(o.mlEnt - o.mlD)}</small></div>`
      + `<div class="cifra ed-k-d"><span>${num(o.d)}</span>Devueltas<small>${pc(o.d, o.ent)} de las entregadas · ${fVol(o.mlD)}</small></div>`
      + `<div class="cifra ed-k-v"><span>${num(o.v)}</span>Vencidas sin entregar<small>${fVol(o.mlV)} descartados</small></div>`
      + `<div class="cifra ed-k-n"><span>${fVol(o.mlD + o.mlV)}</span>Leche que no se usó<small>${pc(o.mlD + o.mlV, o.mlEnt + o.mlV)} de lo preparado</small></div>`;
    if (a === b) {
      $('#ed-graf-tit').textContent = 'Entregadas, devueltas y vencidas hoy por servicio';
      cubos = Object.entries(SERV).filter(([k]) => !serv || k === serv).map(([k, n]) => ({lab: n, tip: n + ' · hoy', o: sumar(rs.filter(r => r.s === k))}));
    } else if (b - a > 62) {
      $('#ed-graf-tit').textContent = `Entregadas, devueltas y vencidas por mes · ${perNom}`; cubos = [];
      for (let m = fechaDe(a).getMonth(); m <= fechaDe(b).getMonth(); m++) { const i0 = mesIni(Y, m), i1 = mesIni(Y, m + 1) - 1;
        cubos.push({lab: mesNom(Y, m).slice(0, 3), tip: mesNom(Y, m) + (m === M ? ' (en curso)' : ''), o: sumar(rs.filter(r => r.d >= i0 && r.d <= i1))}); }
      while (cubos.length > 1 && !(cubos[0].o.ent + cubos[0].o.v)) cubos.shift();  // sin meses vacíos antes del primer registro
    } else {
      $('#ed-graf-tit').textContent = `Entregadas, devueltas y vencidas por día · ${perNom}`;
      const porDia = {}; rs.forEach(r => (porDia[r.d] = porDia[r.d] || []).push(r)); cubos = [];
      for (let d = a; d <= b; d++) cubos.push({lab: String(fechaDe(d).getDate()), tip: fCorta(d) + (d === 0 ? ' (hoy, en curso)' : ''), o: sumar(porDia[d] || [])});
    }
    leyenda();
    $('#ed-graf').innerHTML = grafico(cubos);
    $('#ed-tabla-graf').innerHTML = `<table><thead><tr><th>Período</th><th class="num">Entregadas</th><th class="num">Usadas</th><th class="num">Devueltas</th><th class="num">% devolución</th><th class="num">Vencidas</th></tr></thead><tbody>`
      + cubos.map(x => `<tr><td>${esc(x.tip)}</td><td class="num">${num(x.o.ent)}</td><td class="num">${num(x.o.u)}</td><td class="num">${num(x.o.d)}</td><td class="num">${pc(x.o.d, x.o.ent)}</td><td class="num">${num(x.o.v)}</td></tr>`).join('') + '</tbody></table>';
    // Devoluciones por motivo (el motivo es opcional al devolver)
    const dev = rs.filter(r => r.est === 'd'), cnt = {}, totDev = dev.reduce((t, r) => t + r.n, 0);
    dev.forEach(r => { const m = r.mot || SIN_MOT; cnt[m] = cnt[m] || {n: 0, ml: 0, s: {}}; cnt[m].n += r.n; cnt[m].ml += r.mlEv; cnt[m].s[r.s] = (cnt[m].s[r.s] || 0) + r.n; });
    const filas = Object.entries(cnt).sort((x, y) => (x[0] === SIN_MOT) - (y[0] === SIN_MOT) || y[1].n - x[1].n), maxN = Math.max(1, ...filas.map(f => f[1].n));
    $('#ed-mot-nota').textContent = totDev ? `${num(totDev)} devoluciones · ${fVol(o.mlD)} devueltos · el motivo es opcional al devolver` : '';
    $('#ed-mot').innerHTML = filas.length ? filas.map(([m, c]) => `<div class="ed-mot-f${m === SIN_MOT ? ' sin' : ''}">
        <div class="ed-mot-cab"><span>${esc(m)}</span><span class="ed-mot-v"><b>${num(c.n)}</b> · ${fVol(c.ml)} · ${pc(c.n, totDev)}</span></div>
        <div class="ed-mot-b"><i style="width:${c.n / maxN * 100}%"></i></div>${serv ? '' : `<small>${Object.entries(SERV).map(([k, n]) => `${n} ${c.s[k] || 0}`).join(' · ')}</small>`}</div>`).join('')
      : '<p class="vacio">No hubo devoluciones en este período.</p>';
    $('#ed-serv-t').innerHTML = tabla(rs, 's', 'Servicio', k => SERV[k] || k);
    $('#ed-tipo-t').innerHTML = tabla(rs, 't', 'Preparación', k => k);
  }
  $('#ed').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b || b.disabled) return;
    if (b.dataset.per) per = b.dataset.per;
    else if (b.dataset.serv != null) serv = b.dataset.serv;
    else if (b.dataset.modo) modo = b.dataset.modo;
    else if (b.dataset.ver) ver[b.dataset.ver] = !ver[b.dataset.ver];
    else return;
    pintar();
  });
  $('#ed-graf').addEventListener('pointermove', e => {
    const hit = e.target.closest('.ed-hit'), tip = $('#ed-tip'); if (!tip) return;
    if (!hit) { tip.hidden = true; return; }
    const x = cubos[+hit.dataset.i], caja = $('#ed-graf').getBoundingClientRect();
    tip.innerHTML = `<b>${esc(x.tip)}</b>` + SER.map(([k, t, col]) => `<div><span><i style="background:${col}"></i>${t}</span><strong>${num(valor(x.o, k))}</strong></div>`).join('')
      + `<div><span>Devueltas / entregadas</span><strong>${pc(x.o.d, x.o.ent)}</strong></div>`;
    tip.hidden = false;
    const px = e.clientX - caja.left, izq = px + 14 + tip.offsetWidth > caja.width ? px - tip.offsetWidth - 14 : px + 14;
    tip.style.left = Math.max(0, izq) + 'px'; tip.style.top = Math.max(0, e.clientY - caja.top - tip.offsetHeight - 10) + 'px';
  });
  $('#ed-graf').addEventListener('pointerleave', () => { const t = $('#ed-tip'); if (t) t.hidden = true; });
  let ancho = 0;
  new ResizeObserver(() => { const w = $('#ed-graf').clientWidth; if (Math.abs(w - ancho) > 8 && cubos.length) { ancho = w; $('#ed-graf').innerHTML = grafico(cubos); } }).observe($('#ed-graf'));
  pintar();
})();
