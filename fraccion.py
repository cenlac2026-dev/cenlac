"""Fraccionamiento: qué leche lleva cada dosis de una preparación (pedido de Sergio, 25/12).

Al tocar una dosis se elige el origen de la leche:
- pasteurizada: uno o más frascos del banco de General Roca, con el N° de lote del rótulo y los ml que se usan
  de cada uno (la fracción);
- materna: leche de su propia mamá (frasco opcional y ml);
- preparacion: otra preparación (por ejemplo una fórmula) y sus ml.
Tocar la mamadera o la jeringa guarda el dato para toda la indicación (numero = 0). Lo cargado en una dosis
puntual tiene prioridad sobre lo de la indicación.
"""
from datetime import datetime

from flask import Blueprint, abort, current_app, flash, redirect, request, url_for

ESQUEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS fracciones_dosis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    preparacion_id INTEGER NOT NULL REFERENCES preparaciones(id) ON DELETE CASCADE,
    numero INTEGER NOT NULL DEFAULT 0,
    origen TEXT NOT NULL CHECK (origen IN ('pasteurizada', 'materna', 'preparacion')),
    lote TEXT,
    detalle TEXT,
    ml REAL,
    creado TEXT NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_fracciones_prep ON fracciones_dosis(preparacion_id, numero);
"""
ORIGENES = {"pasteurizada": "Leche pasteurizada", "materna": "Leche materna (de su mamá)", "preparacion": "Preparación"}
MAX_FRASCOS = 6

bp = Blueprint("fraccion", __name__)
_get_db = None
_usuario_id_actual = None


def iniciar(app, get_db, usuario_id_actual):
    global _get_db, _usuario_id_actual
    _get_db, _usuario_id_actual = get_db, usuario_id_actual
    app.register_blueprint(bp)


def _num(texto):
    try:
        v = float((texto or "").strip().replace(",", "."))
    except ValueError:
        return None
    return v if 0 < v <= 500 else None


def leer(form):
    """Filas a guardar y lista de errores, a partir del formulario de la ventana de la dosis."""
    origen = (form.get("origen") or "").strip()
    if origen not in ORIGENES:
        return [], ["Elija qué leche lleva la dosis."]
    filas, errores = [], []
    if origen == "pasteurizada":
        lotes, mls = form.getlist("lote"), form.getlist("ml_lote")
        for lote, ml in list(zip(lotes, mls))[:MAX_FRASCOS]:
            lote = (lote or "").strip()[:60]
            if not lote and not (ml or "").strip():
                continue
            v = _num(ml)
            if not lote:
                errores.append("Falta el N° de lote de algún frasco de leche pasteurizada.")
            elif v is None:
                errores.append(f"Indique los ml que se usan del frasco {lote}.")
            else:
                filas.append(("pasteurizada", lote, None, v))
        if not filas and not errores:
            errores.append("Cargue el N° de lote del frasco de leche pasteurizada y los ml de la fracción.")
    else:
        v = _num(form.get("ml_origen"))
        detalle = (form.get("detalle") or "").strip()[:80] or None
        if v is None:
            errores.append("Indique los ml.")
        elif origen == "preparacion" and not detalle:
            errores.append("Indique qué preparación lleva.")
        else:
            filas.append((origen, None, detalle, v))
    return filas, errores


def guardar(db, prep_id, numero, filas, usuario_id):
    db.execute("DELETE FROM fracciones_dosis WHERE preparacion_id = ? AND numero = ?", (prep_id, numero))
    ahora = datetime.now().strftime("%Y-%m-%d %H:%M")
    for origen, lote, detalle, ml in filas:
        db.execute("INSERT INTO fracciones_dosis (preparacion_id, numero, origen, lote, detalle, ml, creado, usuario_id) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (prep_id, numero, origen, lote, detalle, ml, ahora, usuario_id))


def por_preparaciones(db, ids):
    """{prep_id: {numero: [fila, ...]}} (numero 0 = toda la indicación)."""
    if not ids:
        return {}
    filas = db.execute(f"SELECT * FROM fracciones_dosis WHERE preparacion_id IN ({', '.join('?' * len(ids))}) ORDER BY id",
                       list(ids)).fetchall()
    res = {}
    for f in filas:
        res.setdefault(f["preparacion_id"], {}).setdefault(f["numero"], []).append(dict(f))
    return res


def de_dosis(mapa, prep_id, numero):
    """(filas, es_de_la_indicacion) de una dosis."""
    p = mapa.get(prep_id, {})
    if numero in p:
        return p[numero], False
    return p.get(0, []), bool(p.get(0))


def texto(filas):
    partes = []
    for f in filas:
        ml = f"{f['ml']:g} ml" if f.get("ml") else ""
        if f["origen"] == "pasteurizada":
            partes.append(f"🏷️ {f['lote']} · {ml}")
        elif f["origen"] == "materna":
            partes.append(f"🤱 Su mamá{' · ' + f['detalle'] if f.get('detalle') else ''} · {ml}")
        else:
            partes.append(f"🥣 {f.get('detalle') or 'Preparación'} · {ml}")
    return " + ".join(partes)


def lotes_sugeridos(db):
    """N° de lote ya usados (los más recientes primero), para elegir de la lista."""
    import frio  # los frascos pasteurizados en stock van primero
    stock = [l for l, _, _ in frio.lotes_pasteurizados(db)]
    filas = db.execute("SELECT lote FROM fracciones_dosis WHERE lote IS NOT NULL GROUP BY lote ORDER BY MAX(id) DESC LIMIT 40").fetchall()
    return list(dict.fromkeys(stock + [f[0] for f in filas]))


@bp.route("/preparaciones/<int:prep_id>/fraccion", methods=["POST"])
def guardar_fraccion(prep_id):
    db = _get_db()
    p = db.execute("SELECT id, cantidad_dosis, bebe_nombre FROM preparaciones WHERE id = ?", (prep_id,)).fetchone()
    if p is None:
        abort(404)
    numero = request.form.get("numero", type=int) or 0
    if not 0 <= numero <= p["cantidad_dosis"]:
        abort(404)
    filas, errores = leer(request.form)
    volver = request.form.get("volver") or url_for("preparaciones")
    if not volver.startswith("/"):
        volver = url_for("preparaciones")
    if errores:
        for e in errores:
            flash(e, "error")
        return redirect(volver.split("#")[0] + f"#prep-{prep_id}")
    guardar(db, prep_id, numero, filas, _usuario_id_actual())
    db.commit()
    if numero and request.form.get("accion") == "entregar":
        # Se entrega la dosis con la misma lógica de siempre (mismo formulario: volver, accion).
        return current_app.view_functions["registrar_dosis"](prep_id=prep_id, numero=numero)
    flash(f"Leche cargada {'para la dosis ' + str(numero) if numero else 'para toda la indicación'} de {p['bebe_nombre']}.")
    return redirect(volver.split("#")[0] + f"#prep-{prep_id}")
