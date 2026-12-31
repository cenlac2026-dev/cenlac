"""Estadísticas de las dosis de las preparaciones: entregadas, devueltas (por motivo) y vencidas.

Cada fila de entregas_dosis es una dosis:
- entregada: se entregó y se usó.
- devuelta: se entregó y volvió sin usarse (toda o una parte: ml).
- vencida: no se entregó dentro de las 24 horas y se descartó.

La pantalla Estadísticas recibe los datos ya agrupados por día, servicio, tipo de preparación, estado y motivo,
y el navegador arma las cifras, el gráfico y las tablas según el período y el servicio que se elijan.
"""
from datetime import date, timedelta

from dosis import ML_ENTREGADO_SQL, TIPO_ENTREGA_SQL

# Una indicación con dos preparados cuenta como "Leche humana + Leche de fórmula de inicio 1".
TIPO_P = "(p.tipo_preparacion || COALESCE(' + ' || p.tipo_preparacion2, ''))"

SERVICIOS = {"neonatologia": "Neonatología", "maternidad": "Maternidad", "pediatria": "Pediatría"}
ESTADO = {"entregada": "u", "devuelta": "d", "vencida": "v"}


def inicio_mes_anterior(hoy):
    return (hoy.replace(day=1) - timedelta(days=1)).replace(day=1)


def datos(db, hoy=None):
    """Filas agrupadas desde el 1 de enero (o el mes anterior, en enero) hasta hoy."""
    hoy = hoy or date.today()
    desde = min(date(hoy.year, 1, 1), inicio_mes_anterior(hoy))
    filas = db.execute(
        "SELECT substr(e.fecha_hora, 1, 10) AS dia, p.servicio, " + TIPO_ENTREGA_SQL + " AS tipo_preparacion, e.estado, "
        "COALESCE(e.motivo, '') AS motivo, COUNT(*) AS n, SUM(" + ML_ENTREGADO_SQL + ") AS ml_dosis, "
        "SUM(COALESCE(e.ml, " + ML_ENTREGADO_SQL + ")) AS ml_evento "
        "FROM entregas_dosis e JOIN preparaciones p ON p.id = e.preparacion_id "
        "WHERE e.fecha_hora >= ? AND e.fecha_hora < ? GROUP BY 1, 2, 3, 4, 5 ORDER BY 1",
        (desde.isoformat(), (hoy + timedelta(days=1)).isoformat())).fetchall()
    return {
        "hoy": hoy.isoformat(),
        "servicios": SERVICIOS,
        "filas": [[f["dia"], f["servicio"], f["tipo_preparacion"], ESTADO.get(f["estado"], "u"), f["motivo"],
                   int(f["n"]), round(float(f["ml_dosis"] or 0), 1), round(float(f["ml_evento"] or 0), 1)]
                  for f in filas],
    }
