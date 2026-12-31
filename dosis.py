"""Dosis y tomas de las preparaciones: horarios de cada dosis, su estado y la consulta de entregas.

Cada preparación tiene una hora de entrega (cuando sale preparada), una hora de primera dosis,
una frecuencia en horas y una cantidad de dosis. Los horarios se calculan a partir de esos datos.
Lo que pasa con cada dosis se guarda en la tabla entregas_dosis:
- entregada: se entregó con un clic. Queda en verde 8 horas y después la dosis vuelve a quedar libre.
- devuelta: volvió sin usarse.
- vencida: no se usó dentro de las 24 horas de preparada y se descartó.
"""
import re
from datetime import date, datetime, timedelta

LIBERA = timedelta(hours=8)       # una dosis entregada vuelve a quedar libre a las 8 horas
VIDA = timedelta(hours=24)        # la preparación vence a las 24 horas de entregada
TOLERANCIA = timedelta(minutes=30)  # pasado este margen, una dosis sin entregar figura atrasada
VENTANA_JUNTAS = timedelta(minutes=30)  # otras dosis del mismo horario que se ofrecen para entregar juntas
JERINGA_HASTA = 20                # hasta 20 ml se muestra jeringa; más de 20 ml, mamadera
MOTIVOS = ["Bebé en ayuno", "Bebé dormido o sin hambre", "Bebé no la tomó completa", "Tomó el pecho de su mamá",
           "Intolerancia (vómitos o residuo)", "Cambio de indicación", "Alta o traslado", "Otro"]
FMT = "%Y-%m-%d %H:%M"

# Dos preparados en la misma toma (pedido 10/12): dosis_ml es el total por toma, dosis_ml2 los ml del 2º preparado
# (tipo_preparacion2) y forma_dos dice si van por separado (2 envases) o mezclados. En cada entrega, sin_entregar
# (1 o 2) marca el preparado que no se entregó, cuando se dio uno solo.
FORMAS_DOS = {"separado": "por separado, en dos envases", "mezclado": "mezclados en un mismo envase"}
TIPO_SQL = "(tipo_preparacion || COALESCE(' + ' || tipo_preparacion2, ''))"
# Si la entrega ya tiene sus ml guardados (devuelta, vencida o entregada antes de modificar la dosis), valen esos.
ML_ENTREGADO_SQL = ("COALESCE(e.ml, p.dosis_ml - CASE e.sin_entregar WHEN 1 THEN p.dosis_ml - COALESCE(p.dosis_ml2, 0) "
                    "WHEN 2 THEN COALESCE(p.dosis_ml2, 0) ELSE 0 END)")

# Ajustes de una dosis (pedido 31/12): una dosis puede llevar otros ml que la indicación (por ejemplo una agregada
# con "+ dosis") y otro horario que el que sale de la 1ª dosis y la frecuencia. hora = "AAAA-MM-DD HH:MM".
ESQUEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS dosis_ajustes (
    preparacion_id INTEGER NOT NULL REFERENCES preparaciones(id) ON DELETE CASCADE,
    numero INTEGER NOT NULL,
    ml REAL,
    hora TEXT,
    tipo TEXT,
    PRIMARY KEY (preparacion_id, numero)
);
"""
# Tipo de leche de una entrega: el propio de la dosis (por ejemplo leche de su mamá en una dosis extra) o el de la indicación.
TIPO_ENTREGA_SQL = ("COALESCE((SELECT d.tipo FROM dosis_ajustes d WHERE d.preparacion_id = e.preparacion_id "
                    "AND d.numero = e.numero), p.tipo_preparacion || COALESCE(' + ' || p.tipo_preparacion2, ''))")
SIN_CAMBIO = object()


def extra_ml_sql(tabla="p"):
    """Diferencia de ml que suman las dosis con volumen propio, para el total indicado de una preparación."""
    return (f"COALESCE((SELECT SUM(d.ml - {tabla}.dosis_ml) FROM dosis_ajustes d WHERE d.preparacion_id = {tabla}.id "
            f"AND d.ml IS NOT NULL AND d.numero <= {tabla}.cantidad_dosis), 0)")


def ajustes(db, ids):
    """{(preparacion_id, numero): {"ml": ml o None, "hora": datetime o None}}."""
    ids = list(ids)
    if not ids:
        return {}
    filas = db.execute(f"SELECT preparacion_id, numero, ml, hora, tipo FROM dosis_ajustes "
                       f"WHERE preparacion_id IN ({', '.join('?' * len(ids))})", ids).fetchall()
    return {(f[0], f[1]): {"ml": f[2], "hora": a_fecha_hora(f[3]) if f[3] else None, "tipo": f[4]} for f in filas}


def ml_propio(db, prep_id, numero):
    fila = db.execute("SELECT ml FROM dosis_ajustes WHERE preparacion_id = ? AND numero = ?", (prep_id, numero)).fetchone()
    return fila[0] if fila else None


def guardar_ajuste(db, prep_id, numero, ml=SIN_CAMBIO, hora=SIN_CAMBIO, tipo=SIN_CAMBIO):
    """Guarda los ml, la hora y/o el tipo de leche propios de una dosis (None = como la indicación)."""
    fila = db.execute("SELECT ml, hora, tipo FROM dosis_ajustes WHERE preparacion_id = ? AND numero = ?", (prep_id, numero)).fetchone()
    nuevo_ml = (fila[0] if fila else None) if ml is SIN_CAMBIO else ml
    nueva_hora = (fila[1] if fila else None) if hora is SIN_CAMBIO else (hora.strftime(FMT) if hora else None)
    nuevo_tipo = (fila[2] if fila else None) if tipo is SIN_CAMBIO else (tipo or None)
    db.execute("DELETE FROM dosis_ajustes WHERE preparacion_id = ? AND numero = ?", (prep_id, numero))
    if nuevo_ml is not None or nueva_hora is not None or nuevo_tipo is not None:
        db.execute("INSERT INTO dosis_ajustes (preparacion_id, numero, ml, hora, tipo) VALUES (?, ?, ?, ?, ?)",
                   (prep_id, numero, nuevo_ml, nueva_hora, nuevo_tipo))


def hora_programada(p, numero, ajustes_=None):
    """Horario de una dosis: el propio si se editó, o el que sale de la 1ª dosis y la frecuencia."""
    aj = (ajustes_ or {}).get((p["id"], numero))
    if aj and aj["hora"]:
        return aj["hora"]
    return momento_primera(p) + timedelta(hours=frecuencia_horas(p) * (numero - 1))


def dia_mas_cercano(hora_txt, referencia):
    """Una hora escrita (HH:MM) se toma del día más cercano a la referencia."""
    h = datetime.strptime(hora_txt, "%H:%M").time()
    candidatos = [datetime.combine(referencia.date() + timedelta(days=d), h) for d in (-1, 0, 1)]
    return min(candidatos, key=lambda x: abs(x - referencia))


def _col(fila, clave):
    try:
        return fila[clave]
    except (KeyError, IndexError):
        return None


def componentes(p):
    """[(tipo, ml), (tipo, ml)] si la indicación lleva dos preparados; [] si lleva uno."""
    tipo2, ml2 = _col(p, "tipo_preparacion2"), _col(p, "dosis_ml2")
    if not tipo2 or not ml2:
        return []
    return [(p["tipo_preparacion"], round(p["dosis_ml"] - ml2, 3)), (tipo2, ml2)]


def tipo_texto(p):
    tipo2 = _col(p, "tipo_preparacion2")
    return f"{p['tipo_preparacion']} + {tipo2}" if tipo2 else p["tipo_preparacion"]


def ml_entregado(e):
    """ml que salieron en una entrega: el total, o solo el preparado que se dio si faltó el otro."""
    if _col(e, "ml") is not None:
        return e["ml"]
    return ml_segun_indicacion(e)


def ml_segun_indicacion(e):
    """ml de una entrega calculados con la dosis que tiene hoy la indicación."""
    comp, falta = componentes(e), _col(e, "sin_entregar")
    if comp and falta in (1, 2):
        return e["dosis_ml"] - comp[int(falta) - 1][1]
    return e["dosis_ml"]


def a_fecha_hora(texto):
    try:
        return datetime.strptime(texto[:16], FMT)
    except (TypeError, ValueError):
        return None


def frecuencia_horas(p):
    """Horas entre dosis: la columna nueva o, en preparaciones viejas, el número escrito en la frecuencia."""
    if p["frecuencia_horas"]:
        return int(p["frecuencia_horas"])
    m = re.search(r"\d+", p["frecuencia"] or "")
    return int(m.group()) if m and 0 < int(m.group()) <= 24 else 3


def momento_entrega(p):
    return datetime.strptime(f"{p['fecha']} {p['hora_entrega']}", FMT)


def momento_primera(p):
    """Primera dosis: si la hora es anterior a la de entrega, es del día siguiente."""
    entrega = momento_entrega(p)
    hora = p["hora_primera_dosis"] or p["hora_entrega"]
    primera = datetime.strptime(f"{p['fecha']} {hora}", FMT)
    return primera + timedelta(days=1) if primera < entrega else primera


def envase(ml):
    return "Jeringa" if (ml or 0) <= JERINGA_HASTA else "Mamadera"


def capacidad(ml):
    """Tamaño del envase dibujado, para calcular cuánto se llena."""
    escalas = (1, 3, 5, 10, 20) if (ml or 0) <= JERINGA_HASTA else (60, 120, 150, 250)
    return next((c for c in escalas if ml <= c), escalas[-1])


# Nombres de quien registró la entrega y de los agentes que la hicieron con esa persona.
NOMBRES_AGENTES = "u.nombre AS usuario_nombre, u2.nombre AS agente2_nombre, u3.nombre AS agente3_nombre"
JOIN_AGENTES = ("LEFT JOIN usuarios u ON u.id = e.usuario_id LEFT JOIN usuarios u2 ON u2.id = e.agente2_id "
                "LEFT JOIN usuarios u3 ON u3.id = e.agente3_id")


def quienes(e):
    """'Ana', 'Ana y Beto' o 'Ana, Beto y Caro' para una entrega."""
    nombres = [n for n in (e["usuario_nombre"], e["agente2_nombre"], e["agente3_nombre"]) if n]
    return " y ".join(nombres) if len(nombres) < 3 else f"{nombres[0]}, {nombres[1]} y {nombres[2]}"


def eventos_por_toma(db, ids):
    """{(preparacion_id, numero): [eventos en orden]} para las preparaciones pedidas."""
    if not ids:
        return {}
    marcas = ", ".join("?" * len(ids))
    filas = db.execute(
        f"SELECT e.*, {NOMBRES_AGENTES} FROM entregas_dosis e {JOIN_AGENTES} "
        f"WHERE e.preparacion_id IN ({marcas}) ORDER BY e.id", list(ids)).fetchall()
    salida = {}
    for f in filas:
        salida.setdefault((f["preparacion_id"], f["numero"]), []).append(f)
    return salida


def armar_tarjeta(p, eventos, ahora, ajustes_=None):
    """Datos de una preparación para dibujar su tarjeta: horarios, estado de cada dosis y vencimiento."""
    ajustes_ = ajustes_ or {}
    cada = frecuencia_horas(p)
    entrega, primera = momento_entrega(p), momento_primera(p)
    vence = entrega + VIDA
    tomas, primera_pendiente = [], None
    for n in range(1, p["cantidad_dosis"] + 1):
        aj = ajustes_.get((p["id"], n)) or {}
        prog = aj.get("hora") or primera + timedelta(hours=cada * (n - 1))
        lista = eventos.get((p["id"], n), [])
        ultimo = lista[-1] if lista else None
        entregas = [e for e in lista if e["estado"] == "entregada"]
        if ultimo is not None:
            hora = a_fecha_hora(ultimo["fecha_hora"])
            if ultimo["estado"] == "entregada" and hora and ahora - hora >= LIBERA:
                clase, texto = "libre", f"Libre de nuevo (última entrega {hora:%H:%M})"
            elif ultimo["estado"] == "entregada":
                clase, texto = "dada", f"Entregada {hora:%H:%M}" if hora else "Entregada"
            elif ultimo["estado"] == "devuelta":
                clase, texto = "dev", "Devuelta"
            else:
                clase, texto = "venc", "Vencida"
        elif prog >= vence:
            clase, texto = "fuera", "Pasa las 24 h de preparada"
        elif ahora >= vence:
            clase, texto = "vpend", "Venció sin usarse"
        elif ahora > prog + TOLERANCIA:
            clase, texto = "atr", "Atrasada"
        else:
            clase, texto = "pend", "Pendiente"
        if clase == "pend" and primera_pendiente is None:
            clase, texto, primera_pendiente = "prox", "Próxima", n
        hora_ultimo = a_fecha_hora(ultimo["fecha_hora"]) if ultimo is not None else None
        tomas.append({
            "numero": n, "prog": prog, "clase": clase, "texto": texto, "evento": ultimo,
            "otro_dia": prog.date() != ahora.date(), "dia": dia_relativo(prog.date(), ahora.date()),
            "libre_a": (hora_ultimo + LIBERA) if clase == "dada" and hora_ultimo else None,
            "veces": len(entregas), "ml_propio": aj.get("ml"), "hora_propia": bool(aj.get("hora")), "tipo_propio": aj.get("tipo"),
        })
    usadas = sum(1 for t in tomas if t["clase"] in ("dada", "libre"))
    descartadas = [t for t in tomas if t["clase"] in ("dev", "venc")]
    sin_usar = [t for t in tomas if t["clase"] in ("vpend", "fuera")]
    falta = vence - ahora
    return {
        "p": p, "cada": cada, "entrega": entrega, "primera": primera, "vence": vence, "tomas": tomas,
        "vencida": falta <= timedelta(0), "por_vencer": timedelta(0) < falta <= timedelta(hours=3),
        "falta": duracion(falta), "usadas": usadas, "descartadas": len(descartadas),
        "ml_descartados": sum((t["evento"]["ml"] or t["ml_propio"] or p["dosis_ml"]) for t in descartadas),
        "total_ml": sum(t["ml_propio"] or p["dosis_ml"] for t in tomas),
        "sin_usar": len(sin_usar), "envase": envase(p["dosis_ml"]), "capacidad": capacidad(p["dosis_ml"]),
        "comp": componentes(p), "forma_dos": FORMAS_DOS.get(_col(p, "forma_dos") or "separado"),
        "separado": (_col(p, "forma_dos") or "separado") == "separado",
        "vence_dia": dia_relativo(vence.date(), ahora.date()),
    }


def dia_relativo(dia, hoy):
    return {-1: "ayer", 0: "", 1: "mañana"}.get((dia - hoy).days, dia.strftime("%d/%m"))


def duracion(delta):
    minutos = max(0, int(delta.total_seconds() // 60))
    h, m = divmod(minutos, 60)
    return f"{h} h {m} min" if h and m else (f"{h} h" if h else f"{m} min")


def estado_actual(db, prep_id, numero):
    fila = db.execute("SELECT * FROM entregas_dosis WHERE preparacion_id = ? AND numero = ? ORDER BY id DESC LIMIT 1",
                      (prep_id, numero)).fetchone()
    return fila


def consulta_entregas(db, desde, hasta, servicio="", estado="", paciente=""):
    """Entregas entre dos fechas (incluidas), con los datos de la preparación, de la más nueva a la más vieja."""
    sql = ("SELECT e.*, p.bebe_nombre, p.bebe_apellido, p.servicio, p.tipo_preparacion, p.dosis_ml, "
           "p.tipo_preparacion2, p.dosis_ml2, p.forma_dos, "
           "p.fecha, p.hora_entrega, p.hora_primera_dosis, p.frecuencia, p.frecuencia_horas, p.eliminada, p.reemplazada_por, " + NOMBRES_AGENTES + " "
           "FROM entregas_dosis e JOIN preparaciones p ON p.id = e.preparacion_id " + JOIN_AGENTES + " "
           "WHERE e.estado != 'vencida' AND e.fecha_hora >= ? AND e.fecha_hora < ?")
    params = [f"{desde} 00:00", f"{(date.fromisoformat(hasta) + timedelta(days=1)).isoformat()} 00:00"]
    if servicio:
        sql += " AND p.servicio = ?"
        params.append(servicio)
    if estado in ("entregada", "devuelta"):
        sql += " AND e.estado = ?"
        params.append(estado)
    if paciente:
        sql += " AND lower(p.bebe_nombre || ' ' || p.bebe_apellido) = ?"
        params.append(paciente.lower())
    filas = db.execute(sql + " ORDER BY e.fecha_hora DESC, e.id DESC", params).fetchall()
    aj = ajustes(db, {f["preparacion_id"] for f in filas})
    salida = []
    for f in filas:
        hora = a_fecha_hora(f["fecha_hora"])
        prog = hora_programada({**dict(f), "id": f["preparacion_id"]}, f["numero"], aj)
        tipo_propio = (aj.get((f["preparacion_id"], f["numero"])) or {}).get("tipo")
        comp = [] if tipo_propio else componentes(f)
        salida.append({"e": f, "hora": hora, "prog": prog, "bebe": f"{f['bebe_nombre']} {f['bebe_apellido']}".strip(),
                       "envase": ("1 envase" if f["sin_entregar"] else "2 envases") if comp and (f["forma_dos"] or "separado") == "separado"
                       else envase(ml_entregado(f)), "comp": comp, "ml": ml_entregado(f), "tipo": tipo_propio or tipo_texto(f)})
    return salida


def agrupar_por_paciente(filas):
    grupos = {}
    for f in filas:
        grupos.setdefault(f["bebe"], []).append(f)
    salida = []
    for nombre in sorted(grupos, key=str.lower):
        g = grupos[nombre]
        dev = [f for f in g if f["e"]["estado"] == "devuelta"]
        salida.append({
            "nombre": nombre, "filas": g, "servicio": g[0]["e"]["servicio"],
            "tipos": sorted({f["tipo"] for f in g}),
            "ml": sum(f["ml"] for f in g), "devueltas": len(dev),
            "ml_devueltos": sum((f["e"]["ml"] or f["ml"]) for f in dev),
        })
    return salida
